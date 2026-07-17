export type ToolEvent = {
  name: string;
  args?: Record<string, unknown>;
  result?: string;
};

export type ChatMessage = {
  role: "user" | "assistant";
  content: string;
  tool_events?: ToolEvent[];
};

export type Task = {
  id: string;
  title: string;
  notes?: string;
  status: string;
  priority: number;
  due_at?: string | null;
  remind_at?: string | null;
  tags?: string[];
  source?: string;
  created_at?: string;
  updated_at?: string;
  [key: string]: unknown;
};

export type Nudge = {
  id: string;
  task_id: string;
  message: string;
  created_at: string;
  type?: "reminder" | "brief" | "overdue" | string;
  dismissed?: boolean;
};

async function json<T>(res: Response): Promise<T> {
  if (!res.ok) {
    const text = await res.text();
    throw new Error(text || `HTTP ${res.status}`);
  }
  return res.json() as Promise<T>;
}

export async function fetchSession() {
  return json<{ session_id: string; messages: ChatMessage[] }>(
    await fetch("/api/session"),
  );
}

export async function resetChat() {
  return json<{ ok: boolean }>(await fetch("/api/chat/reset", { method: "POST" }));
}

export async function fetchTasks(filter: "open" | "done" | "all") {
  // Open includes snoozed (still active — reminders keep firing for them).
  const qs =
    filter === "all"
      ? "?include_done=true"
      : filter === "done"
        ? "?status=done&include_done=true"
        : "?include_done=false";
  return json<{ tasks: Task[] }>(await fetch(`/api/tasks${qs}`));
}

export async function patchTask(id: string, body: Partial<Task>) {
  return json<{ task: Task }>(
    await fetch(`/api/tasks/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  );
}

export async function fetchNudges() {
  return json<{ nudges: Nudge[] }>(await fetch("/api/nudges"));
}

export async function dismissNudges() {
  return json<{ ok: boolean }>(
    await fetch("/api/nudges/dismiss", { method: "POST" }),
  );
}

export type BillingInfo = {
  enabled: boolean;
  balance_usd?: number | null;
  source?: string;
  updated_at?: string | null;
  live_configured?: boolean;
  currency?: string;
  error?: string | null;
};

export async function fetchBilling() {
  return json<BillingInfo>(await fetch("/api/billing"));
}

export async function refreshBilling() {
  return json<BillingInfo>(
    await fetch("/api/billing/refresh", { method: "POST" }),
  );
}

export type DebugStoreInfo = {
  engine: string;
  kind: string;
  label: string;
  path?: string | null;
  table?: string;
  description?: string;
};

export type DebugDump = {
  ok: boolean;
  counts?: {
    tasks: number;
    memory: number;
    session_messages: number;
    nudges: number;
  };
  stores?: {
    sql_used?: boolean;
    note?: string;
    sections?: Record<string, DebugStoreInfo>;
  };
  meta?: Record<string, unknown>;
  config?: Record<string, unknown>;
  tasks?: unknown[];
  memory?: unknown[];
  session?: Record<string, unknown>;
  pending?: unknown;
  nudges?: unknown[];
  billing?: Record<string, unknown>;
  proactive?: Record<string, unknown>;
  files?: Record<string, unknown>;
  [key: string]: unknown;
};

export async function fetchDebugDump(section?: string) {
  const qs = section ? `?section=${encodeURIComponent(section)}` : "";
  return json<DebugDump>(await fetch(`/api/debug${qs}`));
}

export type StreamEvent =
  | { type: "token"; text: string }
  | { type: "tool"; name: string; args?: Record<string, unknown>; result?: string }
  | { type: "done"; content: string; tool_events?: ToolEvent[] }
  | { type: "error"; message: string };

export async function streamChat(
  message: string,
  onEvent: (ev: StreamEvent) => void,
): Promise<void> {
  const res = await fetch("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message }),
  });
  if (!res.ok || !res.body) {
    throw new Error(`Chat failed: ${res.status}`);
  }

  const reader = res.body.getReader();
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
        onEvent(JSON.parse(raw) as StreamEvent);
      } catch {
        /* ignore partial */
      }
    }
  }
}
