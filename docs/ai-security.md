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
4. Before the first change, and after a reply that did nothing, the model lists
   what was asked as a short checklist (`checklist.py`). What has no matching
   action is put to it again. If it still is not done, the reply ends with
   "Not done" and the name of that part.
5. A change and its ledger entry are committed together. The result goes back to
   the model, for at most `AURA_MAX_STEPS` steps.

## What needs approval

| Kind | Examples | Behaviour |
| --- | --- | --- |
| Read | look at a day, search | Runs, and is shown |
| Plain change | add, move, finish or remember what the message asks for | Runs; can be undone |
| Doubtful change | see below | Waits for a yes |
| Delete | task, event, reminder, memory | Waits for a yes |

That a change can be undone does not make it harmless: somebody may act on a
wrong appointment before noticing. So a change waits when (`policy.py`)

- the thing it changes was not named in the message, or the name fits loosely;
- several things fit the name equally well;
- the message was only a question;
- it would replace notes that are already there;
- it would remember something sensitive, such as health, money or beliefs, that
  the person did not ask to have remembered;
- a document was read while answering the same message;
- the person turned on "Ask me before every change".

Passwords and keys are never remembered. The question says why it is asked.

The document rule is the defence against instructions hidden in documents: a file can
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
