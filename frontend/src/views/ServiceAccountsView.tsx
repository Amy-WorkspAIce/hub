import { useCallback, useEffect, useState } from "react";
import type { Api, AuditEvent, GrantItems, Grants, ScopeInfo, ServiceAccount, ServiceAccountRequest, ServiceAccountsResponse, ServiceApp } from "../api";
import { AuditList } from "./UsersView";
import { Icon } from "@amy-workspaice/suite/icons";
import { confirmDialog, promptDialog } from "@amy-workspaice/suite/dialog";

type Props = { api: Api; onError: (e: unknown) => void };

/** Service accounts: named accounts for bots, agents and scripts, with one key for every app they may use. */
export function ServiceAccountsView({ api, onError }: Props) {
  const [data, setData] = useState<ServiceAccountsResponse | null>(null);
  const [editing, setEditing] = useState<ServiceAccount | "new" | null>(null);
  const [reviewing, setReviewing] = useState<ServiceAccountRequest | null>(null);
  const [shown, setShown] = useState<{ name: string; key: string } | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [history, setHistory] = useState<AuditEvent[] | null>(null);

  const load = useCallback(() => {
    api.serviceAccounts().then(setData).catch(onError);
  }, [api, onError]);
  useEffect(() => load(), [load]);
  useEffect(() => {
    setHistory(null);
    if (open) api.serviceAccountHistory(open).then((r) => setHistory(r.events)).catch(onError);
  }, [api, onError, open, data]);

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
  const changed = data.scope_changes ?? [];
  const lostAdmin = changed.filter((c) => c.withheld.length > 0);
  const decided = data.requests.filter((r) => r.status !== "pending");

  return (
    <div className="page service-accounts">
      <h1>Service accounts</h1>
      <p className="muted small">
        Accounts for bots, AI agents and scripts. Each has a name, one key, and the apps it may use. The hub sends each app the
        account's name and a hash of its key (never the key), so what it does there is credited to it. What it can touch inside an
        app (which projects, say) is set per app.
      </p>

      {changed.length > 0 && (
        <div className="card sa-notice" role="status">
          <strong>
            {new Set(changed.map((c) => c.account)).size} older account{new Set(changed.map((c) => c.account)).size === 1 ? " was" : "s were"} given
            real scopes
          </strong>
          <p className="muted small">
            They were set before scopes, which let them do everything their role allowed. Each now has what it could do before,
            except admin rights.
          </p>
          {lostAdmin.length > 0 && (
            <ul className="small">
              {lostAdmin.map((c) => (
                <li key={`${c.account}-${c.app}`}>
                  <strong>{c.name}</strong> in {c.app_name} lost {c.withheld.map((s) => <code key={s}>{s}</code>)}
                </li>
              ))}
            </ul>
          )}
          <p className="muted small">If one of them needs an admin right back, edit the account and tick it.</p>
          <div className="row-actions">
            <button className="link small" onClick={() => void act(() => api.dismissScopeChanges())}>
              Got it
            </button>
          </div>
        </div>
      )}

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
                  <button className="secondary" onClick={() => setReviewing(r)} title="See exactly what it asks for, trim it, then approve">
                    Review
                  </button>
                  <button className="link small" onClick={() => void act(() => api.approveRequest(r.id))}>
                    Approve as asked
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

      {reviewing && (
        <AccountForm
          apps={data.apps}
          account={reviewing}
          approving
          onCancel={() => setReviewing(null)}
          onSave={async (_name, _description, apps) => {
            await api.approveRequest(reviewing.id, apps);
            setReviewing(null);
            load();
          }}
        />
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
              {a.apps.some((app) => app.sync?.notes?.length) && (
                <ul className="sa-notes muted small">
                  {a.apps.flatMap((app) => (app.sync?.notes ?? []).map((note) => <li key={`${app.id}:${note}`}>{note}</li>))}
                </ul>
              )}
              <div className="muted small">
                {a.source === "request" ? "Requested, approved" : "Made"} by {a.created_by} · {new Date(a.created_at * 1000).toLocaleDateString()}
              </div>
              {open === a.id && <AuditList events={history} />}
            </div>
            <span className="row-actions">
              <button className="link small" aria-expanded={open === a.id} onClick={() => setOpen(open === a.id ? null : a.id)}>
                History
              </button>
              <button className="link small" onClick={() => setEditing(a)}>
                Edit
              </button>
              <button
                className="link small"
                onClick={async () => {
                  if (await confirmDialog({ title: `New key for ${a.name}?`, text: "The current one stops working.", ok: "Make a new key" }))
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
                onClick={async () => {
                  if (await confirmDialog({ title: `Revoke ${a.name}?`, text: "Its key stops working in every app.", ok: "Revoke", danger: true })) void act(() => api.deleteServiceAccount(a.id));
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
          you're expecting a request: anyone who can reach the Admin Dashboard can ask.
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
  approving,
  onSave,
  onCancel,
}: {
  apps: ServiceApp[];
  account: ServiceAccount | ServiceAccountRequest | null;
  approving?: boolean;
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
      <strong>{approving ? `Approve ${account?.name}: what it may use` : account ? `Edit ${account.name}` : "New service account"}</strong>
      {!account && <input autoFocus placeholder="Name, e.g. Claude or CI" value={name} onChange={(e) => setName(e.target.value)} />}
      <input placeholder="What it's for (optional)" value={description} onChange={(e) => setDescription(e.target.value)} />
      <div className="row-actions">
        <button
          type="button"
          className="link small"
          onClick={async () => {
            if (
              await confirmDialog({
                title: "Admin in every app?",
                text: "It can change everything in each app, and install, update, start and stop apps in the Admin Dashboard. It still can't manage people, keys, backups or service accounts. Apps installed later aren't included: add them on purpose.",
                ok: "Make it admin everywhere",
                danger: true,
              })
            )
              setPicked((p) => Object.fromEntries(apps.filter((a) => a.scopes?.length).map((a) => [a.id, { ...(p[a.id] ?? {}), preset: "admin", scopes: a.scopes!.map((s) => s.id) }])));
          }}
        >
          Admin in every app…
        </button>
      </div>
      <div className="sa-app-picks">
        {apps.map((app) => {
          const grant = picked[app.id];
          return (
            <div key={app.id} className="sa-pick">
              <label className="check">
                <input
                  type="checkbox"
                  checked={!!grant}
                  onChange={(e) => setGrant(app.id, e.target.checked ? (app.scopes?.length ? { preset: "read", scopes: reads(app.scopes) } : {}) : null)}
                />{" "}
                {app.name}
              </label>
              {grant && app.items && <ItemsGrant items={app.items} app={app.name} scopes={app.scopes ?? []} grant={grant} onChange={(g) => setGrant(app.id, g)} />}
              {grant && !!app.scopes?.length && <ScopeGrant scopes={app.scopes} grant={grant} onChange={(g) => setGrant(app.id, g)} />}
              {grant && !app.scopes?.length && app.supported && (
                <span className="muted small">This version of {app.name} has no scopes yet, so an account may do nothing there: update it first.</span>
              )}
            </div>
          );
        })}
      </div>
      {error && <p className="error small">{error}</p>}
      <div className="row-actions">
        <button className="primary" disabled={busy || (!account && !name.trim())}>
          {approving ? "Approve" : account ? "Save" : "Create and show key"}
        </button>
        <button type="button" className="link small" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}

const reads = (scopes: ScopeInfo[]) => scopes.filter((s) => !s.write).map((s) => s.id);
const manages = (s: ScopeInfo) => Boolean(s.admin) || s.id.endsWith(":admin");

const PRESETS: { id: string; label: string }[] = [
  { id: "read", label: "Read everything" },
  { id: "write", label: "Read and write" },
  { id: "admin", label: "Admin" },
];

function presetIds(preset: string, scopes: ScopeInfo[]): string[] {
  if (preset === "read") return reads(scopes);
  if (preset === "write") return scopes.filter((s) => !manages(s)).map((s) => s.id);
  return scopes.map((s) => s.id);
}

/**
 * What the account may do in one app (AMY-116, AMY-156): a preset, or a checklist of its scopes. Presets follow app updates
 * (Admin gets scopes a newer version adds); Custom stays exactly as ticked. Only Admin includes admin scopes (AMY-129).
 */
function ScopeGrant({ scopes, grant, onChange }: { scopes: ScopeInfo[]; grant: Record<string, unknown>; onChange: (g: Record<string, unknown>) => void }) {
  const chosen = new Set(Array.isArray(grant.scopes) ? (grant.scopes as string[]) : []);
  const preset = typeof grant.preset === "string" ? grant.preset : "custom";
  const custom = (ids: string[]) => {
    const rest = Object.fromEntries(Object.entries(grant).filter(([k]) => k !== "preset"));
    onChange({ ...rest, scopes: ids });
  };
  const groups: [string, ScopeInfo[]][] = [
    ["Read", scopes.filter((s) => !s.write)],
    ["Changes", scopes.filter((s) => s.write && !manages(s))],
    ["Admin", scopes.filter(manages)],
  ];
  return (
    <div className="sa-scopes">
      <div className="sa-presets" role="radiogroup" aria-label="Presets">
        {PRESETS.map((p) => (
          <label key={p.id} className="check small">
            <input type="radio" checked={preset === p.id} onChange={() => onChange({ ...grant, preset: p.id, scopes: presetIds(p.id, scopes) })} /> {p.label}
          </label>
        ))}
        <label className="check small">
          <input type="radio" checked={preset === "custom"} onChange={() => custom([...chosen])} /> Custom
        </label>
      </div>
      <span className="muted small">
        {preset === "admin"
          ? "Everything this app offers, including managing it, and anything a later version adds."
          : preset === "custom"
            ? "Exactly what's ticked, even after the app is updated."
            : "Follows app updates: a later version's new scopes of this kind are included."}
      </span>
      {groups.filter(([, list]) => list.length > 0).map(([title, list]) => (
        <div key={title} className="sa-scope-group">
          <span className="muted small">{title === "Admin" ? "Admin (only if it must manage the app)" : title}</span>
          {list.map((s) => (
            <label key={s.id} className={`check small ${s.write ? "write" : ""} ${manages(s) ? "admin" : ""}`} title={s.description}>
              <input
                type="checkbox"
                checked={chosen.has(s.id)}
                onChange={(e) => custom(e.target.checked ? [...chosen, s.id] : [...chosen].filter((x) => x !== s.id))}
              />{" "}
              {s.label} <code className="muted">{s.id}</code>
            </label>
          ))}
        </div>
      ))}
    </div>
  );
}

/**
 * Items the grant names by key (Tasks projects, Docs spaces): {[items.key]: [KEYS], role}. As editor, the account may
 * make a named item that doesn't exist yet, and only those, with the app's create scope or its admin scope (AMY-249);
 * left empty, access is set in the app.
 */
function ItemsGrant({
  items,
  app,
  scopes,
  grant,
  onChange,
}: {
  items: GrantItems;
  app: string;
  scopes: ScopeInfo[];
  grant: Record<string, unknown>;
  onChange: (g: Record<string, unknown>) => void;
}) {
  const named = Array.isArray(grant[items.key]) ? (grant[items.key] as string[]).join(", ") : "";
  const [text, setText] = useState(named);
  const role = (grant.role as string) || "editor";
  const apply = (t: string, r: string) => {
    const keys = t.split(/[\s,]+/).map((k) => k.trim().toUpperCase()).filter(Boolean);
    const rest = Object.fromEntries(Object.entries(grant).filter(([k]) => k !== items.key && k !== "role"));
    onChange(keys.length ? { ...rest, [items.key]: keys, role: r } : rest);
  };
  return (
    <span className="sa-grant">
      <input
        placeholder={`${items.label}, e.g. AMY (empty: choose in ${app})`}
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
      {named && <span className="muted small">{makeHint(items, app, role, scopes, grant)}</span>}
    </span>
  );
}

/** What the account can make of the items it names, and what it still lacks for that (AMY-249). */
function makeHint(items: GrantItems, app: string, role: string, scopes: ScopeInfo[], grant: Record<string, unknown>): string {
  const what = items.label.toLowerCase();
  if (role !== "editor") return `As viewer it can't make any of these ${what} that don't exist yet: choose Editor, or make them in ${app} yourself first.`;
  const chosen = new Set(Array.isArray(grant.scopes) ? (grant.scopes as string[]) : []);
  const admin = scopes.some((s) => manages(s) && chosen.has(s.id));
  const need = items.create_scope ? scopes.find((s) => s.id === items.create_scope) : undefined;
  if (!admin && need && !chosen.has(need.id))
    return `To make any of these ${what} that don't exist yet, it also needs "${need.label}" (${need.id}). No admin right is needed.`;
  return `Any of these ${what} that don't exist yet, it may make (only these, nothing else), shared with you.`;
}

function grantsLine(g: Record<string, unknown>): string {
  const parts: string[] = [];
  const named = Object.values(g).find((v): v is string[] => Array.isArray(v) && v !== g.scopes);
  if (named?.length) parts.push(`${named.join(", ")} (${g.role ?? "viewer"})`);
  const preset = PRESETS.find((p) => p.id === g.preset);
  if (preset) parts.push(preset.label);
  else if (Array.isArray(g.scopes)) {
    const s = g.scopes as string[];
    parts.push(s.length === 0 ? "no scopes" : s.length <= 3 ? s.join(", ") : `${s.length} scopes`);
  }
  return parts.join(" · ");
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
    await promptDialog({ title: "The key", label: "Select and copy it", value: text, ok: "Done" });
  }
}
