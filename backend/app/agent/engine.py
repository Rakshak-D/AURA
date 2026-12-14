"""The assistant's loop: model, tools, approval, answer.

One run handles one message. Each step streams the model, executes the tools it
asked for, and feeds verified results back. The loop is bounded, every change
is committed together with its ledger entry, and a run waiting for approval is
stored so it survives a reload or restart.

``Run`` yields plain event dictionaries. Each describes something that is
actually happening, which is what the interface's presence is driven by.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator
from uuid import uuid4

from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from .. import database
from ..config import config
from ..database import utc_now
from ..models.sql_models import AgentAction, AgentRun, ChatHistory, Conversation, Document, User
from ..providers.contracts import (
    ChatOptions,
    ChatRequest,
    MessageRole,
    ProviderMessage,
    ToolCall,
    ToolCallAssembler,
)
from ..providers.errors import ProviderError, ProviderErrorCode, normalize_provider_error
from ..services import library
from ..services.profile import settings_for
from . import checklist, policy, prompt
from .tools import REGISTRY, Outcome, ToolContext, ToolError, definitions, parse_arguments, whole_kind

logger = logging.getLogger(__name__)

NO_MODEL = "No model is connected yet. Choose one in Settings and I can answer; everything else here works without it."
NOTHING_DONE = "I could not do that, so nothing was changed. Try asking for one thing at a time, or do it yourself under Tasks."
_busy: set[int] = set()

# Small models sometimes announce a change without calling the tool for it.
_CLAIM = re.compile(
    r"\bI(?:['’]ve| have|['’]ll| will)\s+(?:now |just |also |gone ahead and |make sure to )*"
    r"(?:add|set|creat|schedul|remind|delet|remov|mov|mark|sav|plan|book|updat|cancel|complet|remember|keep|not(?:e|ed)\b)"
    r"|\b(?:has|have) been (?:added|set|created|scheduled|deleted|removed|moved|marked|saved|booked|updated|cancelled)"
    r"|\b(?:reminder|task|event) (?:is )?(?:now )?(?:set|added|created|scheduled|deleted)\b",
    re.I,
)
# "I'll write that for you, give me a moment", and then nothing.
_PROMISE = re.compile(
    r"\bI(?:['’]ll| will|['’]m going to| am going to| can)\s+(?:now |start |begin |get started )*(?:writ|draft|prepar|work on|creat|put together)"
    r"|\b(?:give me|just) a (?:moment|minute|second)\b", re.I,
)
# The false sentence itself is dropped: with it in view, models repeat it.
_CORRECTION = "Call the tool that does this now. Do not reply in words first. If no change was asked for, just answer."
# Looking in a document first would put every change it asks for behind approval.
_ASKS_FOR_ACTION = re.compile(r"^\W*(?:please |hey |aura,? )*(?:can|could|will|would) you (?!tell|explain|check|find|look|say|summari)", re.I)
# Only a plain yes or no answers a question. "Yes, and delete the rent one too" is a new request.
_YES = frozenset("yes yep yeah yup ok okay sure approve approved confirm confirmed go ahead do it that them this both all please thanks delete remove".split())
_NO = frozenset("no nope nah don't dont cancel stop never mind nevermind decline leave keep it that them this as is do not please thanks".split())
_YES_WORD = re.compile(r"^(?:yes|yep|yeah|yup|ok|okay|sure|approved?|confirm(?:ed)?|go|do|please)$")
_NO_WORD = re.compile(r"^(?:no|nope|nah|don'?t|cancel|stop|never|nevermind|decline|leave|keep)$")


class ConversationBusy(RuntimeError):
    """A reply is already being written in this conversation."""


def is_busy(conversation_id: int) -> bool:
    return conversation_id in _busy


def spoken_decision(message: str) -> bool | None:
    """Read a short typed reply to an approval request as yes, no, or neither."""
    said = re.findall(r"[^\W_]+(?:'\w+)?", message.lower().replace("\u2019", "'"))
    if not said or len(said) > 6 or message.rstrip().endswith("?"):
        return None
    if _NO_WORD.match(said[0]) and set(said) <= _NO:
        return False
    return True if _YES_WORD.match(said[0]) and set(said) <= _YES else None


def _for_person(reason: str) -> str:
    """The reason without the advice that is meant for the model."""
    told = re.sub(r"\s+(?:Ask|Offer|Leave|Use)\b[^.]*\.$", "", reason)
    return told[:1].upper() + told[1:]


def _pack(message: ProviderMessage) -> dict[str, object]:
    return {
        "role": message.role.value,
        "content": message.content,
        "tool_call_id": message.tool_call_id,
        "tool_calls": [[call.call_id, call.name, call.arguments_json] for call in message.tool_calls],
    }


def _unpack(value: dict) -> ProviderMessage:
    return ProviderMessage(
        MessageRole(value["role"]),
        value["content"],
        tool_call_id=value.get("tool_call_id"),
        tool_calls=tuple(ToolCall(*call) for call in value.get("tool_calls", [])),
    )


def action_view(action: AgentAction) -> dict[str, object]:
    return {
        "id": action.id,
        "run_id": action.run_id,
        "tool": action.tool,
        "kind": action.kind,
        "status": action.status,
        "summary": action.summary,
        "reason": action.reason,
        "data": action.result or {},
        "can_undo": action.status == "done" and action.undo is not None,
        "at": action.created_at.isoformat(),
    }


class Run:
    """One pass of the assistant over one conversation."""

    def __init__(self, user_id: int, conversation_id: int, provider_service) -> None:
        self.user_id = user_id
        self.conversation_id = conversation_id
        self.service = provider_service
        self.db: Session = database.SessionLocal()
        self.row: AgentRun | None = None
        self.messages: list[ProviderMessage] = []
        self.parts: list[dict[str, object]] = []
        self.message_id: int | None = None
        self.seen: dict[str, str] = {}
        self.changed = False
        self.corrected = False
        self.hurried = False
        self.resolved = None
        self.focus_title = ""
        # What the message asks for, once listed, and whether missing parts were chased.
        self.items: list[checklist.Item] | None = None
        self.chased = 0
        self.tried: set[str] = set()
        self.short = 0

    # --- entry points -------------------------------------------------------

    async def start(self, message: str, focus: dict | None) -> AsyncIterator[dict]:
        async for event in self._guarded(self._start(message, focus)):
            yield event

    async def resume(
        self, run_id: str, decisions: dict[int, bool], *, said: str | None = None
    ) -> AsyncIterator[dict]:
        """Continue after an approval. ``said`` is the reply when it was typed, not clicked."""
        async for event in self._guarded(self._resume(run_id, decisions, said)):
            yield event

    async def _guarded(self, events: AsyncIterator[dict]) -> AsyncIterator[dict]:
        if self.conversation_id in _busy:
            self.db.close()
            raise ConversationBusy
        _busy.add(self.conversation_id)
        try:
            async for event in events:
                yield event
        except (asyncio.CancelledError, GeneratorExit):
            # Only synchronous work is safe here: the request is being torn down.
            self.db.rollback()
            self._finish("stopped")
            raise
        except Exception as error:
            self.db.rollback()
            safe = normalize_provider_error(error)
            if not isinstance(error, ProviderError):
                logger.exception("Assistant run failed")
            if safe.code is ProviderErrorCode.CANCELLED:
                self._finish("stopped")
                return
            self._finish("failed", safe.code.value)
            yield {"type": "failed", "code": safe.code.value, "message": self._explain(safe), "partial": bool(self.parts)}
        finally:
            _busy.discard(self.conversation_id)
            await events.aclose()
            self.db.close()

    # --- phases -------------------------------------------------------------

    async def _start(self, message: str, focus: dict | None) -> AsyncIterator[dict]:
        db = self.db
        user = db.get(User, self.user_id)
        conversation = db.get(Conversation, self.conversation_id)
        self._set_aside_pending()
        said = ChatHistory(user_id=self.user_id, role="user", content=message, conversation_id=self.conversation_id, timestamp=utc_now())
        db.add(said)
        if conversation.title == "New conversation":
            line = re.sub(r"\s+", " ", message).strip()
            conversation.title = line if len(line) <= 60 else line[:57].rsplit(" ", 1)[0] + "…"
        conversation.updated_at = utc_now()
        db.commit()
        title = conversation.title
        self.resolved = self.service.resolve_chat(db, self.user_id)
        self.row = AgentRun(
            id=uuid4().hex, user_id=self.user_id, conversation_id=self.conversation_id,
            model_id=self.resolved["model_id"] if self.resolved else None,
            locality=self.resolved["locality"] if self.resolved else None, transcript={},
        )
        db.add(self.row)
        db.commit()
        yield {
            "type": "started", "run_id": self.row.id, "conversation_id": self.conversation_id, "title": title,
            "message_id": said.id, "model": self.row.model_id, "locality": self.row.locality,
        }
        if self.resolved is None:
            self.parts = [{"type": "text", "text": NO_MODEL}]
            self._finish("failed", "no_model")
            yield {"type": "failed", "code": "no_model", "message": NO_MODEL, "partial": False}
            return
        self.messages = [
            ProviderMessage(MessageRole.SYSTEM, prompt.system_prompt(db, user, message, focus)),
            *prompt.history(db, self.user_id, self.conversation_id, before_id=said.id),
            ProviderMessage(MessageRole.USER, message),
        ]
        db.commit()
        self.focus_title = prompt.focus_title(db, user, focus)
        async for event in self._look_first(message):
            yield event
        async for event in self._loop():
            yield event

    async def _look_first(self, message: str) -> AsyncIterator[dict]:
        """Search the library before answering a question its documents seem to cover.

        Small models often answer "I don't know" with the answer one search away,
        so the decision to look is not left to them. The search is an ordinary
        recorded action and its sources are shown like any other.
        """
        if not message.rstrip().endswith("?") or _ASKS_FOR_ACTION.match(message):
            return
        if not library.documents_about(self.db, self.user_id, message):
            return
        call = ToolCall(f"look-{self.row.id}", "search_library", json.dumps({"query": message[:400]}))
        self.messages.append(ProviderMessage(MessageRole.ASSISTANT, "", tool_calls=(call,)))
        async for event in self._handle(call, False):
            yield event

    async def _resume(self, run_id: str, decisions: dict[int, bool], said: str | None) -> AsyncIterator[dict]:
        db = self.db
        self.row = db.query(AgentRun).filter_by(id=run_id, user_id=self.user_id, conversation_id=self.conversation_id, status="waiting").first()
        if self.row is None:
            yield {"type": "failed", "code": "not_waiting", "message": "That request is no longer waiting for an answer.", "partial": False}
            return
        saved = self.row.transcript
        self.messages = [_unpack(item) for item in saved["messages"]]
        self.items = [checklist.Item(*item) for item in saved.get("items") or []]
        self.chased = int(saved.get("chased", 0))
        if said is None:
            self.parts = list(saved["parts"])
            self.message_id = saved["message_id"]
        else:
            # A typed answer is its own turn, and the reply to it follows below it.
            db.add(
                ChatHistory(
                    user_id=self.user_id, role="user", content=said,
                    conversation_id=self.conversation_id, timestamp=utc_now(),
                )
            )
        self.row.status = "running"
        db.commit()
        yield {"type": "started", "run_id": run_id, "conversation_id": self.conversation_id, "resumed": True, "model": self.row.model_id, "locality": self.row.locality}
        approved = False
        results: dict[str, list[str]] = {}
        pending = db.query(AgentAction).filter_by(run_id=run_id, status="proposed").order_by(AgentAction.id).all()
        for action in pending:
            # Anything not explicitly approved is declined.
            if decisions.get(action.id) is True:
                approved = True
                yield {"type": "state", "phase": "acting", "label": action.summary}
                content = await self._execute(action)
            else:
                action.status, action.decided_at = "declined", utc_now()
                db.commit()
                content = "The user declined this. Leave it as it is and do not try again."
            results.setdefault(action.call_id, []).append(content)
            yield {"type": "action", "action": action_view(action)}
        # The answers take the place of "waiting for approval".
        settled = {
            call_id: ProviderMessage(MessageRole.TOOL, "\n".join(lines), tool_call_id=call_id) for call_id, lines in results.items()
        }
        self.messages = [
            settled.pop(m.tool_call_id, m) if m.role is MessageRole.TOOL else m for m in self.messages
        ] + list(settled.values())
        if not approved:
            yield self._add_text("Left as it was.")
            self._finish("done")
            yield self._done("done")
            return
        self.resolved = self.service.resolve_chat(db, self.user_id)
        if self.resolved is None:
            self._finish("done")
            yield self._done("done")
            return
        async for event in self._loop():
            yield event

    async def _loop(self) -> AsyncIterator[dict]:
        db = self.db
        tools = definitions(documents=db.query(Document.id).filter_by(user_id=self.user_id).first() is not None)
        if await self._is_cold():
            yield {"type": "state", "phase": "loading", "label": f"Loading {self.resolved['model_id']} into memory"}
        else:
            yield {"type": "state", "phase": "thinking"}
        retried = False
        holding = False
        while self.row.steps < config.agent_max_steps:
            self.row.steps += 1
            db.commit()
            assembler = ToolCallAssembler()
            calls: tuple[ToolCall, ...] = ()
            text = ""
            try:
                stream = self.resolved["adapter"].stream_chat(self.resolved["context"], self._request(tools))
                try:
                    async for chunk in stream:
                        if chunk.delta:
                            if not text:
                                yield {"type": "state", "phase": "writing"}
                            text += chunk.delta
                            yield self._add_text(chunk.delta)
                        calls = assembler.consume(chunk) or calls
                finally:
                    await stream.aclose()
            except (ProviderError, ValueError) as error:
                safe = normalize_provider_error(error)
                if safe.code is ProviderErrorCode.UNSUPPORTED_CAPABILITY and tools:
                    tools = []
                    yield {"type": "notice", "text": f"{self.resolved['model_id']} cannot use tools, so it can talk but not act. Pick another model in Settings for that."}
                    continue
                # A malformed call, or an invented tool ("write"), is worth exactly one retry.
                if safe.code is ProviderErrorCode.INVALID_RESPONSE and not text and not retried:
                    retried = True
                    self.messages.append(ProviderMessage(MessageRole.SYSTEM, "That call was not valid. Use only the tools listed, or answer in your own words."))
                    continue
                raise safe from None
            if holding and not calls:
                # Everything that could go ahead has; whatever was said is too early.
                if text:
                    self._drop_text(text)
                    yield {"type": "retract", "characters": len(text)}
                if call := self._by_hand(self._unmet(), reminded=True):
                    async for event in self._handle(call, False):
                        if event["type"] != "held":
                            yield event
                    continue
                self._finish("waiting")
                yield {"type": "state", "phase": "waiting"}
                yield self._done("waiting")
                return
            if not calls:
                if not text.strip() and not any(part["type"] == "action" for part in self.parts):
                    raise ProviderError(ProviderErrorCode.INVALID_RESPONSE)
                if not self.hurried and not self.changed and len(text) < 260 and _PROMISE.search(text) and not text.rstrip().endswith("?"):
                    self.hurried = True
                    self._drop_text(text)
                    yield {"type": "retract", "characters": len(text)}
                    yield {"type": "state", "phase": "thinking"}
                    self.messages.append(ProviderMessage(MessageRole.SYSTEM, "There is no later: this reply is all the user gets. Give the whole thing now, starting with its first line."))
                    continue
                if tools and checklist.worth_listing(self._message(), acting=False):
                    if self.items is None:
                        yield {"type": "state", "phase": "thinking", "label": "Checking nothing was missed"}
                        await self._list_items()
                    if missing := self._worth_chasing():
                        self._drop_text(text)
                        yield {"type": "retract", "characters": len(text)}
                        yield {"type": "state", "phase": "thinking"}
                        if call := self._by_hand(missing, reminded=self.chased > 1):
                            async for event in self._handle(call, False):
                                if event["type"] == "held":
                                    holding = True
                                else:
                                    yield event
                        else:
                            self.messages.append(ProviderMessage(MessageRole.SYSTEM, checklist.reminder_to_act(missing)))
                        continue
                if tools and not self.changed and _CLAIM.search(text):
                    if not self.corrected:
                        self.corrected = True
                        self._drop_text(text)
                        yield {"type": "retract", "characters": len(text)}
                        yield {"type": "state", "phase": "thinking"}
                        self.messages.append(ProviderMessage(MessageRole.SYSTEM, _CORRECTION))
                        continue
                    # Said twice and still not true: the person gets the truth instead.
                    self._drop_text(text)
                    yield {"type": "retract", "characters": len(text)}
                    self.parts.append({"type": "notice", "text": NOTHING_DONE})
                    yield {"type": "notice", "text": NOTHING_DONE}
                elif note := self._left_undone():
                    self.parts.append({"type": "notice", "text": note})
                    yield {"type": "notice", "text": note}
                self._finish("done")
                yield self._done("done")
                return
            self.messages.append(ProviderMessage(MessageRole.ASSISTANT, text, tool_calls=calls))
            if self.items is None and any(REGISTRY[call.name].kind != "read" for call in calls):
                if checklist.worth_listing(self._message(), acting=True):
                    await self._list_items()
            waiting = holding
            # Arguments in this step were written before its own reads returned.
            tainted = bool(self.row.read_untrusted)
            for call in calls:
                async for event in self._handle(call, tainted):
                    if event.get("type") == "held":
                        waiting = True
                        continue
                    yield event
            if waiting and (missing := self._worth_chasing()):
                # Gather the rest first, so the person is asked once and not piece by piece.
                holding = True
                self.messages.append(ProviderMessage(MessageRole.SYSTEM, checklist.reminder_to_act(missing)))
                yield {"type": "state", "phase": "thinking"}
                continue
            if waiting:
                self._finish("waiting")
                yield {"type": "state", "phase": "waiting"}
                yield self._done("waiting")
                return
            yield {"type": "state", "phase": "thinking"}
        self.parts.append({"type": "notice", "text": "Stopped here: this was taking too many steps."})
        yield {"type": "notice", "text": "Stopped here: this was taking too many steps."}
        self._finish("done")
        yield self._done("done")

    # --- tools --------------------------------------------------------------

    async def _handle(self, call: ToolCall, tainted: bool) -> AsyncIterator[dict]:
        """Validate one proposed call, then run it or hold it for approval."""
        entry = REGISTRY[call.name]
        raw = json.loads(call.arguments_json)
        key = f"{call.name}:{json.dumps(raw, sort_keys=True).casefold()}"
        answers: list[str] = []

        def answer(content: str) -> None:
            self.messages.append(ProviderMessage(MessageRole.TOOL, content, tool_call_id=call.call_id))

        if key in self.seen:
            answer(f"Already done in this reply: {self.seen[key]} Do not repeat it.")
            return
        ctx = self._context()
        try:
            first = parse_arguments(entry, raw)
            each = (entry.expand(ctx, first) if entry.expand else None) or [first]
        except ToolError as error:
            answer(f"Problem: {error}")
            if entry.kind != "read":
                yield self._record_failure(entry, call, raw, str(error))
            return
        for args in each:
            ctx.doubts.clear()
            try:
                label = entry.preview(ctx, args)
            except ToolError as error:
                answers.append(f"Problem: {error}")
                if entry.kind != "read":
                    yield self._record_failure(entry, call, raw, str(error))
                continue
            if entry.name in ("complete_task", "remove") and (wrong := checklist.meant_otherwise(self.items or (), entry.name, label)):
                answers.append(f"Problem: {wrong}")
                continue
            reason = None
            if entry.kind == "write":
                reason = policy.reason_to_ask(
                    tool=entry.name, subject=self._subject(entry, label, args), message=ctx.message,
                    heard=f"{ctx.heard}\n{self.focus_title}", doubts=ctx.doubts, from_document=tainted,
                    ask_first=bool(settings_for(ctx.user)["ask_first"]),
                )
            elif entry.kind == "confirm" and len(each) == 1:
                # Deleting always asks; the card also says when the target is a guess.
                reason = policy.doubt_about(self._subject(entry, label, args), f"{ctx.heard}\n{self.focus_title}", ctx.doubts)
            action = AgentAction(
                user_id=self.user_id, run_id=self.row.id, call_id=call.call_id, tool=entry.name, kind=entry.kind,
                arguments=args.model_dump(exclude_none=True), summary=label[:400], status="proposed", reason=reason,
            )
            self.db.add(action)
            self.db.commit()
            if entry.kind == "confirm" or reason:
                answers.append(f"Waiting for the user to approve: {label}. It is not done yet.")
                self.seen[key] = "waiting for approval."
                for event in self._replaced(entry, label):
                    yield event
                self.parts.append({"type": "action", "id": action.id})
                yield {"type": "action", "action": action_view(action)}
                yield {"type": "held"}
                continue
            yield {"type": "state", "phase": entry.phase, "label": label if entry.kind == "write" else None}
            content = await self._execute(action)
            answers.append(content)
            if action.status == "done":
                self.seen[key] = content[:200]
                for event in self._replaced(entry, label):
                    yield event
            self.parts.append({"type": "action", "id": action.id})
            yield {"type": "action", "action": action_view(action)}
        answer("\n".join(answers))

    @staticmethod
    def _subject(entry, label: str, args) -> str:
        """What a change is about: the real title of an existing thing, or the words of a new one."""
        value = str(getattr(args, entry.subject, "") or "")
        if entry.name in ("add_task", "add_event", "set_reminder", "save_memory"):
            return value
        return quoted[1] if (quoted := re.search("“(.+?)”", label)) else value

    def _record_failure(self, entry, call: ToolCall, raw: dict, reason: str) -> dict:
        """Something asked for that could not even be started is shown too, not only told to the model."""
        about = str(raw.get(entry.subject) or "").strip()[:200]
        action = AgentAction(
            user_id=self.user_id, run_id=self.row.id, call_id=call.call_id, tool=entry.name, kind=entry.kind,
            arguments={}, summary=f"“{about}”" if about else "Part of this request", status="failed",
            reason=_for_person(reason)[:200], decided_at=utc_now(),
        )
        self.db.add(action)
        self.db.commit()
        self.parts.append({"type": "action", "id": action.id})
        return {"type": "action", "action": action_view(action)}

    def _replaced(self, entry, label: str) -> list[dict]:
        """Drop an earlier failed attempt at what has now worked; nothing came of it."""
        ids = [part["id"] for part in self.parts if part["type"] == "action"]
        failed = self.db.query(AgentAction).filter(
            AgentAction.id.in_(ids), AgentAction.status == "failed", AgentAction.tool == entry.name
        ).all()
        gone = [row for row in failed if checklist.overlap(row.summary, label) >= 0.5]
        dropped = [{"type": "dropped", "id": row.id} for row in gone]
        for row in gone:
            self.parts = [part for part in self.parts if part.get("id") != row.id]
            self.db.delete(row)
        self.db.commit()
        return dropped

    async def _list_items(self) -> None:
        """Ask for the parts of the message as a list. Without one, nothing is checked."""
        self.items = []
        request = ChatRequest(
            model_id=self.resolved["model_id"],
            messages=(ProviderMessage(MessageRole.SYSTEM, checklist.PROMPT), ProviderMessage(MessageRole.USER, self._message()[:4000])),
            options=ChatOptions(
                max_tokens=900, temperature=0.0, json_mode=True, json_schema=checklist.SCHEMA,
                context_window=config.agent_context_window, think=False, keep_alive="20m",
            ),
        )
        try:
            result = await self.resolved["adapter"].chat(self.resolved["context"], request)
            self.items = checklist.parse(result.message.content)
        except (ProviderError, ValueError):
            logger.info("No checklist for this request")

    def _acted(self, *statuses: str) -> list[tuple[str, str]]:
        rows = self.db.query(AgentAction).filter(
            AgentAction.run_id == self.row.id, AgentAction.kind != "read", AgentAction.status.in_(statuses)
        ).order_by(AgentAction.id)
        return [(row.tool, f"{row.summary} {' '.join(str(v) for v in (row.arguments or {}).values())}") for row in rows]

    def _unmet(self) -> list[checklist.Item]:
        return checklist.unmet(self.items or (), self._acted("done", "proposed", "declined"))

    def _worth_chasing(self) -> list[checklist.Item]:
        """What to go back for: everything at first, then one at a time while that still helps."""
        missing = self._unmet()
        if not missing or self.chased >= 4:
            return []
        if not self.chased:
            self.chased = 1
            self.short = len(missing)
            return missing
        if len(missing) >= self.short and self.chased > 1:
            return []
        self.chased += 1
        self.short = len(missing)
        return missing[:1]

    def _by_hand(self, missing: list[checklist.Item], *, reminded: bool) -> ToolCall | None:
        """Two things small models leave out even when told, and that need no more than a name.

        "Delete everything on my list" still needs a yes. Something said to be
        finished goes through the same matching and the same doubts as any call.
        """
        for item in missing:
            if item.what in self.tried:
                continue
            if item.do == "delete" and (kind := whole_kind(item.what) or whole_kind(self._message())):
                name, arguments = "remove", {"kind": kind, "name": "all"}
            elif item.do == "finish_task" and reminded:
                name, arguments = "complete_task", {"task": item.what[:200]}
            else:
                continue
            self.tried.add(item.what)
            call = ToolCall(f"hand-{self.row.id}-{len(self.tried)}-{self.row.steps}", name, json.dumps(arguments))
            self.messages.append(ProviderMessage(MessageRole.ASSISTANT, "", tool_calls=(call,)))
            return call
        return None

    def _left_undone(self) -> str | None:
        """Name what was asked for and never happened, whatever the reply claims."""
        missing = checklist.unmet(self._unmet(), self._acted("failed"))
        return "Not done: " + "; ".join(f"“{item.what}”" for item in missing) + "." if missing else None

    async def _execute(self, action: AgentAction) -> str:
        """Run an action; its effect and its ledger entry commit together."""
        entry = REGISTRY[action.tool]
        action_id = action.id
        try:
            outcome: Outcome = await entry.run(self._context(), parse_arguments(entry, action.arguments))
            action.status = "done"
            action.summary = outcome.summary[:400]
            action.result = {**outcome.data, "changed": outcome.changed and entry.kind != "read"}
            action.undo = outcome.undo
            action.decided_at = utc_now()
            if outcome.untrusted:
                self.row.read_untrusted = True
            self.db.commit()
            self.changed = self.changed or entry.kind != "read"
            return outcome.content
        except ProviderError:
            raise
        except Exception as error:
            self.db.rollback()
            if isinstance(error, ToolError):
                reason = str(error)
            else:
                logger.exception("Tool %s failed", entry.name)
                reason = "Something went wrong and nothing was changed."
            action = self.db.get(AgentAction, action_id)
            action.status, action.reason, action.decided_at = "failed", _for_person(reason)[:200], utc_now()
            self.db.commit()
            return f"Problem: {reason}"

    # --- helpers ------------------------------------------------------------

    def _message(self) -> str:
        return next((m.content for m in reversed(self.messages) if m.role is MessageRole.USER), "")

    def _context(self) -> ToolContext:
        said = [m for m in self.messages if m.role in (MessageRole.USER, MessageRole.ASSISTANT)]
        heard = "\n".join(m.content for m in said)
        return ToolContext(self.db, self.db.get(User, self.user_id), self.conversation_id, self.service, self._message(), heard)

    def _request(self, tools) -> ChatRequest:
        user = self.db.get(User, self.user_id)
        return ChatRequest(
            model_id=self.resolved["model_id"],
            messages=self.messages,
            tools=tools,
            options=ChatOptions(
                max_tokens=config.agent_max_output_tokens,
                temperature=float(settings_for(user)["ai_temperature"]),
                context_window=config.agent_context_window,
                think=False,
                keep_alive="20m",
            ),
        )

    async def _is_cold(self) -> bool:
        check = getattr(self.resolved["adapter"], "is_loaded", None)
        if check is None:
            return False
        try:
            return not await check(self.resolved["context"], self.resolved["model_id"])
        except ProviderError:
            return False

    def _set_aside_pending(self) -> None:
        """A new message replaces any question still waiting for an answer."""
        waiting = self.db.query(AgentRun).filter_by(user_id=self.user_id, conversation_id=self.conversation_id, status="waiting").all()
        for run in waiting:
            run.status, run.finished_at, run.transcript = "done", utc_now(), {}
            self.db.query(AgentAction).filter_by(run_id=run.id, status="proposed").update(
                {"status": "declined", "reason": "You moved on", "decided_at": utc_now()}, synchronize_session=False
            )

    def _add_text(self, delta: str) -> dict[str, object]:
        if self.parts and self.parts[-1]["type"] == "text":
            self.parts[-1]["text"] += delta
        else:
            self.parts.append({"type": "text", "text": delta})
        return {"type": "delta", "text": delta}

    def _drop_text(self, text: str) -> None:
        if self.parts and self.parts[-1]["type"] == "text":
            kept = self.parts[-1]["text"][: -len(text)]
            if kept:
                self.parts[-1]["text"] = kept
            else:
                self.parts.pop()

    def _done(self, state: str) -> dict[str, object]:
        return {"type": "done", "state": state, "message_id": self.message_id}

    def _finish(self, status: str, error_code: str | None = None) -> None:
        """Persist the reply and the run's state. Synchronous so it can run during teardown."""
        if self.row is None:
            return
        db = self.db
        content = "\n\n".join(part["text"].strip() for part in self.parts if part["type"] == "text").strip()
        meta = {"run_id": self.row.id, "state": status, "parts": self.parts, "model": self.row.model_id}
        row = db.get(ChatHistory, self.message_id) if self.message_id else None
        if row is None and self.parts:
            row = ChatHistory(user_id=self.user_id, role="assistant", conversation_id=self.conversation_id, content="", timestamp=utc_now())
            db.add(row)
        if row is not None:
            row.content, row.meta_data = content, meta
            flag_modified(row, "meta_data")
            db.flush()
            self.message_id = row.id
        self.row.status = status
        self.row.error_code = error_code
        self.row.finished_at = None if status == "waiting" else utc_now()
        # The transcript exists only to resume; it is not kept afterwards.
        self.row.transcript = (
            {"messages": [_pack(m) for m in self.messages], "parts": self.parts, "message_id": self.message_id,
             "items": [[item.do, item.what] for item in self.items or ()], "chased": self.chased}
            if status == "waiting"
            else {}
        )
        db.commit()

    def _explain(self, error: ProviderError) -> str:
        model = self.resolved["model_id"] if self.resolved else "The model"
        local = bool(self.resolved and self.resolved["provider_type"] == "ollama")
        return {
            ProviderErrorCode.UNAVAILABLE: "Ollama is not running. Start it and try again." if local else "The model provider could not be reached.",
            ProviderErrorCode.MODEL_UNAVAILABLE: f"{model} is not installed any more. Choose another model in Settings.",
            ProviderErrorCode.TIMEOUT: f"{model} took too long to answer. A smaller model may suit this computer better.",
            ProviderErrorCode.LOCAL_ONLY_BLOCKED: "This model is in the cloud and “Keep everything on this computer” is on.",
            ProviderErrorCode.INVALID_RESPONSE: f"{model} gave an answer I could not use. Trying again often works.",
        }.get(error.code, error.safe_message)


def recover_interrupted_runs() -> int:
    """Runs cannot outlive the process; mark any left over from a crash."""
    with database.session_scope(database.SessionLocal) as db:
        return db.query(AgentRun).filter_by(status="running").update(
            {"status": "stopped", "finished_at": utc_now(), "transcript": {}}, synchronize_session=False
        )
