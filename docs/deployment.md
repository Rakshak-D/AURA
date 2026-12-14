# AURA deployment

AURA is designed for a single host and one application process. SQLite, the
reminder scheduler, and WebSocket connections are process-local, so multiple
Uvicorn workers or replicas are not a supported deployment model.

## Prerequisites

- Docker Engine with Compose v2.
- A strong secret generated outside the repository, for example
  `openssl rand -hex 32`.

The image contains AURA only. Models run elsewhere; see
below.

## Base deployment

Create a local `.env` from `.env.example`, then set at least:

```dotenv
AUTH_SECRET_KEY=<unique-random-value-at-least-32-characters>
ALLOWED_ORIGINS=http://127.0.0.1:8000,http://localhost:8000
```

For environments that provide Docker secrets, use the optional
`docker-compose.secrets.yml` override. It reads the external secret through
`AUTH_SECRET_KEY_FILE` and never places its value in Compose YAML or logs:

```bash
printf '%s' "$(openssl rand -hex 32)" | docker secret create aura_auth_secret -
docker compose -f docker-compose.yml -f docker-compose.secrets.yml up -d
```

If Docker secrets are not available, inject `AUTH_SECRET_KEY` through the
runtime environment or an untracked `.env` file. Production rejects missing,
short, or placeholder authentication secrets.

Start the default localhost-only service:

```bash
docker compose build
docker compose up -d
curl http://127.0.0.1:8000/health
curl http://127.0.0.1:8000/ready
```

The first account needs the setup code from the log, because inside a container
every visitor looks like another device:

```bash
docker compose logs aura | grep "setup code"
```

After that nobody else can register; `AURA_REGISTRATION=open` changes it. See
[authentication.md](authentication.md).

Compose publishes only `127.0.0.1:8000` by default. For LAN access, set
`AURA_BIND_ADDRESS` explicitly and use an explicit `ALLOWED_ORIGINS` list. Do
not bind the service publicly without HTTPS, firewall rules, and a strong
secret. AURA refuses requests sent to a name it does not know: addresses,
`localhost` and the names in `ALLOWED_ORIGINS` work, others go in `ALLOWED_HOSTS`.

The container runs one Uvicorn worker with reload disabled. `health` is a
liveness probe. `ready` returns HTTP 503 until the database schema and core
writable directories are available.

## Persistence

Named volumes preserve state across container replacement:

| Volume | Contents |
| --- | --- |
| `aura_data` | SQLite database and application logs |
| `caddy_data` / `caddy_config` | TLS profile state only |

The SQLite database is `/var/lib/aura/data/aura.db` and includes the text of
documents. This does not provide multi-host coordination or exactly-once reminder
delivery.

## Models

Compose points AURA at the Ollama on the host through
`AURA_OLLAMA_URL=http://host.docker.internal:11434`. With Docker Desktop on
Windows or macOS that works as it is. On Linux, Ollama listens on 127.0.0.1 only,
which containers cannot reach: start it with `OLLAMA_HOST=0.0.0.0` and keep port
11434 closed to other machines in the firewall, because Ollama has no sign-in.

That one address is an exception made by whoever runs AURA. It cannot be set from
the browser, and plain connections to any other address are still refused.

For a hosted model, connect it under Settings and provide
`AURA_PROVIDER_MASTER_KEY_FILE` so its key can be stored.

## Scans and photos

Tesseract is left out of the image. To include it, for English:

```bash
docker compose build --build-arg WITH_OCR=true
```

## TLS and reverse proxy

The `tls` Compose profile uses Caddy and the checked-in `Caddyfile`:

```bash
AURA_DOMAIN=aura.example.test docker compose --profile tls up -d
```

For a real public domain, point DNS at the host, publish ports 80/443 through
the firewall, and set `ALLOWED_ORIGINS` to the actual HTTPS origin. Caddy's
automatic certificates are not claimed for a deployment without a real domain
and reachable DNS. Localhost mode does not require TLS or public DNS.

## Backup and restore

Use the SQLite backup API inside the running container rather than operating on
the developer checkout's `data/` directory:

```bash
mkdir -p /secure/backup
docker compose exec -T aura python scripts/backup.py backup /tmp/aura-backup.tar.gz
docker cp "$(docker compose ps -q aura):/tmp/aura-backup.tar.gz" \
  "/secure/backup/aura-$(date +%F).tar.gz"
```

To restore an archive, stop the application while retaining its named volumes,
run the actual restore implementation against the mounted persistent volume,
then start it again:

```bash
docker compose down
docker compose run --rm --no-deps --entrypoint python \
  -v /secure/backup:/tmp/restore:ro aura \
  scripts/backup.py restore /tmp/restore/aura-YYYY-MM-DD.tar.gz
docker compose up -d aura
```

The archive contains the database. It excludes `.env` files and secrets. Verify
archives on a temporary deployment before a production restore.

## Operations and limits

```bash
docker compose logs -f aura
docker compose restart aura
docker compose exec aura python scripts/reset_password.py NAME
docker compose down
```

Schema migrations run during startup and must complete before readiness. The
scheduler and WebSocket manager are process-local. Reminder delivery is
at-least-once, and a crash between delivery and the database update can cause
a duplicate. Do not configure multiple workers or replicas.

## Security checklist

- Keep `AUTH_SECRET_KEY` outside source control and rotate it if exposed.
- Keep the default bind address localhost unless LAN exposure is deliberate.
- Use HTTPS for public access and explicit CORS origins.
- Do not mount the repository, host root, or arbitrary writable directories.
- Leave `AURA_REGISTRATION` at `first`, or set `closed`, if strangers can reach it.
- Do not expose the data volume as HTTP files.
- Review `/ready`, logs, backups, and firewall state after upgrades.
