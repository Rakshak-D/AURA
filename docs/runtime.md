# Running and configuring

AURA needs Python 3.11 or newer and `requirements.txt`. It downloads nothing at
startup and loads no model itself: models run in Ollama or at a service you
connect.

Settings come from the environment or an untracked `.env`; `.env.example` lists
them. The useful ones:

| Name | Default | Meaning |
| --- | --- | --- |
| `DATA_DIR` | `data` | Database, signing key, logs |
| `PORT`, `HOST` | `8000`, `127.0.0.1` | Where it listens |
| `AURA_REGISTRATION` | `first` | Who may create an account: `first`, `open`, `closed` |
| `ALLOWED_HOSTS` | | Extra names AURA answers to |
| `AURA_OLLAMA_URL` | `http://127.0.0.1:11434` | Where Ollama answers |
| `AURA_OCR_LANGUAGES` | `eng` | Tesseract languages, such as `eng+deu` |
| `AURA_TESSERACT_PATH` | found by itself | The Tesseract program |
| `AURA_CONTEXT_WINDOW` | `8192` | Tokens the model may consider |
| `AURA_MAX_OUTPUT_TOKENS` | `1200` | Longest single reply |
| `AURA_MAX_STEPS` | `8` | Model turns for one message |

## Models and memory

AURA uses one chat model and, optionally, one small embedding model. A card with
6 GB holds a model of about 4 billion parameters with an 8192-token window. If
replies are slow, choose a smaller model before lowering the window. Models stay
loaded for 20 minutes after use. A model without tool support can talk but not
act, and AURA says so.

Without an embedding model, documents are searched by words only.

Keys for hosted models need a place for the encryption key: Windows Credential
Manager by itself, or elsewhere `AURA_PROVIDER_MASTER_KEY_FILE`, a file that
holds 32 random bytes in base64. Without one, AURA refuses to store a key.

## Scans and photos

If Tesseract is installed, AURA reads pages without text and picture files with
it, on this computer: up to 100 scanned pages per document. The document then
says that it was read from pictures. Without Tesseract everything else works, and
a scan is refused with that explanation instead of being stored empty.

## Health

`GET /health` says the process is alive. `GET /ready` returns 503 until the
database and folders are usable, and reports the reminder scheduler.
