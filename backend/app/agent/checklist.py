"""What one message asks for, item by item, checked against what actually happened.

Small models act on most of a long request, then say all of it is done. So the
engine asks for a list first, compares it with the recorded actions, and goes
back for whatever is missing. The list causes another attempt, a refusal or an
honest note. It never skips the matching, the doubts or the approval that any
other call goes through.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass

# What an item asks for, and the tool that does it.
TOOL_FOR = {
    "add_task": "add_task", "add_event": "add_event", "set_reminder": "set_reminder", "finish_task": "complete_task",
    "plan_time": "plan_task", "change": "move_event or update_task", "delete": "remove", "remember": "save_memory", "answer": "",
}
SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"do": {"type": "string", "enum": list(TOOL_FOR)}, "what": {"type": "string"}},
                "required": ["do", "what"],
            },
        }
    },
    "required": ["items"],
}
PROMPT = """List every separate thing the user asks for in their message, in order, as JSON. One entry per item: three tasks to add are three entries.
"what" is the name of the one item, in the user's own words.
"do" is one of:
- add_task: something they have to do
- add_event: an appointment at a time
- set_reminder: "remind me"
- finish_task: they say it is done, or ask to mark it done
- plan_time: set aside time to work on a task
- change: move, rename or change something that exists
- delete: delete, remove, cancel, drop or get rid of something
- remember: a lasting fact or preference to keep
- answer: a question, or anything else
Example: "I finished the essay, scrap the boxes one and add eggs and bread" gives
{"items":[{"do":"finish_task","what":"essay"},{"do":"delete","what":"boxes"},{"do":"add_task","what":"eggs"},{"do":"add_task","what":"bread"}]}"""

_JOINED = re.compile(r"[,;&\n]|\b(?:and|then|also|plus|all|every\w*|both)\b|[.!?]\s+\w", re.I)
_DELETES = re.compile(r"\b(?:delet\w*|remov\w*|cancel\w*|get rid|drop|scrap|clear|forget|erase)\b", re.I)
_ACTS = re.compile(
    r"\b(?:add|put|set|move|push|shift|reschedul\w*|renam\w*|chang\w*|mark|finish\w*|done|complet\w*|plan|book|schedul\w*|remind|remember)\b", re.I
)
_FILLER = frozenset(
    "the a an my our me i to of on at in by for with from and or it this that one ones thing things task tasks event events "
    "reminder reminders item items please everything all delete remove move add mark done back is was been have has had do did "
    "tomorrow today am pm".split()
)


@dataclass(frozen=True, slots=True)
class Item:
    do: str
    what: str


def words(value: str) -> set[str]:
    return {word for word in re.findall(r"[^\W_]+", value.casefold()) if word not in _FILLER}


def _same(a: str, b: str) -> bool:
    return a == b or (min(len(a), len(b)) >= 4 and (a.startswith(b[:-1]) or b.startswith(a[:-1])))


def overlap(wanted: str, found: str) -> float:
    """The share of the words in ``wanted`` that also appear in ``found``."""
    a, b = words(wanted), words(found)
    return sum(any(_same(x, y) for y in b) for x in a) / len(a) if a else 0.0


def worth_listing(message: str, *, acting: bool) -> bool:
    """A list costs a second, so only ask for one when something could be lost or confused."""
    if _DELETES.search(message):
        return True
    return bool(_JOINED.search(message)) and (acting or bool(_ACTS.search(message)))


def parse(reply: str) -> list[Item]:
    try:
        raw = json.loads(reply[reply.index("{") : reply.rindex("}") + 1])["items"]
        found = [Item(entry["do"], entry["what"].strip()) for entry in raw if entry["do"] in TOOL_FOR]
    except (ValueError, KeyError, TypeError, AttributeError):
        return []
    return [item for item in dict.fromkeys(found) if item.what][:24]


def unmet(items: Iterable[Item], actions: Iterable[tuple[str, str]]) -> list[Item]:
    """Items no recorded action accounts for. ``actions`` are (tool, description) pairs."""
    left = list(actions)
    used: set[int] = set()
    missing = []
    for item in items:
        if item.do == "answer":
            continue
        scores = [(overlap(item.what, text), -at) for at, (_tool, text) in enumerate(left)]
        best = max(scores, default=(0.0, 0))
        if best[0] >= 0.6:
            used.add(-best[1])
        else:
            missing.append(item)
    still = []
    for item in missing:
        # "Remind me an hour before" shares no words with the reminder it became.
        spare = next((at for at, (tool, _t) in enumerate(left) if at not in used and tool in TOOL_FOR[item.do]), None)
        if spare is None:
            still.append(item)
        else:
            used.add(spare)
    return still


def meant_otherwise(items: Iterable[Item], tool: str, target: str) -> str | None:
    """Why ``target`` should not be finished or deleted, when the message said the other thing about it."""
    about = [item for item in items if item.do != "answer" and overlap(item.what, target) >= 0.6]
    if tool == "remove":
        finished = bool(about) and all(item.do == "finish_task" for item in about)
        return "The user said this is finished. Call complete_task instead." if finished else None
    if not about or any(item.do in ("finish_task", "add_task") for item in about):
        return None
    if any(item.do == "delete" for item in about):
        return "The user asked to delete this, not to finish it. Call remove instead."
    return "The user did not say this is finished."


def reminder_to_act(items: list[Item]) -> str:
    listed = "\n".join(f'- "{item.what}": {TOOL_FOR[item.do]}' for item in items)
    return (
        "Parts of the user's message have not been done yet:\n" + listed
        + "\nCall the tool for each of them now, before replying. If one cannot be done, say which and why."
    )
