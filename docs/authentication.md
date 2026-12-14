# Authentication and authorization

AURA uses local username/email identifiers, Argon2id password hashes through
`pwdlib`, and short-lived HS256 bearer access tokens. Passwords and hashes are
never returned by API responses or exports.

`POST /api/auth/register` creates a user. Who may do that is set by
`AURA_REGISTRATION`:

| Value | Meaning |
| --- | --- |
| `first` (default) | Only until somebody has an account |
| `open` | Anyone who can reach AURA |
| `closed` | Nobody |

In `first` mode, creating the account from this computer needs nothing more.
From anywhere else it also needs the setup code that AURA prints when it starts
without an account, so that a stranger on the network cannot claim it first. A
new code is made at each start. `GET /api/auth/registration` tells the sign-in
page which of these applies.

`POST /api/auth/login` returns a
bearer token; `GET /api/auth/me` returns the safe profile. Send the token as
`Authorization: Bearer <token>` to protected APIs. Tokens contain only a user
subject, issued-at, expiry, and `access` purpose. Each request resolves the
subject against SQLite, so disabled users are rejected immediately.

Signing in also sets `aura_session`, an HttpOnly, SameSite=Strict cookie limited
to `/api/auth`. `POST /api/auth/refresh` exchanges it for a new access token for
30 days. It is bound to the password: `POST /api/auth/password` signs out every
other browser. `POST /api/auth/logout` clears it.

A forgotten password is replaced on the computer AURA runs on, with
`python scripts/reset_password.py NAME`. Other browsers are signed out when their
access token expires, at most 30 minutes later.

Data from versions without accounts is preserved. If it belongs to one person,
the first account takes it over. Otherwise set `AUTH_BOOTSTRAP_TOKEN` out of band and call
`POST /api/auth/bootstrap` once with the token, identifier, and a new password.
Bootstrap is rejected unless exactly one legacy user remains; no production
password is hard-coded.

Protected operations derive ownership exclusively from the authenticated user.
Client `user_id` values are not authority. Every record, document passage and
conversation is looked up by that identity.

The browser keeps the access token in memory only (`frontend/js/api.js`) and
renews it once when it expires. This does not protect against a same-origin XSS
compromise; AURA therefore renders API and model
content as text and applies a browser security policy.

Browser WebSockets obtain `POST /api/auth/ws-ticket` with the bearer header.
The returned ticket is one-use and expires after 30 seconds; it is the only
credential placed in the browser WebSocket URL. Direct bearer headers remain
supported for non-browser clients. The legacy `?token=` query form remains
temporarily for compatibility and should not be used by browser code because
URLs can appear in proxy or diagnostic logs.

`AUTH_SECRET_KEY` must be a unique random value of at least 32 characters in
production. In development AURA creates one in `data/signing.key` when none, or a
published placeholder, is set. `ALLOWED_ORIGINS` is an explicit comma-separated list; wildcard
origins with credentials are not supported. Login, registration, and ticket
issuance use the existing SlowAPI limiter.
