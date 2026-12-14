// Choosing a model: found on this computer, or connected by hand.

import { del, get, post, put } from "./api.js";
import { Confirm, Field, Problem, app, fail, html, toast, useEffect, useLoad, useState, useStore } from "./ui.js";

const gigabytes = (bytes) => (bytes ? `${(bytes / 1e9).toFixed(1)} GB` : "");
export const place = (locality) => ({ local: "on this computer", network: "on your network" }[locality] ?? "in the cloud");
const refreshStatus = () => get("/settings/models/status").then((model) => app.set({ model }));

// Prefer a model that can act; among those the largest one that plausibly fits.
const suggest = (models) => models.filter((m) => m.chat)
  .sort((a, b) => b.tools - a.tools || (a.size > 9e9) - (b.size > 9e9) || b.size - a.size)[0]?.id ?? "";

export function LocalModels({ onDone, current }) {
  const [look, setLook] = useState(0);
  const { data, error } = useLoad(() => get("/settings/models/detect"), [look]);
  const [chat, setChat] = useState("");
  const [meaning, setMeaning] = useState("");
  const [busy, setBusy] = useState(false);
  const found = data?.models ?? [];
  const talkers = found.filter((m) => m.chat);
  const embedders = found.filter((m) => m.embedding);
  useEffect(() => {
    if (!data) return;
    setChat(talkers.some((m) => m.id === current?.chat) ? current.chat : suggest(found));
    setMeaning(embedders.find((m) => m.id === current?.embedding)?.id ?? [...embedders].sort((a, b) => a.size - b.size)[0]?.id ?? "");
  }, [data]);

  if (error) return html`<${Problem} text=${error} />`;
  if (!data) return html`<p class="aside">Looking for models on this computer.</p>`;
  if (!data.running) {
    return html`<p>Aura runs on a model that stays on this computer. The simplest way to get one is
      <a href="https://ollama.com/download" target="_blank" rel="noopener noreferrer">Ollama</a>. Install and open it, then look again.</p>
      <button class="button" onClick=${() => setLook(look + 1)}>Look again</button>`;
  }
  if (!talkers.length) {
    return html`<p>Ollama is running but has no model to talk with. In a terminal, run</p>
      <pre><code>ollama pull qwen3:4b</code></pre>
      <p class="aside">About 2.5 GB, and it suits a graphics card with 6 GB of memory.</p>
      <button class="button" onClick=${() => setLook(look + 1)}>Look again</button>`;
  }
  const picked = talkers.find((m) => m.id === chat);
  const use = async (event) => {
    event.preventDefault();
    setBusy(true);
    try {
      await post("/settings/models/use-local", { chat_model: chat, embedding_model: meaning || null });
      await refreshStatus();
      onDone?.();
    } catch (problem) { fail(problem); }
    setBusy(false);
  };
  return html`<form onSubmit=${use}>
    <${Field} label="Talks and acts with">
      <select value=${chat} onChange=${(e) => setChat(e.target.value)}>
        ${talkers.map((m) => html`<option value=${m.id}>${m.id}, ${gigabytes(m.size)}${m.tools ? "" : ", cannot act"}</option>`)}
      </select><//>
    ${picked && !picked.tools && html`<p class="aside">This model can talk but not use tools, so it cannot add tasks or search your documents.</p>`}
    ${embedders.length > 0 && html`<${Field} label="Searches documents by meaning with">
      <select value=${meaning} onChange=${(e) => setMeaning(e.target.value)}>
        ${embedders.map((m) => html`<option value=${m.id}>${m.id}, ${gigabytes(m.size)}</option>`)}
        <option value="">Nothing, match words only</option>
      </select><//>`}
    <button class="button" disabled=${busy}>${current ? "Use these" : "Start with this"}</button>
  </form>`;
}

// What the conversation shows before any model is chosen.
export function ModelSetup() {
  return html`<div class="setup">
    <h2 class="voice">One thing before we talk.</h2>
    <p>I need a language model to understand you and act. Your calendar, tasks and reminders already work without one.</p>
    <${LocalModels} />
    <p class="aside">Using a hosted model instead? <a href="#settings/model">Connect one in Settings</a>.</p>
  </div>`;
}

function Connection({ item, onChange }) {
  const [key, setKey] = useState("");
  const [models, setModels] = useState(null);
  const [said, setSaid] = useState(null);
  const test = async () => {
    setSaid("Checking.");
    try {
      const result = await post(`/settings/models/connections/${item.id}/test`);
      setSaid(result.status === "connected" ? "It answers." : result.message);
      if (result.status === "connected") setModels((await get(`/settings/models/connections/${item.id}/models`)).models ?? []);
    } catch (error) { setSaid(error.message); }
  };
  const choose = async (model_id) => {
    try {
      await put("/settings/models/roles/chat", { connection_id: item.id, model_id });
      await refreshStatus();
      toast(`Aura now talks with ${model_id}.`);
      onChange();
    } catch (error) { fail(error); }
  };
  const saveKey = async (event) => {
    event.preventDefault();
    try {
      await put(`/settings/models/connections/${item.id}/credential`, { api_key: key });
      setKey("");
      toast("The key is stored encrypted.");
      onChange();
    } catch (error) { fail(error); }
  };
  return html`<div class="connection">
    <div class="line"><strong>${item.name}</strong><span class="aside">${item.base_url || "on this computer"}</span>
      <button class="link" type="button" onClick=${test}>Check</button>
      <${Confirm} sure="Remove for good" onConfirm=${() => del(`/settings/models/connections/${item.id}`).then(() => { onChange(); refreshStatus(); }, fail)}>Remove<//></div>
    ${item.provider_type !== "ollama" && html`<form class="line" onSubmit=${saveKey}>
      <input type="password" autocomplete="off" aria-label="API key for ${item.name}" placeholder=${item.has_api_key ? "Key stored. Paste a new one to replace it" : "Paste the API key"} value=${key} onInput=${(e) => setKey(e.target.value)} />
      <button class="button plain" disabled=${!key}>Store key</button></form>`}
    ${said && html`<p class="aside" role="status">${said}</p>`}
    ${models?.length > 0 && html`<${Field} label="Talk with"><select onChange=${(e) => e.target.value && choose(e.target.value)}>
      <option value="">Choose a model</option>${models.map((m) => html`<option value=${m.id}>${m.id}</option>`)}</select><//>`}
  </div>`;
}

export function ModelSettings() {
  const { model } = useStore(app);
  const [turn, setTurn] = useState(0);
  const { data, error } = useLoad(() => get("/settings/models"), [turn, model?.model_id]);
  const [adding, setAdding] = useState(false);
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const again = () => setTurn((now) => now + 1);
  if (error) return html`<${Problem} text=${error} />`;
  if (!data) return null;
  const add = async (event) => {
    event.preventDefault();
    try {
      await post("/settings/models/connections", { name, provider_type: "openai_compatible", base_url: url });
      setAdding(false); setName(""); setUrl("");
      again();
    } catch (problem) { fail(problem); }
  };
  const status = { ready: "ready", asleep: "ready, and loads into memory on first use", unavailable: "not reachable right now", blocked: "blocked, because it is in the cloud", none: "" }[model?.state];
  return html`
    <p>${model?.model_id ? html`Aura talks with <strong>${model.model_id}</strong>, ${place(model.locality)}: ${status}.` : "No model is chosen yet."}</p>
    <${LocalModels} current=${{ chat: data.roles.chat?.model_id, embedding: data.roles.embedding?.model_id }} onDone=${() => { again(); toast("Saved."); }} />
    <label class="switch"><input type="checkbox" role="switch" checked=${data.local_only} onChange=${(e) => put("/settings/models/local-only", { enabled: e.target.checked }).then(() => { again(); refreshStatus(); }, fail)} />
      <span>Keep everything on this computer<small>While this is on, Aura refuses to contact any model outside it.</small></span></label>
    <h3>Other connections</h3>
    ${data.connections.map((item) => html`<${Connection} key=${item.id} item=${item} onChange=${again} />`)}
    ${adding
      ? html`<form onSubmit=${add}>
          <p class="aside">Any service that speaks the OpenAI format. What you say, and the parts of your day needed to answer, are sent to it.</p>
          <${Field} label="Name"><input required maxlength="100" value=${name} onInput=${(e) => setName(e.target.value)} /><//>
          <${Field} label="Address"><input required type="url" placeholder="https://api.example.com/v1" value=${url} onInput=${(e) => setUrl(e.target.value)} /><//>
          <div class="row"><button class="button">Connect</button><button type="button" class="button plain" onClick=${() => setAdding(false)}>Cancel</button></div></form>`
      : html`<button class="link" onClick=${() => setAdding(true)}>Connect a hosted model</button>`}`;
}
