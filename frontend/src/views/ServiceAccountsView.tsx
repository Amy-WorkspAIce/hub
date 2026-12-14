import { useCallback, useEffect, useState } from "react";
import type { Api, Grants, ServiceAccount, ServiceAccountsResponse, ServiceApp } from "../api";
import { Icon } from "../icons";

type Props = { api: Api; onError: (e: unknown) => void };

/** Service accounts: named accounts for bots, agents and scripts, with one key for every app they may use. */
export function ServiceAccountsView({ api, onError }: Props) {
  const [data, setData] = useState<ServiceAccountsResponse | null>(null);
  const [editing, setEditing] = useState<ServiceAccount | "new" | null>(null);
  const [shown, setShown] = useState<{ name: string; key: string } | null>(null);

  const load = useCallback(() => {
    api.serviceAccounts().then(setData).catch(onError);
  }, [api, onError]);
  useEffect(() => load(), [load]);

  async function act(fn: () => Promise<unknown>) {
    try {
      await fn();
      load();
    } catch (e) {
      onError(e);
    }
  }

  if (!data) return <div className="page"><p className="muted">Loading…</p></div>;
  const pending = data.requests.filter((r) => r.status === "pending");
  const decided = data.requests.filter((r) => r.status !== "pending");

  return (
    <div className="page service-accounts">
      <h1>Service accounts</h1>
      <p className="muted small">
        Accounts for bots, AI agents and scripts. Each has a name, one key, and the apps it may use. The hub sends each app the
        account's name and a hash of its key (never the key), so what it does there is credited to it. What it can touch inside an
        app (which projects, say) is set per app.
      </p>

      {shown && (
        <div className="card key-shown">
          <strong>Key for {shown.name}</strong>
          <p className="muted small">Copy it now: it isn't stored and can't be shown again.</p>
          <code className="secret">{shown.key}</code>
          <div className="row-actions">
            <button className="secondary" onClick={() => void copy(shown.key)}>
              Copy
            </button>
            <button className="link small" onClick={() => setShown(null)}>
              Done
            </button>
          </div>
        </div>
      )}

      {pending.length > 0 && (
        <>
          <h2>Requests waiting for you</h2>
          <section className="card sa-list">
            {pending.map((r) => (
              <div key={r.id} className="sa-row">
                <div className="sa-main">
                  <strong>{r.name}</strong>
                  {r.description && <span className="muted small">{r.description}</span>}
                  <div className="muted small">
                    Wants {appsLine(r.apps)} · from {r.client} · {new Date(r.created_at * 1000).toLocaleString()}
                  </div>
                </div>
                <span className="row-actions">
                  <button className="secondary" onClick={() => void act(() => api.approveRequest(r.id))}>
                    Approve
                  </button>
                  <button className="link small danger" onClick={() => void act(() => api.denyRequest(r.id))}>
                    Deny
                  </button>
                </span>
              </div>
            ))}
          </section>
        </>
      )}

      <div className="section-head">
        <h2>Accounts</h2>
        <button className="secondary" onClick={() => setEditing("new")} disabled={!data.apps.length}>
          New service account
        </button>
      </div>
      {!data.apps.length && <p className="muted small">None of the installed apps take service accounts yet (Tasks does from v0.7).</p>}
      {editing && (
        <AccountForm
          apps={data.apps}
          account={editing === "new" ? null : editing}
          onCancel={() => setEditing(null)}
          onSave={async (name, description, apps) => {
            if (editing === "new") {
              const made = await api.createServiceAccount({ name, description, apps });
              setShown({ name: made.account.name, key: made.key });
            } else {
              await api.updateServiceAccount(editing.id, { description, apps });
            }
            setEditing(null);
            load();
          }}
        />
      )}
      <section className="card sa-list">
        {data.accounts.length === 0 && <p className="muted small">No service accounts yet.</p>}
        {data.accounts.map((a) => (
          <div key={a.id} className="sa-row">
            <div className="sa-main">
              <strong>{a.name}</strong>
              {a.description && <span className="muted small">{a.description}</span>}
              <div className="sa-apps">
                {a.apps.length === 0 && <span className="muted small">No apps</span>}
                {a.apps.map((app) => (
                  <span key={app.id} className={`tag ${app.sync?.ok ? "ok" : app.sync ? "warn" : ""}`} title={syncTitle(app)}>
                    {app.name}
                    {grantsLine(app.grants) && ` · ${grantsLine(app.grants)}`}
                    {app.sync && !app.sync.ok && " · not synced"}
                  </span>
                ))}
              </div>
              <div className="muted small">
                {a.source === "request" ? "Requested, approved" : "Made"} by {a.created_by} · {new Date(a.created_at * 1000).toLocaleDateString()}
              </div>
            </div>
            <span className="row-actions">
              <button className="link small" onClick={() => setEditing(a)}>
                Edit
              </button>
              <button
                className="link small"
                onClick={() => {
                  if (confirm(`New key for ${a.name}? The current one stops working.`))
                    void act(async () => setShown({ name: a.name, key: (await api.rotateServiceAccount(a.id)).key }));
                }}
              >
                New key
              </button>
              <button className="link small" title="Send it to its apps again" onClick={() => void act(() => api.syncServiceAccount(a.id))}>
                Sync
              </button>
              <button
                className="link small danger"
                onClick={() => {
                  if (confirm(`Revoke ${a.name}? Its key stops working in every app.`)) void act(() => api.deleteServiceAccount(a.id));
                }}
              >
                <Icon name="trash" size={12} /> Revoke
              </button>
            </span>
          </div>
        ))}
      </section>

      <h2>Requests</h2>
      <section className="card setting">
        <label className="check">
          <input
            type="checkbox"
            checked={data.requests_enabled}
            onChange={(e) => void act(() => api.setServiceAccountRequests(e.target.checked))}
          />{" "}
          Let bots and agents ask for a service account
        </label>
        <p className="muted small">
          A requester makes its own key and sends it once with a name and the apps it wants (
          <code>POST /api/service-account-requests</code>). The hub keeps only a hash, so the key never shows here; when you approve,
          the key it already has starts working. It checks with <code>GET /api/service-accounts/me</code>. Leave this off unless
          you're expecting a request: anyone who can reach the hub can ask.
        </p>
        {decided.length > 0 && (
          <ul className="facts small">
            {decided.map((r) => (
              <li key={r.id}>
                {r.name}: {r.status}
                {r.decided_by && ` by ${r.decided_by}`} · {new Date((r.decided_at ?? r.created_at) * 1000).toLocaleString()}
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

function AccountForm({
  apps,
  account,
  onSave,
  onCancel,
}: {
  apps: ServiceApp[];
  account: ServiceAccount | null;
  onSave: (name: string, description: string, apps: Grants) => Promise<void>;
  onCancel: () => void;
}) {
  const [name, setName] = useState(account?.name ?? "");
  const [description, setDescription] = useState(account?.description ?? "");
  const [picked, setPicked] = useState<Grants>(() => Object.fromEntries((account?.apps ?? []).map((a) => [a.id, a.grants])));
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const setGrant = (id: string, grant: Record<string, unknown> | null) =>
    setPicked((p) => {
      const next = { ...p };
      if (grant === null) delete next[id];
      else next[id] = grant;
      return next;
    });

  return (
    <form
      className="card sa-form"
      onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true);
        setError("");
        try {
          await onSave(name.trim(), description.trim(), picked);
        } catch (err) {
          setError(err instanceof Error ? err.message : String(err));
        } finally {
          setBusy(false);
        }
      }}
    >
      <strong>{account ? `Edit ${account.name}` : "New service account"}</strong>
      {!account && <input autoFocus placeholder="Name, e.g. Claude or CI" value={name} onChange={(e) => setName(e.target.value)} />}
      <input placeholder="What it's for (optional)" value={description} onChange={(e) => setDescription(e.target.value)} />
      <div className="sa-app-picks">
        {apps.map((app) => {
          const grant = picked[app.id];
          return (
            <div key={app.id} className="sa-pick">
              <label className="check">
                <input type="checkbox" checked={!!grant} onChange={(e) => setGrant(app.id, e.target.checked ? {} : null)} /> {app.name}
              </label>
              {grant && app.id === "tasks" && <TasksGrant grant={grant} onChange={(g) => setGrant(app.id, g)} />}
              {app.id === "hub" && <span className="muted small">Installed apps, versions, state, history and logs (keys hidden). Can't change anything.</span>}
              {grant && app.id === "ai-platform" && (
                <span className="sa-grant">
                  <span className="muted small">Read-only: status, models, providers.</span>
                  <label className="check small">
                    <input type="checkbox" checked={!!grant.chats} onChange={(e) => setGrant(app.id, e.target.checked ? { chats: true } : {})} /> Also read chats and memory
                  </label>
                </span>
              )}
            </div>
          );
        })}
      </div>
      {error && <p className="error small">{error}</p>}
      <div className="row-actions">
        <button className="primary" disabled={busy || (!account && !name.trim())}>
          {account ? "Save" : "Create and show key"}
        </button>
        <button type="button" className="link small" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}

/** Tasks takes {"projects": [keys], "role": "viewer" | "editor"}; left empty, access is set in Tasks. */
function TasksGrant({ grant, onChange }: { grant: Record<string, unknown>; onChange: (g: Record<string, unknown>) => void }) {
  const projects = Array.isArray(grant.projects) ? (grant.projects as string[]).join(", ") : "";
  const [text, setText] = useState(projects);
  const role = (grant.role as string) || "editor";
  const apply = (t: string, r: string) => {
    const keys = t.split(/[\s,]+/).map((k) => k.trim().toUpperCase()).filter(Boolean);
    onChange(keys.length ? { projects: keys, role: r } : {});
  };
  return (
    <span className="sa-grant">
      <input
        placeholder="Projects, e.g. AMY (empty: choose in Tasks)"
        value={text}
        onChange={(e) => {
          setText(e.target.value);
          apply(e.target.value, role);
        }}
      />
      <select value={role} aria-label="Role" onChange={(e) => apply(text, e.target.value)}>
        <option value="editor">Editor</option>
        <option value="viewer">Viewer</option>
      </select>
    </span>
  );
}

function grantsLine(g: Record<string, unknown>): string {
  if (Array.isArray(g.projects) && g.projects.length) return `${(g.projects as string[]).join(", ")} (${g.role ?? "viewer"})`;
  if (g.chats) return "with chats";
  return "";
}

function appsLine(apps: { name: string; grants: Record<string, unknown> }[]): string {
  if (!apps.length) return "no apps";
  return apps.map((a) => (grantsLine(a.grants) ? `${a.name} (${grantsLine(a.grants)})` : a.name)).join(", ");
}

function syncTitle(app: ServiceAccount["apps"][number]): string {
  if (!app.sync) return "Not sent to the app yet";
  if (!app.sync.ok) return `Couldn't send it: ${app.sync.error}`;
  const notes = app.sync.notes?.length ? ` (${app.sync.notes.join("; ")})` : "";
  return `In ${app.name} since ${new Date(app.sync.at * 1000).toLocaleString()}${notes}`;
}

async function copy(text: string) {
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(text);
  } else {
    // Plain http on the LAN: browsers don't allow clipboard access, so show it to copy.
    window.prompt("Select and copy the key:", text);
  }
}
