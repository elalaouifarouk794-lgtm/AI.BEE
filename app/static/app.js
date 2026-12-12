"use strict";

const STORE_KEY = "nova.conversations.v1";
const ACTIVE_KEY = "nova.active";
const MODEL_KEY = "nova.model";
const MAX_INPUT = 8000;

const els = {
  conversations: document.getElementById("conversations"),
  messages: document.getElementById("messages"),
  form: document.getElementById("composer"),
  input: document.getElementById("input"),
  send: document.getElementById("send"),
  modelSelect: document.getElementById("model-select"),
  chatTitle: document.getElementById("chat-title"),
  chatSub: document.getElementById("chat-sub"),
  newChat: document.getElementById("new-chat"),
  statusDot: document.getElementById("statusDot"),
  statusText: document.getElementById("statusText"),
  toolStatus: document.getElementById("tool-status"),
  charCount: document.getElementById("char-count"),
};

let conversations = loadConversations();
let activeId = localStorage.getItem(ACTIVE_KEY) || "";
let streaming = false;
let controller = null;
let current = null; // { msg, el, contentEl, toolsEl }

/* ------------------------------------------------------------------ storage */

function newId() {
  if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
  return `c-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function loadConversations() {
  try {
    const raw = JSON.parse(localStorage.getItem(STORE_KEY) || "[]");
    return Array.isArray(raw) ? raw : [];
  } catch {
    return [];
  }
}

function persist() {
  localStorage.setItem(STORE_KEY, JSON.stringify(conversations));
  if (activeId) localStorage.setItem(ACTIVE_KEY, activeId);
  else localStorage.removeItem(ACTIVE_KEY);
}

function activeConv() {
  return conversations.find((c) => c.id === activeId) || null;
}

function ensureActive() {
  let conv = activeConv();
  if (!conv) {
    conv = {
      id: newId(),
      title: "New chat",
      createdAt: Date.now(),
      updatedAt: Date.now(),
      messages: [],
    };
    conversations.unshift(conv);
    activeId = conv.id;
    persist();
  }
  return conv;
}

/* ------------------------------------------------------------------ rendering */

function renderSidebar() {
  els.conversations.innerHTML = "";
  const sorted = [...conversations].sort((a, b) => b.updatedAt - a.updatedAt);
  if (!sorted.length) {
    const empty = document.createElement("p");
    empty.className = "conv-empty";
    empty.textContent = "No conversations yet.";
    els.conversations.appendChild(empty);
    return;
  }
  for (const conv of sorted) {
    const item = document.createElement("div");
    item.className = "conversation" + (conv.id === activeId ? " active" : "");

    const open = document.createElement("button");
    open.type = "button";
    open.className = "conversation-open";

    const title = document.createElement("span");
    title.className = "conv-title";
    title.textContent = conv.title || "Untitled";

    const snippet = document.createElement("span");
    snippet.className = "conv-snippet";
    const last = [...conv.messages].reverse().find((m) => m.content && m.content.trim());
    snippet.textContent = last ? last.content.slice(0, 90) : "No messages";

    open.append(title, snippet);
    open.addEventListener("click", () => {
      activeId = conv.id;
      persist();
      renderSidebar();
      renderMessages();
    });

    const del = document.createElement("button");
    del.type = "button";
    del.className = "conversation-delete";
    del.title = "Delete conversation";
    del.textContent = "×";
    del.addEventListener("click", (event) => {
      event.stopPropagation();
      deleteConversation(conv.id);
    });

    item.append(open, del);
    els.conversations.appendChild(item);
  }
}

function buildWelcome() {
  const wrap = document.createElement("div");
  wrap.className = "welcome";

  const title = document.createElement("h2");
  title.textContent = "What should I help you with?";

  const copy = document.createElement("p");
  copy.textContent =
    "Ask a question, search the web, run code, or work with files in the workspace.";

  const suggestions = document.createElement("div");
  suggestions.className = "suggestions";

  const prompts = [
    "Summarize the latest news about artificial intelligence",
    "What is 128 * 37?",
    "List the files in the workspace",
    "Search the web for the latest FastAPI release and summarize it",
  ];

  for (const prompt of prompts) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "suggestion";
    button.textContent = prompt;
    button.addEventListener("click", () => {
      els.input.value = prompt;
      autosize();
      send();
    });
    suggestions.appendChild(button);
  }

  wrap.append(title, copy, suggestions);
  return wrap;
}

function buildToolEl(evt) {
  const details = document.createElement("details");
  details.className = "tool-row " + (evt.status || "done");

  const summary = document.createElement("summary");
  const input = evt.input && Object.keys(evt.input).length ? ` — ${JSON.stringify(evt.input)}` : "";
  summary.textContent = `${evt.name} · ${evt.status || "done"}${input}`;
  details.appendChild(summary);

  const pre = document.createElement("pre");
  pre.textContent = JSON.stringify(
    { input: evt.input ?? null, output: evt.output ?? null },
    null,
    2,
  );
  details.appendChild(pre);
  return details;
}

function buildMessageEl(msg) {
  const wrap = document.createElement("div");
  wrap.className = `message ${msg.role}`;

  if (msg.role === "user") {
    const bubble = document.createElement("div");
    bubble.className = "bubble user-bubble";
    bubble.textContent = msg.content;
    wrap.appendChild(bubble);
    return wrap;
  }

  const avatar = document.createElement("div");
  avatar.className = "avatar assistant";
  avatar.textContent = "N";

  const bubble = document.createElement("div");
  bubble.className = "bubble assistant-bubble";

  const content = document.createElement("div");
  content.className = "content";
  content.innerHTML = renderMarkdown(msg.content || "");

  const tools = document.createElement("div");
  tools.className = "tool-list";
  for (const evt of msg.tools || []) tools.appendChild(buildToolEl(evt));

  bubble.append(content, tools);
  wrap.append(avatar, bubble);
  return wrap;
}

function renderMessages() {
  const conv = activeConv();
  els.messages.innerHTML = "";
  current = null;

  if (!conv || conv.messages.length === 0) {
    els.chatTitle.textContent = "New chat";
    els.chatSub.textContent = "";
    els.messages.appendChild(buildWelcome());
    return;
  }

  els.chatTitle.textContent = conv.title || "Chat";
  els.chatSub.textContent = `${conv.messages.filter((m) => m.role === "user").length} message(s)`;

  for (const msg of conv.messages) els.messages.appendChild(buildMessageEl(msg));
  scrollToBottom();
}

function scrollToBottom() {
  els.messages.scrollTop = els.messages.scrollHeight;
}

function autosize() {
  els.input.style.height = "auto";
  els.input.style.height = `${Math.min(els.input.scrollHeight, 220)}px`;
  els.charCount.textContent = `${els.input.value.length}/${MAX_INPUT}`;
}

function setStreaming(on) {
  streaming = on;
  els.send.textContent = on ? "Stop" : "Send";
  els.send.classList.toggle("stop", on);
  els.input.readOnly = on;
  document.body.classList.toggle("streaming", on);
  if (!on) els.toolStatus.hidden = true;
}

/* ------------------------------------------------------------------ streaming */

function startAssistantMessage() {
  const conv = activeConv();
  if (!conv) return null;
  const msg = { role: "assistant", content: "", tools: [] };
  conv.messages.push(msg);

  const el = buildMessageEl(msg);
  el.classList.add("streaming");
  el.querySelector(".content").innerHTML =
    '<span class="typing"><span></span><span></span><span></span></span>';
  els.messages.appendChild(el);

  current = { msg, el, contentEl: el.querySelector(".content"), toolsEl: el.querySelector(".tool-list") };
  scrollToBottom();
  return current;
}

function appendToken(delta) {
  if (!current) return;
  current.msg.content += delta;
  current.contentEl.innerHTML = renderMarkdown(current.msg.content);
  scrollToBottom();
}

function addToolEvent(evt) {
  if (!current) return;
  current.msg.tools = current.msg.tools || [];
  current.msg.tools.push(evt);
  current.toolsEl.appendChild(buildToolEl(evt));
  els.toolStatus.hidden = false;
  els.toolStatus.textContent =
    evt.status === "running"
      ? `Using ${evt.name}…`
      : evt.status === "error"
        ? `${evt.name} failed`
        : `${evt.name} done`;
  scrollToBottom();
}

function finishAssistant(message) {
  if (!current) return;
  if (!current.msg.content.trim() && message) current.msg.content = message;
  current.el.classList.remove("streaming");
  current.contentEl.innerHTML = renderMarkdown(current.msg.content);
  current = null;
}

function handleEvent(event, data) {
  if (event === "token") {
    appendToken(data.delta || "");
  } else if (event === "tool") {
    addToolEvent(data);
  } else if (event === "done") {
    finishAssistant(data.content);
    setStreaming(false);
    touchActive();
  } else if (event === "error") {
    if (current) {
      current.msg.content += `${current.msg.content ? "\n\n" : ""}⚠️ ${data.message}`;
      current.el.classList.remove("streaming");
      current.contentEl.innerHTML = renderMarkdown(current.msg.content);
      current = null;
    }
    setStreaming(false);
    touchActive();
  }
}

async function streamChat(messages, model, signal) {
  const response = await fetch("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ messages, model }),
    signal,
  });

  if (!response.ok || !response.body) {
    let detail = `Request failed (${response.status})`;
    try {
      detail = await response.text();
    } catch {
      /* keep default */
    }
    throw new Error(detail);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    let boundary;
    while ((boundary = buffer.indexOf("\n\n")) !== -1) {
      const rawEvent = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);

      let event = "message";
      const dataLines = [];
      for (const line of rawEvent.split("\n")) {
        if (line.startsWith("event:")) event = line.slice(6).trim();
        else if (line.startsWith("data:")) dataLines.push(line.slice(5).replace(/^ /, ""));
      }
      if (!dataLines.length) continue;

      let data;
      try {
        data = JSON.parse(dataLines.join("\n"));
      } catch {
        continue;
      }
      handleEvent(event, data);
    }
  }
}

/* ------------------------------------------------------------------ actions */

async function send() {
  if (streaming) {
    if (controller) controller.abort();
    return;
  }
  const text = els.input.value.trim();
  if (!text) return;

  const conv = ensureActive();
  if (conv.title === "New chat") {
    conv.title = text.length > 60 ? `${text.slice(0, 60)}…` : text;
  }

  conv.messages.push({ role: "user", content: text });
  els.input.value = "";
  autosize();
  renderMessages();
  scrollToBottom();

  const history = conv.messages.map((m) => ({ role: m.role, content: m.content }));

  controller = new AbortController();
  setStreaming(true);
  startAssistantMessage();

  try {
    await streamChat(history, els.modelSelect.value, controller.signal);
  } catch (err) {
    if (err && err.name === "AbortError") {
      if (current) {
        current.msg.content += "\n\n_Stopped._";
        current.contentEl.innerHTML = renderMarkdown(current.msg.content);
        current.el.classList.remove("streaming");
        current = null;
      }
    } else if (current) {
      current.msg.content += `\n\n⚠️ ${err.message}`;
      current.contentEl.innerHTML = renderMarkdown(current.msg.content);
      current.el.classList.remove("streaming");
      current = null;
    }
    setStreaming(false);
    touchActive();
  } finally {
    controller = null;
  }
  persist();
}

function touchActive() {
  const conv = activeConv();
  if (!conv) return;
  conv.updatedAt = Date.now();
  if (conv.title === "New chat") {
    const first = conv.messages.find((m) => m.role === "user");
    if (first) conv.title = first.content.length > 60 ? `${first.content.slice(0, 60)}…` : first.content;
  }
  renderSidebar();
}

function newChat() {
  const conv = {
    id: newId(),
    title: "New chat",
    createdAt: Date.now(),
    updatedAt: Date.now(),
    messages: [],
  };
  conversations.unshift(conv);
  activeId = conv.id;
  persist();
  renderSidebar();
  renderMessages();
  els.input.focus();
}

function deleteConversation(id) {
  conversations = conversations.filter((c) => c.id !== id);
  if (activeId === id) {
    const next = conversations[0];
    if (next) activeId = next.id;
    else {
      const conv = {
        id: newId(),
        title: "New chat",
        createdAt: Date.now(),
        updatedAt: Date.now(),
        messages: [],
      };
      conversations.unshift(conv);
      activeId = conv.id;
    }
  }
  persist();
  renderSidebar();
  renderMessages();
}

/* ------------------------------------------------------------------ markdown */

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[ch]));
}

function inlineMarkdown(text) {
  let source = escapeHtml(text);
  const codeSpans = [];

  source = source.replace(/`([^`\n]+)`/g, (_match, code) => {
    codeSpans.push(code);
    return `\u0000${codeSpans.length - 1}\u0000`;
  });

  source = source.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
  source = source.replace(/(^|[^\w*])\*([^*\n]+)\*(?!\*)/g, "$1<em>$2</em>");
  source = source.replace(
    /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
    '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>',
  );

  source = source.replace(/\u0000(\d+)\u0000/g, (_match, index) => `<code>${codeSpans[Number(index)]}</code>`);
  return source;
}

function renderMarkdown(source) {
  const text = String(source ?? "");
  const out = [];
  const lines = text.split("\n");
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];

    const fence = line.match(/^```(\w*)\s*$/);
    if (fence) {
      const language = fence[1] || "";
      const code = [];
      i += 1;
      while (i < lines.length && !/^```\s*$/.test(lines[i])) {
        code.push(lines[i]);
        i += 1;
      }
      i += 1; // closing fence
      out.push(
        `<pre><button class="copy-btn" type="button">Copy</button><code class="language-${escapeHtml(
          language,
        )}">${escapeHtml(code.join("\n"))}</code></pre>`,
      );
      continue;
    }

    if (!line.trim()) {
      i += 1;
      continue;
    }

    const block = [];
    while (i < lines.length && lines[i].trim() !== "") {
      block.push(lines[i]);
      i += 1;
    }

    const isTable =
      block.length >= 2 &&
      block.slice(0, 2).every((l) => /^\s*\|.*\|\s*$/.test(l)) &&
      /^\s*\|?[\s:|-]+\|?\s*$/.test(block[1]);

    if (isTable) {
      const cells = (line) =>
        line
          .trim()
          .replace(/^\|/, "")
          .replace(/\|$/, "")
          .split("|")
          .map((c) => c.trim());
      const header = cells(block[0]);
      const rows = block.slice(2).map(cells);
      out.push(
        "<table><thead><tr>" +
          header.map((c) => `<th>${inlineMarkdown(c)}</th>`).join("") +
          "</tr></thead><tbody>" +
          rows
            .map((r) => "<tr>" + r.map((c) => `<td>${inlineMarkdown(c)}</td>`).join("") + "</tr>")
            .join("") +
          "</tbody></table>",
      );
    } else if (block.every((l) => /^\s*[-*]\s+/.test(l))) {
      out.push(
        `<ul>${block.map((l) => `<li>${inlineMarkdown(l.replace(/^\s*[-*]\s+/, ""))}</li>`).join("")}</ul>`,
      );
    } else if (block.every((l) => /^\s*\d+[.)]\s+/.test(l))) {
      out.push(
        `<ol>${block.map((l) => `<li>${inlineMarkdown(l.replace(/^\s*\d+[.)]\s+/, ""))}</li>`).join("")}</ol>`,
      );
    } else if (block.length === 1 && /^\s*---\s*$/.test(block[0])) {
      out.push("<hr>");
    } else if (block.length === 1 && /^#{1,6}\s+/.test(block[0])) {
      const match = block[0].match(/^(#{1,6})\s+(.*)$/);
      out.push(`<h${match[1].length}>${inlineMarkdown(match[2])}</h${match[1].length}>`);
    } else {
      out.push(`<p>${block.map((l) => inlineMarkdown(l)).join("<br>")}</p>`);
    }
  }

  return out.join("\n");
}

