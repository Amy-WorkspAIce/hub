import { useCallback, useEffect, useState } from "react";
import type { Api, BackupSet, BackupStatus } from "../api";
import { GitHubCopy } from "./GitHubCopy";
import { confirmDialog } from "@amy-workspaice/suite/dialog";

function size(bytes: number | null | undefined): string {
  if (bytes == null) return "";
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let n = bytes / 1024;
  let i = 0;
  while (n >= 1024 && i < units.length - 1) {
    n /= 1024;
    i++;
  }
  return `${n.toFixed(n < 10 ? 1 : 0)} ${units[i]}`;
}

const when = (t: number) => new Date(t * 1000).toLocaleString();
const name = (id: string) => (id === "hub" ? "Admin Dashboard" : id.replace(/(^|-)([a-z])/g, (_, d, c) => (d ? " " : "") + c.toUpperCase()));

/** Settings > Backups: daily backups of every app and the hub, restore, and export (AMY-63). */
export function BackupSettings({ api, onError }: { api: Api; onError: (e: unknown) => void }) {
  const [status, setStatus] = useState<BackupStatus | null>(null);
  const [enabled, setEnabled] = useState(false);
  const [hour, setHour] = useState(3);
  const [keep, setKeep] = useState(7);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [open, setOpen] = useState<string | null>(null);

  const load = useCallback(
    () =>
      api
        .backups()
        .then((s) => {
          setStatus(s);
          return s;
        })
        .catch(onError),
    [api, onError],
  );

  useEffect(() => {
    void load().then((s) => {
      if (!s) return;
      setEnabled(s.enabled);
      setHour(s.hour);
      setKeep(s.keep);
    });
  }, [load]);

  useEffect(() => {
    if (!status?.running) return;
    const t = window.setTimeout(() => void load(), 1500);
    return () => window.clearTimeout(t);
  }, [status, load]);

  async function act(fn: () => Promise<unknown>, done?: string) {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await fn();
      if (done) setMessage(done);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function restore(set: BackupSet, app: string) {
    const what = app === "hub" ? "the Admin Dashboard's settings, installed apps and accounts" : `${name(app)}'s data`;
    if (!(await confirmDialog({ title: `Put back ${what} as it was on ${when(set.at)}?`, text: "Changes since then are set aside (kept in its data folder as .restore-previous), not deleted.", ok: "Restore" }))) return;
    await act(async () => {
      const r = await api.restoreBackup(set.id, app);
      if (r.restart_hub) setMessage("The hub's data is ready: restart the hub's container (Unraid → Docker → hub → Restart) to finish.");
    }, app === "hub" ? undefined : `${name(app)} was restored and restarted.`);
  }

  if (!status) return null;
  const running = status.running;
  return (
    <section className="card setting">
      <div className="setting-head">
        <h2>Backups</h2>
        {status.enabled && <span className="tag ok">Daily at {String(status.hour).padStart(2, "0")}:00</span>}
      </div>
      <p className="muted small">
        A backup holds everything needed to put an app back: its data, files and keys, plus the Admin Dashboard's own settings and accounts. AI
        models aren't included; they download again. Backups are kept in <code>{status.folder}</code>
        {status.free_bytes != null && <> ({size(status.free_bytes)} free)</>}.
      </p>
      {status.in_data_volume && (
        <p className="notice small">
          Backups are on the same disk as the hub's data, so they don't protect against losing that disk. To keep them elsewhere, map
          another folder (for example an Unraid share on a different disk) into the hub's container and set <code>AMY_BACKUP_DIR</code> to
          it. Download a backup now and then too.
        </p>
      )}
      <form
        className="stack-form"
        onSubmit={(e) => {
          e.preventDefault();
          void act(() => api.saveBackups({ enabled, hour, keep }), "Saved.");
        }}
      >
        <label className="check">
          <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} /> Back up every day
        </label>
        <label>
          At
          <select value={hour} onChange={(e) => setHour(Number(e.target.value))} disabled={!enabled}>
            {Array.from({ length: 24 }, (_, h) => (
              <option key={h} value={h}>
                {String(h).padStart(2, "0")}:00
              </option>
            ))}
          </select>
        </label>
        <label>
          Keep the newest
          <input type="number" min={1} max={365} value={keep} onChange={(e) => setKeep(Number(e.target.value))} />
        </label>
        <div className="row">
          <button type="submit" disabled={busy}>
            Save
          </button>
          <button type="button" className="secondary" disabled={busy || !!running} onClick={() => void act(() => api.backUpNow())}>
            {running ? `Backing up ${name(running.current)} (${running.done + 1} of ${running.total})…` : "Back up now"}
          </button>
          <a className="button secondary" href="/api/backups/export" download>
            Export everything
          </a>
        </div>
        <p className="muted small">
          <strong>Export everything</strong> downloads every app's content in open formats (Markdown, CSV, Word, Excel, PowerPoint, JSON),
          a folder per app, without keys or passwords: for reading, keeping, or moving to other tools.
        </p>
        {message && <p className="notice small">{message}</p>}
        {error && <p className="error small">{error}</p>}
      </form>

      <GitHubCopy api={api} status={status} onChange={() => void load()} />

      {status.backups.length > 0 && (
        <ul className="backup-list">
          {status.backups.map((b) => (
            <li key={b.id}>
              <button type="button" className="link" onClick={() => setOpen(open === b.id ? null : b.id)} aria-expanded={open === b.id}>
                {when(b.at)}
              </button>{" "}
              <span className="muted small">{size(b.size)}</span>{" "}
              {b.unfinished ? (
                <span className="tag">unfinished</span>
              ) : b.ok ? (
                <span className="tag ok">complete</span>
              ) : (
                <span className="tag warn">some apps missing</span>
              )}
              {open === b.id && (
                <table className="backup-apps">
                  <tbody>
                    {Object.entries(b.apps).map(([app, r]) => (
                      <tr key={app}>
                        <td>{name(app)}</td>
                        <td className="muted small">{r.ok ? size(r.size) : r.error}</td>
                        <td>
                          {r.ok && b.files[`${app}.tar.gz`] != null && (
                            <>
                              <a href={`/api/backups/${b.id}/${app}.tar.gz`} download>
                                Download
                              </a>{" "}
                              <button type="button" className="link" disabled={busy} onClick={() => void restore(b, app)}>
                                Restore
                              </button>
                            </>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
              {open === b.id && (
                <button
                  type="button"
                  className="link danger small"
                  disabled={busy}
                  onClick={async () => {
                    if (await confirmDialog({ title: `Delete the backup from ${when(b.at)}?`, text: "This can't be undone.", ok: "Delete", danger: true })) void act(() => api.deleteBackup(b.id));
                  }}
                >
                  Delete this backup
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
