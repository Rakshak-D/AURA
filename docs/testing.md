# Testing and CI

AURA's default test suite is isolated and CPU-only. It uses temporary SQLite
databases and temporary runtime directories for every test. It does not use
`data/aura.db` or any real model: a scripted transport plays Ollama, and tests
say what the model answers.

Route-focused `TestClient` tests intentionally replace the startup database
initializer with a no-op after binding all database boundaries to the isolated
engine; this avoids creating production defaults while still exercising the
real request dependency, authentication, and shutdown lifecycle. Startup
behavior itself is covered separately by the subprocess foundation test with
an explicit temporary `DATA_DIR`.

## Local commands

Install the core and development dependencies:

```text
python -m pip install -r requirements-dev.txt
python -m pytest -m "not browser" --cov=backend.app
python -m compileall -q backend tests scripts
python -m ruff check backend tests scripts --select E4,E7,E9,F
node --test tests/frontend_contracts.test.mjs   # Node 22.15 or newer
```

## Browser tests

Browser tests drive the real interface against the real app with a scripted
model, and fail on any script error or request that leaves this computer:

```text
python -m pip install -r requirements-dev.txt -r requirements-browser.txt
python -m playwright install chromium
$env:AURA_RUN_BROWSER = "1"  # PowerShell
$env:AURA_BROWSER_CHANNEL = "msedge"  # optional: use an installed browser
python -m pytest -m browser -q
```

The CI browser job installs Chromium with system dependencies and runs the
same tests. Browser coverage is intentionally separate from the required
lightweight Python path.

## CI jobs

`.github/workflows/ci.yml` contains four jobs:

- Python tests, coverage, compileall, repository-wide core Ruff checks, and
  `pip check`.
- Frontend JavaScript syntax and static security checks.
- Playwright browser regressions, with the browser job depending on the first
  two jobs and preserving failure artifacts when present.
- Production container build, Compose/TLS validation, persistence restart, and
  backup/restore smoke checks.

## The prompt

`backend/app/agent/prompt.py` is worded by measurement on small local models.
Before changing it, try the same requests several times on the model you use:
wording that reads better to a person often makes a small model stop acting.
