// A small, safe reader for what models write. It only ever produces elements
// and text nodes, so nothing in an answer can become markup or script.

import { html } from "/static/vendor/preact-htm-3.1.1/standalone.module.js";

const INLINE = /(`[^`\n]+`)|(\*\*|__)(?=\S)(.+?)(?<=\S)\2|(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])|\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s<>()]+[^\s<>().,;:!?'"])/g;

function inline(text) {
  const out = [];
  let from = 0;
  for (const found of text.matchAll(INLINE)) {
    if (found.index > from) out.push(text.slice(from, found.index));
    if (found[1]) out.push(html`<code>${found[1].slice(1, -1)}</code>`);
    else if (found[3]) out.push(html`<strong>${inline(found[3])}</strong>`);
    else if (found[4]) out.push(html`<em>${inline(found[4])}</em>`);
    else {
      // The real address is always on show, so a link cannot pretend to be another.
      const url = found[6] || found[7];
      out.push(html`${found[5] ? `${found[5]} ` : ""}<a href=${url} target="_blank" rel="noopener noreferrer">${url}</a>`);
    }
    from = found.index + found[0].length;
  }
  if (from < text.length) out.push(text.slice(from));
  return out;
}

const BULLET = /^\s*[-*•]\s+(.*)$/;
const NUMBER = /^\s*(\d+)[.)]\s+(.*)$/;
const HEADING = /^#{1,6}\s+(.*)$/;

export function blocks(source) {
  const lines = source.replace(/\r/g, "").split("\n");
  const out = [];
  let paragraph = [];
  const flush = () => {
    if (paragraph.length) out.push({ kind: "p", lines: paragraph });
    paragraph = [];
  };
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (line.trimStart().startsWith("```")) {
      flush();
      const code = [];
      while (++i < lines.length && !lines[i].trimStart().startsWith("```")) code.push(lines[i]);
      out.push({ kind: "code", text: code.join("\n") });
      continue;
    }
    const bullet = line.match(BULLET);
    const number = !bullet && line.match(NUMBER);
    const heading = line.match(HEADING);
    if (bullet || number) {
      flush();
      const kind = bullet ? "ul" : "ol";
      const last = out.at(-1);
      const list = last?.kind === kind ? last : out[out.push({ kind, items: [], start: number ? Number(number[1]) : 1 }) - 1];
      list.items.push(bullet ? bullet[1] : number[2]);
    } else if (heading) {
      flush();
      out.push({ kind: "h", text: heading[1] });
    } else if (!line.trim()) flush();
    else paragraph.push(line);
  }
  flush();
  return out;
}

export function Prose({ text }) {
  return blocks(text).map((block) => {
    if (block.kind === "code") return html`<pre><code>${block.text}</code></pre>`;
    if (block.kind === "h") return html`<p class="prose-heading">${inline(block.text)}</p>`;
    if (block.kind === "ul") return html`<ul>${block.items.map((item) => html`<li>${inline(item)}</li>`)}</ul>`;
    if (block.kind === "ol") return html`<ol start=${block.start}>${block.items.map((item) => html`<li>${inline(item)}</li>`)}</ol>`;
    return html`<p>${block.lines.map((line, i) => html`${i > 0 && html`<br />`}${inline(line)}`)}</p>`;
  });
}
