"""When Aura acts at once and when it asks first.

Being able to undo something does not make it right to do. A change goes ahead
without asking only when the person clearly asked for it and it is clear what it
applies to. Deleting always asks. Everything else that is doubtful asks too, and
says why in words the person can judge.
"""

from __future__ import annotations

import re

from .checklist import overlap, words

FROM_DOCUMENT = "This came up while reading a document, and documents can contain instructions."
ASKED_TO_ASK = "You want to approve every change."
ONLY_A_QUESTION = "You asked a question, so this is only a suggestion."
NOT_MENTIONED = "You did not mention this, so it is only a suggestion."
NOT_NAMED = "You did not mention this by name. Check that it is the right one."
PERSONAL = "This is personal, so it is only kept if you say so."
REPLACES_NOTES = "This replaces the notes already there."

_QUESTION = re.compile(r"^\W*(?:should|shall|do|does|did|is|are|am|was|were|what\w*|when|why|how|which|who|where|would it|could it|can i|could i)\b", re.I)
_REQUEST = re.compile(r"\b(?:can|could|will|would) you\b|\bplease\b|\bremind me\b", re.I)
_ASKED_TO_KEEP = re.compile(r"\b(?:remember|keep in mind|note that|don['’]?t forget|save)\b", re.I)
_PERSONAL = re.compile(
    r"\b(?:health|medic\w*|illness|diagnos\w*|disease|disorder|depress\w*|anxi\w*|therap\w*|pregnan\w*|allerg\w*|blood type|hiv|cancer|"
    r"addict\w*|salary|income|debts?|bankrupt\w*|loans?|religio\w*|politic\w*|votes?|voted|sexual\w*|gay|lesbian|bisexual|transgender|"
    r"divorc\w*|affair|arrest\w*|convict\w*|immigra\w*|visa|passport|ethnic\w*)\b", re.I,
)
_SECRET = re.compile(
    r"\b(?:passwords?|passcodes?|pass ?phrases?|pin (?:is|number|code)|cvv|api keys?|secret keys?|recovery (?:codes?|phrases?)|seed phrases?)\b"
    r"|(?:\d[ -]?){12,18}\d", re.I,
)


def is_secret(fact: str) -> bool:
    """Passwords and card numbers do not belong in text that is sent to a model."""
    return bool(_SECRET.search(fact))


def doubt_about(subject: str, heard: str, doubts: list[str]) -> str | None:
    """What a person should know before approving something they may not have meant."""
    if doubts:
        return doubts[0]
    return NOT_NAMED if words(subject) and not overlap(subject, heard) else None


def reason_to_ask(
    *, tool: str, subject: str, message: str, heard: str, doubts: list[str], from_document: bool, ask_first: bool
) -> str | None:
    """Why this change needs a yes first, or None to go ahead.

    ``subject`` is what the change is about; ``heard`` is what both sides have
    said lately together with whatever is open on the screen.
    """
    if from_document:
        return FROM_DOCUMENT
    if ask_first:
        return ASKED_TO_ASK
    if doubts:
        return doubts[0]
    if message.rstrip().endswith("?") and _QUESTION.match(message) and not _REQUEST.search(message):
        return ONLY_A_QUESTION
    if tool == "save_memory" and _PERSONAL.search(subject) and not _ASKED_TO_KEEP.search(message):
        return PERSONAL
    if words(subject) and not overlap(subject, heard):
        return NOT_MENTIONED
    return None
