import { useCallback, useEffect, useState } from "react";
import type { Api, AppEvent, AppsResponse, CatalogApp, CatalogResponse, Customization, InstalledApp, Job } from "../api";
import { Icon } from "@amy-workspaice/suite/icons";
import { alertDialog, confirmDialog, promptDialog } from "@amy-workspaice/suite/dialog";

type Props = {
  api: Api;
  admin: boolean;
  onError: (e: unknown) => void;
  onOpenSettings: () => void;
  onUpdates?: (count: number) => void;
};

const SERVICE_NAMES: Record<string, string> = { ai: "an AI Platform" };

/** Installed apps (open, start/stop, update, logs, uninstall) and the catalog to install from. */
export function AppsView({ api, admin, onError, onOpenSettings, onUpdates }: Props) {
  const [checking, setChecking] = useState(false);
  const [apps, setApps] = useState<AppsResponse | null>(null);
  const [catalog, setCatalog] = useState<CatalogResponse | null>(null);
  const [installing, setInstalling] = useState<CatalogApp | null>(null);
  const [logsFor, setLogsFor] = useState<InstalledApp | null>(null);
  const [customizing, setCustomizing] = useState<InstalledApp | null>(null);
  const [refreshing, setRefreshing] = useState(false);

  const loadApps = useCallback(async () => {
    try {
      const next = await api.apps();
      setApps(next);
      onUpdates?.(next.apps.filter((a) => a.update_available).length);
    } catch (e) {
      onError(e);
    }
  }, [api, onError, onUpdates]);

  async function updateAll() {
    try {
      await api.updateAll();
      await loadApps();
    } catch (e) {
      onError(e);
    }
  }

  async function checkUpdates() {
    setChecking(true);
    try {
      await api.checkUpdates();
      await loadApps();
    } catch (e) {
      onError(e);
    } finally {
      setChecking(false);
    }
  }

  useEffect(() => {
    const wanted = new URLSearchParams(window.location.search).get("install");
    if (!wanted || !catalog) return;
    const entry = catalog.apps.find((a) => a.manifest.id === wanted && !a.installed);
    if (entry && entry.manifest.available && entry.missing_services.length === 0) setInstalling(entry);
    else document.getElementById(`catalog-${wanted}`)?.scrollIntoView({ block: "center" });
    history.replaceState(null, "", window.location.pathname);
  }, [catalog]);

  const loadCatalog = useCallback(
    async (refresh = false) => {
      setRefreshing(refresh);
      try {
        setCatalog(await api.catalog(refresh));
      } catch (e) {
        onError(e);
      } finally {
        setRefreshing(false);
      }
    },
    [api, onError],
  );

  useEffect(() => {
    void loadApps();
    if (admin) void loadCatalog();
  }, [loadApps, loadCatalog, admin]);

  const busy = !!apps && [...apps.apps.map((a) => a.job), ...apps.pending.map((p) => p.job)].some((j) => j && !j.done);
  useEffect(() => {
    const t = setInterval(() => void loadApps(), busy ? 1000 : 10000);
    return () => clearInterval(t);
  }, [busy, loadApps]);
  const [wasBusy, setWasBusy] = useState(false);
  useEffect(() => {
    if (wasBusy && !busy && admin) void loadCatalog();
    setWasBusy(busy);
  }, [busy, wasBusy, loadCatalog]);

  async function act(app: InstalledApp, action: "start" | "stop" | "restart" | "update") {
    try {
      await api.action(app.id, action);
      await loadApps();
    } catch (e) {
      onError(e);
    }
  }

  async function uninstall(app: InstalledApp) {
    if (!(await confirmDialog({ title: `Uninstall ${app.name}?`, text: "Its container is removed; its data is kept unless you choose to delete it next.", ok: "Uninstall", danger: true }))) return;
    const deleteData = await confirmDialog({
      title: `Also delete ${app.name}'s data?`,
      text: "Models, chats, settings and everything else it stored. This can't be undone. Cancel keeps the data.",
      ok: "Delete its data",
      danger: true,
    });
    try {
      const { notes } = await api.uninstall(app.id, deleteData);
      if (notes.length) await alertDialog({ title: `${app.name} was uninstalled`, text: notes.join("\n\n") });
      await Promise.all([loadApps(), loadCatalog()]);
    } catch (e) {
      onError(e);
    }
  }

  if (!apps || (admin && !catalog)) return <div className="page"><p className="muted">Loading…</p></div>;

  const pending = apps.pending.filter((p) => !p.job.done || p.job.error);
  const available = catalog ? catalog.apps.filter((a) => !a.installed) : [];
  const names = Object.fromEntries([
    ...apps.apps.map((a) => [a.id, a.name]),
    ...(catalog?.apps ?? []).map((a) => [a.manifest.id, a.manifest.name]),
  ]);

  const updatable = apps.apps.filter((a) => a.update_available && !(a.job && !a.job.done)).length;
  return (
    <div className="page">
      <h1>Apps</h1>
      {apps.gateway && window.location.protocol === "http:" && apps.gateway.names.includes(window.location.hostname.toLowerCase()) && (
        <p className="muted small">
          HTTPS is on:{" "}
          <a href={`https://${window.location.hostname}:${apps.gateway.hub_port}${window.location.pathname}`}>open the hub over HTTPS</a>{" "}
          (apps open over HTTPS either way).
        </p>
      )}
      {apps.docker_error && (
        <div className="card notice-card">
          <strong className="warn">Can't reach Docker.</strong>
          <p className="muted small">
            The hub manages apps through Docker. Run it with the Docker socket mounted:{" "}
            <code>-v /var/run/docker.sock:/var/run/docker.sock</code>. ({apps.docker_error})
          </p>
        </div>
      )}

      <section>
        <div className="section-head">
          <h2 className="label">Installed</h2>
          {admin && apps.apps.length > 0 && (
            <span className="head-actions">
              {updatable > 0 && (
                <button className="secondary update-ready small" onClick={() => void updateAll()}>
                  <Icon name="download" size={14} /> Update all ({updatable})
                </button>
              )}
              <button className="link small" disabled={checking} onClick={() => void checkUpdates()}>
                <Icon name="download" size={14} /> {checking ? "Checking…" : "Check for updates"}
                {apps.updates_checked_at && !checking && <span className="muted"> · last checked {ago(apps.updates_checked_at)}</span>}
              </button>
            </span>
          )}
        </div>
        {apps.apps.length === 0 && pending.length === 0 ? (
          <p className="muted">
            {admin ? "Nothing installed yet. Pick an app below; start with the AI Platform." : "No apps are installed yet. Ask an admin."}
          </p>
        ) : (
          <div className="app-list">
            {apps.apps.map((a) => (
              <InstalledCard
                key={a.id}
                api={api}
                app={a}
                admin={admin}
                onAction={act}
                onLogs={() => setLogsFor(a)}
                onCustomize={() => setCustomizing(a)}
                onUninstall={() => void uninstall(a)}
                onError={onError}
                gateway={apps.gateway ?? null}
              />
            ))}
            {pending.map((p) => (
              <div key={p.id} className="card app-card">
                <div className="app-head">
                  <strong>{names[p.id] ?? p.id}</strong>
                  <span className="chip-status">{p.job.error ? "Failed" : "Installing"}</span>
                </div>
                <JobProgress job={p.job} />
              </div>
            ))}
          </div>
        )}
        {admin && apps.services.ai && (
          <p className="muted small">
            Apps that need AI use {apps.services.ai.source === "external" ? "the AI Platform connected in Settings" : names[apps.services.ai.source] ?? apps.services.ai.source}{" "}
            (<code>{apps.services.ai.url}</code>).
          </p>
        )}
      </section>

      {admin && catalog && (
      <section>
        <div className="section-head">
          <h2 className="label">Available</h2>
          <button className="link small" disabled={refreshing} onClick={() => void loadCatalog(true)}>
            <Icon name="restart" size={14} /> {refreshing ? "Checking…" : "Check for apps"}
          </button>
        </div>
        {available.length === 0 ? (
          <p className="muted">Everything available is installed.</p>
        ) : (
          <div className="app-list">
            {available.map((a) => (
              <div key={a.manifest.id} id={`catalog-${a.manifest.id}`} className="card app-card">
                <div className="app-head">
                  <strong>{a.manifest.name}</strong>
                  {a.source.private && (
                    <span className="tag" title="Private app: visible because your GitHub token has access">
                      <Icon name="lock" size={12} /> Private
                    </span>
                  )}
                  {a.source.kind === "local" && <span className="tag">Local</span>}
                  {a.source.url && (
                    <a className="small" href={a.source.url} target="_blank" rel="noreferrer" title="Source code">
                      <Icon name="external" size={14} label="Source code" />
                    </a>
                  )}
                </div>
                <p className="muted small">{a.manifest.description}</p>
                {a.missing_services.length > 0 && (
                  <p className="small warn">
                    Needs {a.missing_services.map((s) => SERVICE_NAMES[s] ?? s).join(", ")}: install it first, or{" "}
                    <button className="link small" onClick={onOpenSettings}>
                      connect an existing one
                    </button>
                    .
                  </p>
                )}
                <div className="app-actions">
                  {a.manifest.available ? (
                    <button className="secondary" disabled={a.missing_services.length > 0} onClick={() => setInstalling(a)}>
                      <Icon name="download" size={14} /> Install
                    </button>
                  ) : (
                    <span className="muted small">Coming soon</span>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
        {!catalog.token_set && (
          <p className="muted small">
            Have access to private apps?{" "}
            <button className="link small" onClick={onOpenSettings}>
              Add a GitHub token
            </button>{" "}
            and they'll show up here.
          </p>
        )}
        {catalog.problems.length > 0 && (
          <details className="problems">
            <summary className="muted small">{catalog.problems.length} problem(s) while checking for apps</summary>
            <ul className="small muted">
              {catalog.problems.map((p) => (
                <li key={p}>{p}</li>
              ))}
            </ul>
          </details>
        )}
      </section>
      )}

      {installing && (
        <InstallDialog
          app={installing}
          onCancel={() => setInstalling(null)}
          onInstall={async (body) => {
            try {
              await api.install(body);
              setInstalling(null);
              await Promise.all([loadApps(), loadCatalog()]);
            } catch (e) {
              onError(e);
            }
          }}
        />
      )}
      {logsFor && <LogsDialog api={api} app={logsFor} onClose={() => setLogsFor(null)} />}
      {customizing && <CustomizeDialog api={api} app={customizing} onClose={() => setCustomizing(null)} onError={onError} />}
    </div>
  );
}

function InstalledCard({
  api,
  app,
  admin,
  onAction,
  onLogs,
  onCustomize,
  onUninstall,
  onError,
  gateway,
}: {
  gateway: { hub_port: number; names: string[] } | null;
  api: Api;
  app: InstalledApp;
  admin: boolean;
  onAction: (a: InstalledApp, action: "start" | "stop" | "restart" | "update") => void;
  onLogs: () => void;
  onCustomize: () => void;
  onUninstall: () => void;
  onError: (e: unknown) => void;
}) {
  const [copied, setCopied] = useState(false);
  const running = app.state === "running";
  const busy = !!app.job && !app.job.done;
  const variant = app.variants.find((v) => v.id === app.variant);
  const host = window.location.hostname;
  const gatewayUrl =
    gateway && app.gateway_port && gateway.names.includes(host.toLowerCase()) ? `https://${host}:${app.gateway_port}` : null;
  const secure = window.location.protocol === "https:" && app.https_host_port;
  const url = gatewayUrl ?? (secure ? `https://${host}:${app.https_host_port}` : `http://${host}:${app.host_port}`);
  const httpsUrl = !gatewayUrl && app.https_host_port ? `https://${host}:${app.https_host_port}` : null;

  async function openSignedIn(base: string) {
    const tab = window.open("about:blank", "_blank");
    try {
      const { identity, key } = await api.signIn(app.id);
      const signIn = identity ? `amy-id=${encodeURIComponent(identity)}` : key ? `amy-key=${encodeURIComponent(key)}` : "";
      const hub = base.startsWith("https:") && gateway?.hub_port ? `https://${host}:${gateway.hub_port}` : window.location.origin;
      const target = signIn ? `${base}/#${signIn}&amy-hub=${encodeURIComponent(hub)}` : `${base}/`;
      if (tab) tab.location.href = target;
      else window.location.href = target;
    } catch (e) {
      tab?.close();
      onError(e);
    }
  }
  return (
    <div className="card app-card">
      <div className="app-head">
        <strong>{app.name}</strong>
        {app.version && <span className="muted small">v{app.version}</span>}
        <span className={`chip-status ${running ? "ok" : "off"}`}>{running ? "Running" : app.state === "missing" ? "Missing" : "Stopped"}</span>
        {variant && app.variants.length > 1 && <span className="tag">{variant.name}</span>}
        {admin && app.update_available && (
          <span className="update-badge" title="A newer version is published. Update keeps your data and settings.">
            <Icon name="download" size={12} /> Update available
          </span>
        )}
      </div>
      <p className="muted small">
        Port {app.host_port}
        {app.https_host_port ? ` (HTTPS ${app.https_host_port})` : ""} · {app.status}
        {app.provides.includes("ai") ? " · provides AI to other apps" : ""}
      </p>
      {!running && app.stop_reason && (
        <p className={`small stop-reason ${app.stop_reason === "Stopped" ? "muted" : "error"}`}>
          {app.stop_reason}
          {app.stopped_at ? ` · ${new Date(app.stopped_at).toLocaleString()}` : ""}
        </p>
      )}
      {app.job && (!app.job.done || app.job.error || app.job.warning) && <JobProgress job={app.job} />}
      <div className="app-actions">
        {app.has_key ? (
          <button
            className="secondary"
            disabled={!running}
            title="Opens the app and signs you in with the key the Admin Dashboard generated"
            onClick={() => void openSignedIn(url)}
          >
            <Icon name="external" size={14} /> Open
          </button>
        ) : (
          <a className={`button secondary ${running ? "" : "disabled"}`} href={url} target="_blank" rel="noreferrer">
            <Icon name="external" size={14} /> Open
          </a>
        )}
        {httpsUrl && !secure && (
          <button
            className="link"
            disabled={!running}
            title="The same app over HTTPS, so the browser allows the microphone. It uses a self-signed certificate: your browser warns once."
            onClick={() => (app.has_key ? void openSignedIn(httpsUrl) : window.open(httpsUrl, "_blank", "noreferrer"))}
          >
            Open with HTTPS
          </button>
        )}
        {admin && (
        <>
        {running ? (
          <button className="link" disabled={busy} onClick={() => onAction(app, "stop")}>
            <Icon name="stop" size={14} /> Stop
          </button>
        ) : (
          <button className="link" disabled={busy} onClick={() => onAction(app, "start")}>
            <Icon name="play" size={14} /> Start
          </button>
        )}
        <button className="link" disabled={busy || !running} onClick={() => onAction(app, "restart")}>
          <Icon name="restart" size={14} /> Restart
        </button>
        <button
          className={app.update_available ? "secondary update-ready" : "link"}
          disabled={busy}
          onClick={() => onAction(app, "update")}
          title="Download the latest version and recreate the container (data and settings are kept)"
        >
          <Icon name="download" size={14} /> Update
        </button>
        <button className="link" onClick={onLogs}>
          <Icon name="logs" size={14} /> Logs &amp; history
        </button>
        {admin && (
          <button className="link" onClick={onCustomize} title="Turn parts of this app off, or give it your own frontend">
            <Icon name="settings" size={14} /> Customize
          </button>
        )}
        {app.has_key && (admin || !app.accounts) && (
          <button
            className="link"
            title="Copy this app's API key (for other tools and scripts)"
            onClick={async () => {
              try {
                const { key } = await api.credentials(app.id);
                if (navigator.clipboard && window.isSecureContext) {
                  await navigator.clipboard.writeText(key);
                  setCopied(true);
                  setTimeout(() => setCopied(false), 2000);
                } else {
                  await promptDialog({ title: `${app.name} API key`, label: "Select and copy it", value: key, ok: "Done" });
                }
              } catch (e) {
                onError(e);
              }
            }}
          >
            <Icon name="lock" size={14} /> {copied ? "Copied" : "Copy API key"}
          </button>
        )}
        <button className="link danger" disabled={busy} onClick={onUninstall}>
          <Icon name="trash" size={14} /> Uninstall
        </button>
        </>
        )}
      </div>
    </div>
  );
}

function JobProgress({ job }: { job: Job }) {
  if (job.error) return <p className="error small">{job.error}</p>;
  if (job.done) return job.warning ? <p className="warn small">{job.warning}</p> : null;
  const pct = job.total ? Math.round((job.completed / job.total) * 100) : 0;
  return (
    <div className="job">
      <span className="muted small">
        {job.phase}
        {job.total ? ` · ${(job.completed / 1e9).toFixed(2)} / ${(job.total / 1e9).toFixed(2)} GB` : ""}
      </span>
      <div className="progress">
        <div style={{ width: `${job.total ? pct : 8}%` }} />
      </div>
    </div>
  );
}

function InstallDialog({
  app,
  onCancel,
  onInstall,
}: {
  app: CatalogApp;
  onCancel: () => void;
  onInstall: (body: { id: string; variant?: string; settings: Record<string, string>; host_port?: number }) => Promise<void>;
}) {
  const m = app.manifest;
  const [variant, setVariant] = useState(m.variants[0]?.id);
  const [values, setValues] = useState<Record<string, string>>(Object.fromEntries(m.settings.map((s) => [s.name, s.default])));
  const [port, setPort] = useState(String(app.suggested_port));
  const [busy, setBusy] = useState(false);
  const shown = m.settings.filter((s) => !s.variants.length || (variant && s.variants.includes(variant)));
  const missing = shown.some((s) => s.required && !values[s.name]?.trim());

  return (
    <div className="dialog-backdrop" onClick={onCancel}>
      <form
        className="dialog"
        onClick={(e) => e.stopPropagation()}
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          await onInstall({ id: m.id, variant, settings: values, host_port: Number(port) || undefined });
          setBusy(false);
        }}
      >
        <h2>Install {m.name}</h2>
        {m.variants.length > 1 && (
          <fieldset className="variants">
            <legend className="label">Version</legend>
            {m.variants.map((v) => (
              <label key={v.id} className="variant">
                <input type="radio" name="variant" checked={variant === v.id} onChange={() => setVariant(v.id)} />
                <span>
                  <strong>{v.name}</strong>
                  {v.description && <span className="muted small"> · {v.description}</span>}
                </span>
              </label>
            ))}
          </fieldset>
        )}
        {shown.map((s) => (
          <label key={s.name} className="field">
            <span>
              {s.label}
              {!s.required && <span className="muted small"> (optional)</span>}
            </span>
            <input
              type={s.secret ? "password" : "text"}
              autoComplete="off"
              value={values[s.name] ?? ""}
              onChange={(e) => setValues({ ...values, [s.name]: e.target.value })}
            />
            {s.description && <span className="muted small">{s.description}</span>}
          </label>
        ))}
        <label className="field">
          <span>Port</span>
          <input inputMode="numeric" value={port} onChange={(e) => setPort(e.target.value.replace(/\D/g, ""))} />
          <span className="muted small">Where you'll open {m.name} in the browser. Other apps reach it on the suite's private network.</span>
        </label>
        <div className="dialog-actions">
          <button type="button" className="link" onClick={onCancel}>
            Cancel
          </button>
          <button className="primary" disabled={busy || missing}>
            {busy ? "Starting…" : "Install"}
          </button>
        </div>
      </form>
    </div>
  );
}

/** Hoster customization (AMY-87): which parts of the app people see, and its own frontend. */
function CustomizeDialog({ api, app, onClose, onError }: { api: Api; app: InstalledApp; onClose: () => void; onError: (e: unknown) => void }) {
  const [c, setC] = useState<Customization | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    api.customization(app.id).then(setC, (e) => {
      onError(e);
      onClose();
    });
  }, [api, app.id, onError, onClose]);
  async function save(body: { features?: Record<string, boolean>; own_frontend?: boolean }) {
    setBusy(true);
    try {
      setC(await api.customize(app.id, body));
    } catch (e) {
      onError(e);
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="dialog-backdrop" onClick={onClose}>
      <div className="dialog" role="dialog" aria-label={`Customize ${app.name}`} onClick={(e) => e.stopPropagation()}>
        <div className="section-head">
          <h2>Customize {app.name}</h2>
          <button className="link" onClick={onClose}>
            <Icon name="close" size={14} /> Close
          </button>
        </div>
        {!c ? (
          <p className="muted">Loading…</p>
        ) : (
          <>
            <h3 className="label">Parts people see</h3>
            {c.features.length === 0 ? (
              <p className="muted small">{app.name} has nothing to turn off yet (or this version doesn't say). Updating it may add some.</p>
            ) : (
              <>
                <ul className="feature-list">
                  {c.features.map((f) => (
                    <li key={f.id}>
                      <label className="toggle">
                        <input type="checkbox" checked={f.on} disabled={busy} onChange={(e) => void save({ features: { [f.id]: e.target.checked } })} />
                        <span>
                          <strong>{f.label}</strong>
                          {f.description && <span className="muted small"> {f.description}</span>}
                        </span>
                      </label>
                    </li>
                  ))}
                </ul>
                <p className="muted small">
                  Applies to everyone, the next time they open or switch back to {app.name}; no restart. It only hides these parts: what people
                  already made stays, and Amy and scripts can still use them.
                </p>
              </>
            )}
            <h3 className="label">Your own frontend</h3>
            <label className="toggle">
              <input type="checkbox" checked={c.own_frontend} disabled={busy} onChange={(e) => void save({ own_frontend: e.target.checked })} />
              <span>Serve {app.name}'s pages from my own folder</span>
            </label>
            <p className="muted small">
              {c.frontend_kind === "folder" ? "Folder on the server: " : "Docker volume: "}
              <code>{c.frontend_location}</code>. Put a built frontend there (an <code>index.html</code>, usually with an <code>assets/</code>{" "}
              folder) and {app.name} serves it instead of its own; its API stays the same. Turning this on or off restarts {app.name}. Until the
              folder has an <code>index.html</code>, {app.name} shows no page, so turn it off again to go back.
            </p>
          </>
        )}
      </div>
    </div>
  );
}

function LogsDialog({ api, app, onClose }: { api: Api; app: InstalledApp; onClose: () => void }) {
  const [text, setText] = useState("Loading…");
  const [events, setEvents] = useState<AppEvent[] | null>(null);
  const load = useCallback(() => {
    api
      .logs(app.id)
      .then((r) => setText(r.logs || "(no output)"))
      .catch((e) => setText(e instanceof Error ? e.message : String(e)));
    api
      .history(app.id)
      .then((r) => setEvents(r.events))
      .catch(() => setEvents([]));
  }, [api, app.id]);
  useEffect(() => load(), [load]);
  return (
    <div className="dialog-backdrop" onClick={onClose}>
      <div className="dialog wide" onClick={(e) => e.stopPropagation()}>
        <div className="section-head">
          <h2>{app.name}</h2>
          <span>
            <button className="link" onClick={load}>
              <Icon name="restart" size={14} /> Refresh
            </button>
            <button className="link" onClick={onClose}>
              <Icon name="close" size={14} /> Close
            </button>
          </span>
        </div>
        <h3 className="label">History</h3>
        {events === null ? (
          <p className="muted small">Loading…</p>
        ) : events.length === 0 ? (
          <p className="muted small">Nothing has happened to it since the Admin Dashboard started keeping track (it stopping, going missing, being repaired).</p>
        ) : (
          <ul className="history">
            {events.map((e, i) => (
              <li key={i}>
                <span className="muted">{new Date(e.at * 1000).toLocaleString()}</span>
                <strong className={/fail|missing|stopped/.test(e.kind) ? "warn" : undefined}>{e.kind}</strong>
                <span>{e.detail}</span>
              </li>
            ))}
          </ul>
        )}
        <h3 className="label">Logs</h3>
        <pre className="logs">{text}</pre>
      </div>
    </div>
  );
}

function ago(epoch: number): string {
  const s = Date.now() / 1000 - epoch;
  if (s < 90) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}
