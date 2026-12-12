# AURA

A private assistant for your days. AURA keeps your calendar, tasks, reminders,
documents and a plain list of what it knows about you, and gives you one place
to talk about all of it. It runs on your own computer, with a language model on
that same computer, and stores everything in one SQLite file.

![A day in AURA](docs/images/day.png)

## Start it

On Windows, double-click `start.cmd`. The first run prepares everything, then
AURA opens at <http://127.0.0.1:8000>. Anywhere else:

```bash
python -m venv .venv && source .venv/bin/activate   # Python 3.11 or newer
pip install -r requirements.txt
python backend/run_backend.py --open
```

Create an account; it exists only on this computer. To talk with Aura you also
need a model. Install [Ollama](https://ollama.com/download), pull one that can
use tools, and AURA finds it by itself:

```bash
ollama pull qwen3:4b            # talks and acts; about 2.5 GB
ollama pull nomic-embed-text    # optional: search documents by meaning
```

A hosted model works too: Settings, then Model, then connect an OpenAI-compatible
service. While "Keep everything on this computer" is on, AURA refuses to contact
one. Everything except conversation works with no model at all.

## What it does

- **Day.** Your hours as a ruler, with deadlines, reminders and time set aside
  for work. It points out clashes and things that are late, and offers a fix.
- **Plan.** Write "dentist Tuesday 4pm", "pay rent on the 1st" or "swim every
  Tuesday 7am"; what will be saved is shown as you type.
- **Library.** Add PDF, Word, Markdown or text. Aura answers from them and links
  to the exact passage. Scanned pages without text cannot be read.
- **Memory.** Every lasting fact Aura keeps about you, in words you can change or
  delete. There is no hidden profile.
- **Ledger.** Everything Aura changed, with undo.
- **Aura.** Ask, plan, write. It sees the day, task or document you have open.

Aura adds and moves things at once, because each can be undone. It asks before
deleting anything, and before making any change suggested after it has read a
document. Reminders reach you in the page and, on Windows, as a system
notification while AURA is running, even with the page closed.

`Ctrl K` searches everything. Enter sends, Shift+Enter starts a new line.

## Your data

Everything is in `data/` (or `DATA_DIR`). Upgrading from an older version
migrates the database in place and first saves a copy as `aura.before-v7.db`.

```bash
python scripts/backup.py backup my-backup.tar.gz
python scripts/backup.py restore my-backup.tar.gz   # with AURA stopped
```

Settings also offers everything AURA holds about you as JSON. Keys for hosted
models are encrypted; on Windows the encryption key is in Credential Manager.

## How it is built

```text
frontend/   Native ES modules and one stylesheet. No build step, no CDN.
backend/app/
  agent/      The assistant: its prompt, its 14 tools, and the loop that runs them
  services/   Days, tasks, time phrases, library, memory, ledger, reminders
  providers/  Ollama and OpenAI-compatible models, keys, network policy
  routes/     The HTTP API
```

One process: FastAPI, SQLite and a reminder scheduler. Run one worker only.

More: [the assistant and its limits](docs/ai-security.md),
[running and configuring](docs/runtime.md), [deploying](docs/deployment.md),
[sign-in](docs/authentication.md), [data](docs/database.md),
[reminders](docs/reminders.md), [notifications](docs/websocket.md),
[web security](docs/web-security.md), [testing](docs/testing.md).

## Limits worth knowing

- Small local models make mistakes. AURA shows what was really done, withdraws
  claims no action supports, and keeps undo close, but check what matters.
- It does not connect to outside calendars or email.
- Anyone who can reach the address can create an account. The default address is
  this computer only. Before opening it wider, read
  [docs/deployment.md](docs/deployment.md).

MIT License. See [LICENSE](LICENSE).
