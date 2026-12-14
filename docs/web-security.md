# Web and browser security

## Untrusted content

Task names, documents, search results, conversations and model replies are data.
The interface builds elements and text nodes only; nothing in `frontend/js` sets
HTML, which `tests/test_frontend_contracts.py` checks. Model replies support a
small part of Markdown through `frontend/js/prose.js`, and links always show
their real address.

The Content-Security-Policy allows scripts from AURA itself only, with no inline
scripts. Inline styles are allowed because positions on the day are computed.

## Tokens and WebSockets

Access tokens are kept in memory and attached only in `frontend/js/api.js`. The
longer-lived session is an HttpOnly cookie that scripts cannot read; see
[authentication.md](authentication.md).

Browser WebSockets use a one-use, 30-second ticket from
`POST /api/auth/ws-ticket`. The ticket is invalidated on the first handshake.
Authorization headers are supported for non-browser clients. The legacy
long-lived `?token=` form is retained temporarily for compatibility and must
not be used by browser code.

## HTTP headers and CORS

Responses include `Content-Security-Policy`, `X-Content-Type-Options`,
`X-Frame-Options`, `Referrer-Policy`, and a restrictive `Permissions-Policy`.
Authentication responses are marked `Cache-Control: no-store`. CORS uses the
explicit `ALLOWED_ORIGINS` configuration and does not enable wildcard origins
with credentials.

Requests addressed to an unknown host name get 421, so a web page elsewhere
cannot point its own name at this computer and read AURA through the browser.
Addresses, `localhost`, and the names in `ALLOWED_ORIGINS` and `ALLOWED_HOSTS` are
known.

## Upload boundary

Uploads require an allowlisted extension and compatible content type, reject
path separators and oversized bodies, normalize names, and are parsed from an
in-memory bounded byte buffer. A user filename is never used as a filesystem
path, and the original file is not kept: only its text is. Documents and their
passages are scoped to their owner. Pictures go to Tesseract, a separate process,
through a pipe with a time limit, and never touch the disk.

## Error and logging behavior

Clients receive generic internal-error responses. Authentication failures do
not return credentials or tokens. Server diagnostics use controlled messages;
request bodies, bearer tokens, and secrets must not be logged.

The legacy WebSocket query-token path remains for older non-browser clients.
Dictation is off until someone turns it on, because some browsers send audio to
their vendor to transcribe it; Settings says so.
