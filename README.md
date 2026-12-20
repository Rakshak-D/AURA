# AURA

**Retired · v1.0.0-archive**. The final offline-first implementation is on
`main`. The [earlier shell](https://github.com/Rakshak-D/AURA/pull/4) remains available for reference.
Use the tag for recovery. This snapshot receives no security updates.
Provider availability, model quality, OCR and notifications depend on your
local environment. The release includes no model weights or user data.

For recovery, clone the tag, install the dependencies below and restore your
private data directory (including the signing key and uploads) before launch.
Keep the server stopped during restoration. Reconnect credentials held in
the operating system key store if you move to another account.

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

- **Today.** Your hours as a ruler, with deadlines, reminders and time set aside
  for work, and what is coming up after it. It points out clashes and things
  that are late, and offers a fix.
- **Tasks.** Write "dentist Tuesday 4pm", "pay rent on the 1st" or "swim every
  Tuesday 7am"; what will be saved is shown as you type.
- **Documents.** Add PDF, Word, Markdown or text. Aura answers from them and
  links to the exact passage. Scans and photos work too if
  [Tesseract](https://tesseract-ocr.github.io/tessdoc/Installation.html) is
  installed; AURA finds it by itself.
- **Memory.** Every lasting fact Aura keeps about you, in words you can change or
  delete. There is no hidden profile.
- **Activity.** Everything Aura changed, with undo.
- **Aura.** Ask, plan, write, several things in one message if you like. It sees
  the day, task or document you have open.

Aura does what you plainly asked for at once, and you can undo it. It asks first
before deleting, when it is unsure which thing you meant, when you only asked a
question, and before any change suggested after it has read a document. Settings
can make it ask before every change. Reminders reach you in the page and, on Windows, as a system
notification while AURA is running, even with the page closed.

`Ctrl K` searches everything. Enter sends, Shift+Enter starts a new line.

## Your data

Everything is in `data/` (or `DATA_DIR`). Upgrading from an older version
works on a copy, checks it, and only then puts it in place; the old database is
kept beside it as `aura.before-v7.db`. If anything goes wrong, nothing changes.

```bash
python scripts/backup.py backup my-backup.tar.gz
python scripts/backup.py restore my-backup.tar.gz   # with AURA stopped
python scripts/reset_password.py                    # if you forgot your password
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

- Small local models make mistakes. AURA shows what was really done, says which
  part of a request was not, withdraws claims no action supports, and keeps undo
  close, but check what matters.
- Text read from a scan can contain wrong words; AURA marks such documents.
- It does not connect to outside calendars or email.
- AURA answers only on this computer, and only its first visitor can create an
  account, unless you change that. Before opening it wider, read
  [docs/deployment.md](docs/deployment.md).

MIT License. See [LICENSE](LICENSE).