/* ------------------------------------------------------------------ bootstrap */

async function loadModels() {
  try {
    const response = await fetch("/api/models");
    if (!response.ok) return;
    const data = await response.json();
    const models = data.models || [];
    els.modelSelect.innerHTML = "";
    for (const model of models) {
      const option = document.createElement("option");
      option.value = model;
      option.textContent = model;
      els.modelSelect.appendChild(option);
    }
    const saved = localStorage.getItem(MODEL_KEY);
    els.modelSelect.value = saved && models.includes(saved) ? saved : data.default || models[0] || "";
  } catch {
    /* server unavailable; keep the default select */
  }
}

async function checkHealth() {
  try {
    const response = await fetch("/api/health");
    const data = await response.json();
    if (data.status === "ok") {
      els.statusDot.className = "dot ok";
      els.statusText.textContent = `Online · ${data.model}`;
    } else {
      els.statusDot.className = "dot warn";
      els.statusText.textContent = "API key missing";
    }
  } catch {
    els.statusDot.className = "dot down";
    els.statusText.textContent = "Offline";
  }
}

function bindEvents() {
  els.form.addEventListener("submit", (event) => {
    event.preventDefault();
    send();
  });

  els.input.addEventListener("input", () => {
    autosize();
  });

  els.input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !streaming) {
      event.preventDefault();
      send();
    }
  });

  els.newChat.addEventListener("click", newChat);

  els.messages.addEventListener("click", (event) => {
    const button = event.target.closest(".copy-btn");
    if (!button) return;
    const code = button.parentElement.querySelector("code");
    if (!code) return;
    navigator.clipboard.writeText(code.textContent).then(
      () => {
        button.textContent = "Copied";
        setTimeout(() => (button.textContent = "Copy"), 1200);
      },
      () => {},
    );
  });

  els.modelSelect.addEventListener("change", () => {
    localStorage.setItem(MODEL_KEY, els.modelSelect.value);
  });
}

async function init() {
  bindEvents();
  renderSidebar();
  ensureActive();
  renderMessages();
  autosize();
  await loadModels();
  await checkHealth();
}

document.addEventListener("DOMContentLoaded", init);