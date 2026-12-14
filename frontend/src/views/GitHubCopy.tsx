import { useEffect, useState } from "react";
import type { Api, BackupStatus } from "../api";

const LABEL: Record<string, string> = { tasks: "Tasks", docs: "Docs", sheets: "Sheets", slides: "Slides", tavern: "Tavern", "ai-platform": "AI Platform chats" };

/** Settings > Backups > Copy to GitHub: a readable copy in a private repo (AMY-64). */
export function GitHubCopy({ api, status, onChange }: { api: Api; status: BackupStatus; onChange: () => void }) {
  const gh = status.github;
  const [enabled, setEnabled] = useState(gh.enabled);
  const [repo, setRepo] = useState(gh.repo);
  const [apps, setApps] = useState<string[]>(gh.apps);
  const [token, setToken] = useState("");
  const [installed, setInstalled] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    api
      .apps()
      .then((r) => setInstalled(r.apps.map((a) => a.id)))
      .catch(() => setInstalled([]));
  }, [api]);

  async function act(fn: () => Promise<unknown>) {
    setBusy(true);
    setError("");
    try {
      await fn();
      setToken("");
      onChange();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  const last = gh.last;
  return (
    <details className="github-copy" open={gh.enabled}>
      <summary>
        <strong>Copy to GitHub</strong> {gh.enabled && <span className="tag ok">on</span>}
      </summary>
      <p className="muted small">
        After each backup, commits the chosen apps' exports (Markdown, CSV, Office files; no keys or passwords) to a <strong>private</strong>{" "}
        GitHub repo, so you have an off-site, readable copy with history. It's not something you can restore from; backups are.
      </p>
      <ol className="muted small">
        <li>On GitHub, create an empty private repo (for example <code>amy-copy</code>).</li>
        <li>
          Make a token: GitHub → Settings → Developer settings → Fine-grained tokens → Generate. Repository access: only that repo.
          Permissions: <strong>Contents: Read and write</strong>. Nothing else.
        </li>
        <li>Fill in below and save. The token is kept by the hub and never shown again.</li>
      </ol>
      <form
        className="stack-form"
        onSubmit={(e) => {
          e.preventDefault();
          void act(() => api.saveGitHubCopy({ enabled, repo, apps, ...(token ? { token } : {}) }));
        }}
      >
        <label className="check">
          <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} /> Copy to GitHub after each backup
        </label>
        <label>
          Repo
          <input value={repo} onChange={(e) => setRepo(e.target.value)} placeholder="you/amy-copy" />
        </label>
        <label>
          Token
          <input type="password" autoComplete="off" value={token} onChange={(e) => setToken(e.target.value)} placeholder={gh.token_set ? "saved (leave empty to keep)" : "github_pat_…"} />
        </label>
        <fieldset className="app-picks">
          <legend className="small">Apps to copy</legend>
          {installed.length === 0 && <span className="muted small">No apps installed yet.</span>}
          {installed.map((id) => (
            <label key={id} className="check">
              <input
                type="checkbox"
                checked={apps.includes(id)}
                onChange={(e) => setApps(e.target.checked ? [...apps, id] : apps.filter((a) => a !== id))}
              />{" "}
              {LABEL[id] ?? id}
            </label>
          ))}
        </fieldset>
        <div className="row">
          <button type="submit" disabled={busy}>
            Save
          </button>
          <button type="button" className="secondary" disabled={busy || !gh.enabled || !!status.running} onClick={() => void act(() => api.copyToGitHub())}>
            {status.running?.current === "github" ? "Copying…" : "Copy now"}
          </button>
        </div>
        {last && (
          <p className={`small ${last.ok ? "muted" : "error"}`}>
            Last copy {new Date(last.at * 1000).toLocaleString()}:{" "}
            {last.ok ? (last.changed ? `${last.files} files, committed` : "nothing had changed") : last.error}
          </p>
        )}
        {error && <p className="error small">{error}</p>}
      </form>
    </details>
  );
}
