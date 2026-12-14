// Runs the interface's own modules in Node: answers become text, sessions renew once.

import assert from "node:assert/strict";
import { test } from "node:test";
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { pathToFileURL } from "node:url";

const root = pathToFileURL(`${process.cwd()}/frontend/`);
registerHooks({
  resolve: (name, context, next) => name.startsWith("/static/") ? { url: new URL(name.slice(8), root).href, format: "module", shortCircuit: true } : next(name, context),
  load: (url, context, next) => url.startsWith(root.href) ? { format: "module", source: readFileSync(new URL(url)), shortCircuit: true } : next(url, context),
});

const { blocks } = await import(new URL("js/prose.js", root));
const api = await import(new URL("js/api.js", root));
const reply = (status, body) => new Response(body === undefined ? null : JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

test("prose keeps markup as text and numbers lists", () => {
  assert.deepEqual(blocks("# Title\n<b>x</b>\n\n- one\n- two"), [
    { kind: "h", text: "Title" }, { kind: "p", lines: ["<b>x</b>"] }, { kind: "ul", items: ["one", "two"], start: 1 },
  ]);
});

test("an expired session renews once for many requests, then each is retried", async () => {
  let renewals = 0;
  let valid = false;
  globalThis.fetch = async (url) => {
    if (String(url).endsWith("/auth/refresh")) { renewals++; valid = true; return reply(200, { access_token: "t" }); }
    return valid ? reply(200, { ok: true }) : reply(401, { detail: "expired" });
  };
  await Promise.all([api.get("/tasks"), api.get("/day"), api.get("/settings")]);
  assert.equal(renewals, 1);
});

test("a session that cannot be renewed signs the person out", async () => {
  let out = 0;
  api.whenSignedOut(() => out++);
  globalThis.fetch = async () => reply(401, { detail: "expired" });
  await assert.rejects(api.get("/tasks"));
  assert.ok(out >= 1);
});
