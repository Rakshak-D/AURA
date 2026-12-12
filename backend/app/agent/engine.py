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
from ..models.sql_models import AgentAction, AgentRun, ChatHistory, Conversation, User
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
from . import prompt
from .tools import REGISTRY, Outcome, ToolContext, ToolError, definitions, parse_arguments

logger = logging.getLogger(__name__)

NO_MODEL = "No model is connected yet. Choose one in Settings and I can answer; everything else here works without it."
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
_YES = re.compile(r"^\W*(?:yes|yep|yeah|ok|okay|sure|approve|confirm|go ahead|do it|please do)\b[\w\s,.!]{0,24}$", re.I)
_NO = re.compile(r"^\W*(?:no|nope|don['’]?t|cancel|stop|never ?mind|decline|leave it)\b[\w\s,.!]{0,24}$", re.I)


class ConversationBusy(RuntimeError):
    """A reply is already being written in this conversation."""


def is_busy(conversation_id: int) -> bool:
    return conversation_id in _busy


def spoken_decision(message: str) -> bool | None:
    """Read a short typed reply to an approval request as yes, no, or neither."""
    if _YES.match(message):
        return True
    return False if _NO.match(message) else None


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
            self.messages.append(ProviderMessage(MessageRole.TOOL, content, tool_call_id=action.call_id))
            yield {"type": "action", "action": action_view(action)}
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
        tools = definitions()
        db = self.db
        if await self._is_cold():
            yield {"type": "state", "phase": "loading", "label": f"Loading {self.resolved['model_id']} into memory"}
        else:
            yield {"type": "state", "phase": "thinking"}
        retried = False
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
                if tools and not self.changed and _CLAIM.search(text):
                    if not self.corrected:
                        self.corrected = True
                        self._drop_text(text)
                        yield {"type": "retract", "characters": len(text)}
                        yield {"type": "state", "phase": "thinking"}
                        self.messages.append(ProviderMessage(MessageRole.SYSTEM, _CORRECTION))
                        continue
                    self.parts.append({"type": "notice", "text": "Nothing was changed."})
                    yield {"type": "notice", "text": "Nothing was changed."}
                self._finish("done")
                yield self._done("done")
                return
            self.messages.append(ProviderMessage(MessageRole.ASSISTANT, text, tool_calls=calls))
            waiting = False
            # Arguments in this step were written before its own reads returned.
            tainted = bool(self.row.read_untrusted)
            for call in calls:
                async for event in self._handle(call, tainted):
                    if event.get("type") == "held":
                        waiting = True
                        continue
                    yield event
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

        def answer(content: str) -> None:
            self.messages.append(ProviderMessage(MessageRole.TOOL, content, tool_call_id=call.call_id))

        if key in self.seen:
            answer(f"Already done in this reply: {self.seen[key]} Do not repeat it.")
            return
        try:
            args = parse_arguments(entry, raw)
            label = entry.preview(self._context(), args)
        except ToolError as error:
            answer(f"Problem: {error}")
            return
        action = AgentAction(
            user_id=self.user_id, run_id=self.row.id, call_id=call.call_id, tool=entry.name, kind=entry.kind,
            arguments=args.model_dump(exclude_none=True), summary=label[:400], status="proposed",
        )
        self.db.add(action)
        if entry.kind == "confirm" or (entry.kind == "write" and tainted):
            if entry.kind == "write":
                action.reason = "Suggested after reading a document"
            self.db.commit()
            self.seen[key] = "waiting for approval."
            self.parts.append({"type": "action", "id": action.id})
            yield {"type": "action", "action": action_view(action)}
            yield {"type": "held"}
            return
        self.db.commit()
        yield {"type": "state", "phase": entry.phase, "label": label if entry.kind == "write" else None}
        content = await self._execute(action)
        answer(content)
        if action.status == "done":
            self.seen[key] = content[:200]
        self.parts.append({"type": "action", "id": action.id})
        yield {"type": "action", "action": action_view(action)}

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

    def _context(self) -> ToolContext:
        said = [m for m in self.messages if m.role in (MessageRole.USER, MessageRole.ASSISTANT)]
        message = next((m.content for m in reversed(said) if m.role is MessageRole.USER), "")
        heard = "\n".join(m.content for m in said)
        return ToolContext(self.db, self.db.get(User, self.user_id), self.conversation_id, self.service, message, heard)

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
            {"messages": [_pack(m) for m in self.messages], "parts": self.parts, "message_id": self.message_id}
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
