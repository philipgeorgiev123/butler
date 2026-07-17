import { useCallback, useEffect, useMemo, useState } from "react";
import { fetchDebugDump, type DebugDump, type DebugStoreInfo } from "./api";
import "./Debug.css";

const SECTIONS = [
  "stores",
  "meta",
  "counts",
  "config",
  "tasks",
  "memory",
  "session",
  "pending",
  "nudges",
  "billing",
  "proactive",
  "files",
] as const;

type Section = (typeof SECTIONS)[number];

const FALLBACK_STORE: Record<Section, DebugStoreInfo> = {
  stores: {
    engine: "catalog",
    kind: "meta",
    label: "Store map",
    description: "Which engine backs each section.",
  },
  meta: { engine: "runtime", kind: "process", label: "Runtime" },
  counts: { engine: "derived", kind: "summary", label: "Summary" },
  config: { engine: "toml", kind: "file", label: "TOML file" },
  tasks: {
    engine: "lancedb",
    kind: "vector_doc_table",
    label: "LanceDB (vector / doc table)",
    description: "Not SQL.",
  },
  memory: { engine: "markdown", kind: "file_vault", label: "Markdown vault" },
  session: { engine: "json", kind: "file", label: "JSON file" },
  pending: { engine: "memory", kind: "in_memory", label: "In-memory" },
  nudges: { engine: "memory", kind: "in_memory", label: "In-memory" },
  billing: { engine: "json", kind: "file", label: "JSON file" },
  proactive: { engine: "mixed", kind: "file+lancedb", label: "Text stamp + LanceDB" },
  files: { engine: "filesystem", kind: "raw_files", label: "Raw files" },
};

function pretty(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

function engineClass(engine: string | undefined): string {
  const e = (engine || "").toLowerCase();
  if (e.includes("lance")) return "eng-lance";
  if (e.includes("markdown")) return "eng-md";
  if (e === "json" || e === "toml" || e === "filesystem") return "eng-file";
  if (e === "memory") return "eng-ram";
  if (e === "mixed") return "eng-mixed";
  return "eng-other";
}

export default function Debug() {
  const [dump, setDump] = useState<DebugDump | null>(null);
  const [section, setSection] = useState<Section>("tasks");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    setBusy(true);
    setError(null);
    try {
      setDump(await fetchDebugDump());
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const storeInfo = useMemo((): DebugStoreInfo => {
    const fromApi = dump?.stores?.sections?.[section];
    return fromApi || FALLBACK_STORE[section];
  }, [dump, section]);

  const payload = useMemo(() => {
    if (!dump) return null;
    if (section === "counts") return dump.counts ?? null;
    return dump[section] ?? null;
  }, [dump, section]);

  const copy = async () => {
    if (payload == null) return;
    await navigator.clipboard.writeText(pretty(payload));
  };

  return (
    <div className="debug">
      <header className="debug-top">
        <div>
          <h1>Butler Debug</h1>
          <p className="debug-sub">
            Read-only store inspector · no SQL · secrets masked ·{" "}
            <a href="/">back to chat</a>
          </p>
        </div>
        <div className="debug-actions">
          {dump?.counts && (
            <span className="debug-chips">
              {dump.counts.tasks} tasks · {dump.counts.memory} memory ·{" "}
              {dump.counts.session_messages} session msgs
            </span>
          )}
          <button type="button" className="ghost" disabled={busy} onClick={() => void load()}>
            {busy ? "Loading…" : "Refresh"}
          </button>
          <button type="button" className="ghost" disabled={payload == null} onClick={() => void copy()}>
            Copy JSON
          </button>
        </div>
      </header>

      {error && <div className="debug-error">{error}</div>}

      <div className="debug-body">
        <nav className="debug-nav" aria-label="Debug sections">
          {SECTIONS.map((s) => {
            const info = dump?.stores?.sections?.[s] || FALLBACK_STORE[s];
            return (
              <button
                key={s}
                type="button"
                className={`debug-tab${section === s ? " active" : ""}`}
                onClick={() => setSection(s)}
                title={info.description || info.label}
              >
                <span className="debug-tab-name">{s}</span>
                <span className={`debug-eng ${engineClass(info.engine)}`}>
                  {info.engine}
                </span>
              </button>
            );
          })}
        </nav>
        <div className="debug-main">
          <div className="debug-storebar">
            <span className={`debug-eng ${engineClass(storeInfo.engine)}`}>
              {storeInfo.engine}
            </span>
            <div>
              <div className="debug-store-label">{storeInfo.label}</div>
              {storeInfo.description && (
                <div className="debug-store-desc">{storeInfo.description}</div>
              )}
              {storeInfo.path && (
                <div className="debug-store-path">{storeInfo.path}</div>
              )}
            </div>
          </div>
          <pre className="debug-panel">{payload == null ? "—" : pretty(payload)}</pre>
        </div>
      </div>
    </div>
  );
}
