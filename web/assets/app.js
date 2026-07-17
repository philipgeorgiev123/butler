const thread = document.getElementById("thread");
const promptEl = document.getElementById("prompt");
const form = document.getElementById("composer");
const sendBtn = document.getElementById("btn-send");
const resetBtn = document.getElementById("btn-reset");
const taskList = document.getElementById("task-list");
const nudgeBanner = document.getElementById("nudge-banner");
const nudgeText = document.getElementById("nudge-text");
const dismissNudges = document.getElementById("btn-dismiss-nudges");

let busy = false;
let filter = "open";
let currentAssistantEl = null;

function el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
}

function appendMessage(role, content, toolEvents) {
  const wrap = el("div", `msg ${role}`);
  wrap.appendChild(el("div", "meta", role === "user" ? "You" : "Butler"));
  const body = el("div", "body", content || "");
  wrap.appendChild(body);
  if (toolEvents && toolEvents.length) {
    const tools = el("div", "tool-lines");
    for (const t of toolEvents) {
      const line = typeof t === "string" ? t : `${t.name}(${JSON.stringify(t.args || {})})`;
      tools.appendChild(el("div", null, line));
    }
    wrap.appendChild(tools);
  }
  thread.appendChild(wrap);
  thread.scrollTop = thread.scrollHeight;
  return { wrap, body };
}

function setBusy(v) {
  busy = v;
  sendBtn.disabled = v;
  promptEl.disabled = v;
}

async function loadSession() {
  const res = await fetch("/api/session");
  const data = await res.json();
  thread.innerHTML = "";
  for (const m of data.messages || []) {
    appendMessage(m.role, m.content, m.tool_events);
  }
  if (!(data.messages || []).length) {
    appendMessage(
      "assistant",
      "I'm Butler. Tell me what to track, when to remind you, or ask what's on your list."
    );
  }
}

async function loadTasks() {
  const qs =
    filter === "all"
      ? "?include_done=true"
      : filter === "done"
        ? "?status=done&include_done=true"
        : "?status=open";
  const res = await fetch(`/api/tasks${qs}`);
  const data = await res.json();
  taskList.innerHTML = "";
  const tasks = data.tasks || [];
  if (!tasks.length) {
    taskList.appendChild(el("li", "empty", "No tasks yet."));
    return;
  }
  for (const t of tasks) {
    const li = el("li", `task-item${t.status === "done" ? " done" : ""}`);
    li.appendChild(el("div", "title", t.title));
    const bits = [`#${t.id}`, t.status];
    if (t.due_at) bits.push(`due ${new Date(t.due_at).toLocaleString()}`);
    if (t.remind_at) bits.push(`remind ${new Date(t.remind_at).toLocaleString()}`);
    li.appendChild(el("div", "sub", bits.join(" · ")));
    if (t.status !== "done") {
      const row = el("div", "row");
      const done = el("button", null, "Done");
      done.type = "button";
      done.addEventListener("click", async () => {
        await fetch(`/api/tasks/${t.id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ status: "done" }),
        });
        loadTasks();
      });
      row.appendChild(done);
      li.appendChild(row);
    }
    taskList.appendChild(li);
  }
}

async function loadNudges() {
  const res = await fetch("/api/nudges");
  const data = await res.json();
  const nudges = data.nudges || [];
  if (!nudges.length) {
    nudgeBanner.classList.add("hidden");
    return;
  }
  nudgeText.textContent = nudges.map((n) => n.message).join(" · ");
  nudgeBanner.classList.remove("hidden");
}

async function parseSse(response, onEvent) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const parts = buffer.split("\n\n");
    buffer = parts.pop() || "";
    for (const part of parts) {
      const line = part.split("\n").find((l) => l.startsWith("data:"));
      if (!line) continue;
      const raw = line.slice(5).trim();
      if (!raw) continue;
      try {
        onEvent(JSON.parse(raw));
      } catch (_) {}
    }
  }
}

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  if (busy) return;
  const text = promptEl.value.trim();
  if (!text) return;
  promptEl.value = "";
  autoSize();
  appendMessage("user", text);
  const { body, wrap } = appendMessage("assistant", "");
  currentAssistantEl = body;
  const toolBox = el("div", "tool-lines");
  toolBox.style.display = "none";
  wrap.appendChild(toolBox);

  setBusy(true);
  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: text }),
    });
    if (!res.ok) {
      body.textContent = `Error: ${res.status}`;
      return;
    }
    let assembled = "";
    await parseSse(res, (ev) => {
      if (ev.type === "token") {
        assembled += ev.text || "";
        body.textContent = assembled;
        thread.scrollTop = thread.scrollHeight;
      } else if (ev.type === "tool") {
        toolBox.style.display = "block";
        toolBox.appendChild(el("div", null, `${ev.name}(${JSON.stringify(ev.args || {})})`));
        thread.scrollTop = thread.scrollHeight;
      } else if (ev.type === "done") {
        body.textContent = ev.content || assembled;
      } else if (ev.type === "error") {
        body.textContent = `Error: ${ev.message}`;
      }
    });
  } catch (err) {
    body.textContent = `Error: ${err.message || err}`;
  } finally {
    setBusy(false);
    currentAssistantEl = null;
    loadTasks();
    loadNudges();
    promptEl.focus();
  }
});

promptEl.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    form.requestSubmit();
  }
});

function autoSize() {
  promptEl.style.height = "auto";
  promptEl.style.height = Math.min(160, promptEl.scrollHeight) + "px";
}
promptEl.addEventListener("input", autoSize);

resetBtn.addEventListener("click", async () => {
  if (busy) return;
  await fetch("/api/chat/reset", { method: "POST" });
  await loadSession();
});

dismissNudges.addEventListener("click", async () => {
  await fetch("/api/nudges/dismiss", { method: "POST" });
  loadNudges();
});

document.querySelectorAll(".filter").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".filter").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    filter = btn.dataset.filter;
    loadTasks();
  });
});

loadSession();
loadTasks();
loadNudges();
setInterval(loadNudges, 15000);
setInterval(loadTasks, 20000);
