import { useEffect, useRef, useState } from "react";
import {
  dismissNudges,
  fetchBilling,
  fetchNudges,
  fetchSession,
  fetchTasks,
  patchTask,
  refreshBilling,
  resetChat,
  streamChat,
  type BillingInfo,
  type ChatMessage,
  type Nudge,
  type Task,
  type ToolEvent,
} from "./api";
type Filter = "open" | "done" | "all";

const welcome: ChatMessage = {
  role: "assistant",
  content:
    "I'm Butler. Tell me what to track, when to remind you, or ask what's on your list.",
};

function formatCredits(usd: number | null | undefined): string {
  if (usd == null || Number.isNaN(usd)) return "—";
  return `$${usd.toFixed(2)}`;
}

export default function App() {
  const [messages, setMessages] = useState<ChatMessage[]>([welcome]);
  const [prompt, setPrompt] = useState("");
  const [busy, setBusy] = useState(false);
  const [filter, setFilter] = useState<Filter>("open");
  const [tasks, setTasks] = useState<Task[]>([]);
  const [nudges, setNudges] = useState<Nudge[]>([]);
  const [billing, setBilling] = useState<BillingInfo | null>(null);
  const threadRef = useRef<HTMLDivElement>(null);
  const taRef = useRef<HTMLTextAreaElement>(null);

  const refreshTasks = async () => {
    try {
      const data = await fetchTasks(filter);
      setTasks(data.tasks || []);
    } catch {
      /* ignore while API cold */
    }
  };

  const refreshNudges = async () => {
    try {
      const data = await fetchNudges();
      setNudges(data.nudges || []);
    } catch {
      /* ignore */
    }
  };

  const refreshCredits = async (forceLive = false) => {
    try {
      const data =
        forceLive || billing?.live_configured
          ? await refreshBilling()
          : await fetchBilling();
      setBilling(data);
    } catch {
      try {
        const data = await fetchBilling();
        setBilling(data);
      } catch {
        /* ignore */
      }
    }
  };

  useEffect(() => {
    (async () => {
      try {
        const data = await fetchSession();
        if (data.messages?.length) setMessages(data.messages);
      } catch {
        /* keep welcome */
      }
      refreshTasks();
      refreshNudges();
      void refreshCredits(true);
    })();
    const t1 = setInterval(refreshNudges, 15000);
    const t2 = setInterval(refreshTasks, 20000);
    const t3 = setInterval(() => void refreshCredits(true), 5 * 60 * 1000);
    return () => {
      clearInterval(t1);
      clearInterval(t2);
      clearInterval(t3);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    refreshTasks();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filter]);

  useEffect(() => {
    if (threadRef.current) {
      threadRef.current.scrollTop = threadRef.current.scrollHeight;
    }
  }, [messages, busy]);

  const autosize = () => {
    const el = taRef.current;
    if (!el) return;
    const max = 160;
    el.classList.remove("is-scrollable");
    el.style.height = "auto";
    const next = Math.min(max, el.scrollHeight);
    el.style.height = `${next}px`;
    if (el.scrollHeight > max) {
      el.classList.add("is-scrollable");
    }
  };

  const onSend = async () => {
    const text = prompt.trim();
    if (!text || busy) return;
    setPrompt("");
    requestAnimationFrame(() => autosize());
    setBusy(true);
    setMessages((m) => [...m, { role: "user", content: text }]);

    let assistant = "";
    const tools: ToolEvent[] = [];
    setMessages((m) => [...m, { role: "assistant", content: "", tool_events: [] }]);

    try {
      await streamChat(text, (ev) => {
        if (ev.type === "token") {
          assistant += ev.text || "";
          setMessages((m) => {
            const next = [...m];
            const last = { ...next[next.length - 1], content: assistant, tool_events: [...tools] };
            next[next.length - 1] = last;
            return next;
          });
        } else if (ev.type === "tool") {
          tools.push({ name: ev.name, args: ev.args, result: ev.result });
          setMessages((m) => {
            const next = [...m];
            next[next.length - 1] = {
              ...next[next.length - 1],
              tool_events: [...tools],
            };
            return next;
          });
        } else if (ev.type === "done") {
          assistant = ev.content || assistant;
          const finalTools = ev.tool_events || tools;
          setMessages((m) => {
            const next = [...m];
            next[next.length - 1] = {
              role: "assistant",
              content: assistant,
              tool_events: finalTools,
            };
            return next;
          });
        } else if (ev.type === "error") {
          setMessages((m) => {
            const next = [...m];
            next[next.length - 1] = {
              role: "assistant",
              content: `Error: ${ev.message}`,
            };
            return next;
          });
        }
      });
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setMessages((m) => {
        const next = [...m];
        next[next.length - 1] = { role: "assistant", content: `Error: ${msg}` };
        return next;
      });
    } finally {
      setBusy(false);
      refreshTasks();
      refreshNudges();
      taRef.current?.focus();
    }
  };

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="brand-mark" aria-hidden />
          <h1>Butler</h1>
        </div>
        <div className="topbar-actions">
          {billing?.enabled && (
            <button
              type="button"
              className="credits"
              title={
                billing.live_configured
                  ? "xAI prepaid credits (click to refresh)"
                  : "Stored credit display — add XAI_MANAGEMENT_KEY + XAI_TEAM_ID for live balance"
              }
              onClick={() => void refreshCredits(true)}
            >
              Credits {formatCredits(billing.balance_usd)}
            </button>
          )}
          <a className="ghost link-btn" href="/debug">
            Debug
          </a>
          <button
            type="button"
            className="ghost"
            disabled={busy}
            onClick={async () => {
              await resetChat();
              setMessages([welcome]);
              setNudges([]);
              await refreshTasks();
            }}
          >
            Clear chat
          </button>
        </div>
      </header>

      {nudges.length > 0 && (
        <div className={`nudge-banner${nudges.some((n) => n.type === "brief") ? " brief" : ""}`} role="status">
          <div>
            {nudges.map((n) => {
              const prefix =
                n.type === "brief" ? "Brief: " : n.type === "overdue" ? "Follow-up: " : "";
              return `${prefix}${n.message}`;
            }).join(" · ")}
          </div>
          <button
            type="button"
            className="ghost"
            onClick={async () => {
              await dismissNudges();
              setNudges([]);
            }}
          >
            Dismiss
          </button>
        </div>
      )}

      <div className="workspace">
        <main className="chat-pane">
          <div className="thread" ref={threadRef}>
            {messages.map((m, i) => (
              <div key={i} className={`msg ${m.role}`}>
                <div className="meta">{m.role === "user" ? "You" : "Butler"}</div>
                <div className="body">{m.content}</div>
                {!!m.tool_events?.length && (
                  <div className="tool-lines">
                    {m.tool_events.map((t, j) => (
                      <div key={j}>
                        {t.name}({JSON.stringify(t.args || {})})
                      </div>
                    ))}
                  </div>
                )}
              </div>
            ))}
          </div>

          <form
            className="composer"
            onSubmit={(e) => {
              e.preventDefault();
              void onSend();
            }}
          >
            <textarea
              ref={taRef}
              rows={1}
              value={prompt}
              disabled={busy}
              placeholder="Write a prompt — add tasks, set reminders, ask what's due…"
              onChange={(e) => {
                setPrompt(e.target.value);
                autosize();
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  void onSend();
                }
              }}
            />
            <button type="submit" disabled={busy || !prompt.trim()}>
              {busy ? "…" : "Send"}
            </button>
          </form>
        </main>

        <aside className="task-pane" aria-label="Global tasks">
          <div className="task-pane-head">
            <h2>Tasks</h2>
            <div className="filters">
              {(["open", "done", "all"] as Filter[]).map((f) => (
                <button
                  key={f}
                  type="button"
                  className={`filter${filter === f ? " active" : ""}`}
                  onClick={() => setFilter(f)}
                >
                  {f[0].toUpperCase() + f.slice(1)}
                </button>
              ))}
            </div>
          </div>
          <ul className="task-list">
            {!tasks.length && <li className="empty">No tasks yet.</li>}
            {tasks.map((t) => (
              <li key={t.id} className={`task-item${t.status === "done" ? " done" : ""}${t.status === "snoozed" ? " snoozed" : ""}`}>
                <div className="title">{t.title}</div>
                {!!t.notes && <div className="notes">{t.notes}</div>}
                <div className="sub">
                  {[
                    `#${t.id.slice(0, 8)}`,
                    t.status,
                    t.due_at ? `due ${new Date(t.due_at).toLocaleString()}` : null,
                    t.remind_at
                      ? `remind ${new Date(t.remind_at).toLocaleString()}`
                      : null,
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </div>
                {t.status !== "done" && (
                  <div className="row">
                    <button
                      type="button"
                      onClick={async () => {
                        await patchTask(t.id, { status: "done" });
                        refreshTasks();
                      }}
                    >
                      Done
                    </button>
                  </div>
                )}
              </li>
            ))}
          </ul>
        </aside>
      </div>
    </div>
  );
}
