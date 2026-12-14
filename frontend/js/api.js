// Talking to AURA. The access token lives in memory only; a cookie that scripts
// cannot read renews it, so nothing sensitive is ever put in browser storage.

let token = null;
let renewing = null;
let onSignedOut = () => {};

export const whenSignedOut = (callback) => { onSignedOut = callback; };
export const isSignedIn = () => token !== null;

export class ApiError extends Error {
  constructor(message, status, code) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

function explain(body, status) {
  if (typeof body?.detail === "string") return body.detail;
  if (Array.isArray(body?.detail) && body.detail[0]?.msg) return body.detail[0].msg.replace(/^Value error, /, "");
  if (status === 429) return "That was a lot at once. Wait a moment and try again.";
  return "Something went wrong. Nothing was changed.";
}

async function send(method, path, { body, signal, raw } = {}) {
  const headers = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  let payload = body;
  if (body !== undefined && !(body instanceof FormData)) {
    headers["Content-Type"] = "application/json";
    payload = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(`/api${path}`, { method, headers, body: payload, signal, credentials: "same-origin" });
  } catch (error) {
    if (error.name === "AbortError") throw error;
    throw new ApiError("Aura is not answering. Check that it is still running.", 0, "offline");
  }
  if (response.ok) return raw ? response : response.status === 204 ? null : response.json();
  const found = await response.json().catch(() => null);
  throw new ApiError(explain(found, response.status), response.status, response.headers.get("X-AURA-Provider-Error"));
}

// Many requests can expire together; they all wait for one renewal.
export function renew() {
  renewing ??= send("POST", "/auth/refresh")
    .then((found) => { token = found.access_token; return true; })
    .catch((error) => {
      if (error.status === 401) { token = null; return false; }
      throw error;
    })
    .finally(() => { renewing = null; });
  return renewing;
}

export async function request(method, path, options) {
  try {
    return await send(method, path, options);
  } catch (error) {
    if (error.status !== 401) throw error;
    if (await renew()) return send(method, path, options);
    onSignedOut();
    throw error;
  }
}

export const get = (path, options) => request("GET", path, options);
export const post = (path, body, options) => request("POST", path, { body, ...options });
export const put = (path, body) => request("PUT", path, { body });
export const patch = (path, body) => request("PATCH", path, { body });
export const del = (path) => request("DELETE", path);

export async function signIn(identifier, password) {
  const found = await send("POST", "/auth/login", { body: { identifier, password } });
  token = found.access_token;
}
export const registration = () => send("GET", "/auth/registration");
export const register = (identifier, password, setup_code) => send("POST", "/auth/register", { body: { identifier, password, setup_code: setup_code || null } });
export async function changePassword(current_password, new_password) {
  token = (await post("/auth/password", { current_password, new_password })).access_token;
}
export async function signOut() {
  await send("POST", "/auth/logout").catch(() => {});
  token = null;
  onSignedOut();
}

// Server-sent events over fetch, so the request can carry a body and a token.
export async function stream(path, body, onEvent, signal) {
  const response = await post(path, body, { raw: true, signal });
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let pending = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    pending += value;
    const blocks = pending.split("\n\n");
    pending = blocks.pop();
    for (const block of blocks) {
      const [first, second] = block.split("\n");
      onEvent(first.slice(7), JSON.parse(second.slice(6)));
    }
  }
}
