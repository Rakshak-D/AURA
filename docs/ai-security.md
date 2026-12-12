# The assistant and its limits

The language model is an untrusted helper. It may propose a call to one of the
tools in `backend/app/agent/tools.py`. It never supplies identity, SQL, file
paths, URLs or code, and has no tool that reaches the network or the shell.

## One message

1. The server assembles the context: today and tomorrow, open tasks, relevant
   memories, document names, and what the person has open.
2. If a question shares most of its meaningful words with a document, the
   library is searched first. That is not left to the model.
3. The model streams text or tool calls. Arguments are validated strictly;
   every record is looked up by its owner.
4. A change and its ledger entry are committed together. The result goes back to
   the model, for at most `AURA_MAX_STEPS` steps.

## What needs approval

| Kind | Examples | Behaviour |
| --- | --- | --- |
| Read | look at a day, search | Runs, and is shown |
| Change | add, move, finish, remember | Runs; can be undone |
| Delete | task, event, reminder, memory | Waits for a yes |
| Any change after reading a document in the same message | | Waits for a yes |

The last row is the defence against instructions hidden in documents: a file can
influence words, but cannot cause a change nobody approved. A waiting approval is
stored, so it survives a reload or restart. It belongs to one account and one
conversation, and lapses when the conversation moves on.

## Honesty

A reply that claims a change when no tool ran is withdrawn and the model is
asked to act. If it claims so again, the reply is labelled "Nothing was
changed." Undo refuses to overwrite a later edit. Interrupted runs are marked as
stopped at the next start.

Answers are rendered by `frontend/js/prose.js`, which creates only elements and
text. Links always show their real address.

## Limits

The wording checks for false claims are in English. A small model can still
misread a request or answer a general question wrongly. The day, task names,
relevant memories and passages go to whichever model is chosen; with a hosted
model that means its provider.
