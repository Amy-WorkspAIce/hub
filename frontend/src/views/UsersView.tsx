import { useCallback, useEffect, useState } from "react";
import { homeUrl, type AccountApp, type Api, type AuditEvent, type Invite, type Role, type SignupSettings, type SignupMode, type User } from "../api";
import { Icon } from "@amy-workspaice/suite/icons";
import { confirmDialog, promptDialog } from "@amy-workspaice/suite/dialog";

type Props = { api: Api; me: User; onError: (e: unknown) => void };

/** A person's role in one app: its override, else the suite role (AMY-156). */
export const roleIn = (role: Role, appRoles: Record<string, Role> | undefined, app: string): Role => appRoles?.[app] ?? role;

/**
 * "Admin in…": a checkbox per app that signs people in with their hub account. Ticked means admin there. For a suite admin they
 * start ticked, and unticking one makes them a member in that app.
 */
export function AppRolePicker({ apps, role, appRoles, onChange, label = "Admin in" }: { apps: AccountApp[]; role: Role; appRoles: Record<string, Role>; onChange: (next: Record<string, Role>) => void; label?: string }) {
  if (!apps.length) return null;
  return (
    <span className="app-roles" role="group" aria-label={label}>
      <span className="muted small">{label}</span>
      {apps.map((a) => (
        <label key={a.id} className="check small">
          <input
            type="checkbox"
            checked={roleIn(role, appRoles, a.id) === "admin"}
            onChange={(e) => {
              const next = { ...appRoles, [a.id]: (e.target.checked ? "admin" : "member") as Role };
              if (next[a.id] === role) delete next[a.id];
              onChange(next);
            }}
          />{" "}
          {a.name}
        </label>
      ))}
    </span>
  );
}

function when(at: number) {
  return new Date(at * 1000).toLocaleString();
}

/** Who changed this account, and how. */
export function AuditList({ events, withName }: { events: AuditEvent[] | null; withName?: boolean }) {
  if (!events) return <p className="muted small">Loading…</p>;
  if (!events.length) return <p className="muted small">No changes recorded yet.</p>;
  return (
    <ul className="facts small audit">
      {events.map((e, i) => (
        <li key={i}>
          {withName && <strong>{e.name}: </strong>}
          {e.detail} <span className="muted">· {e.by} · {when(e.at)}</span>
        </li>
      ))}
    </ul>
  );
}

/** Admins manage who can sign in: add people, change roles (suite-wide and per app), reset passwords, remove. */
export function UsersView({ api, me, onError }: Props) {
  const [users, setUsers] = useState<User[] | null>(null);
  const [apps, setApps] = useState<AccountApp[]>([]);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [role, setRole] = useState<Role>("member");
  const [newAppRoles, setNewAppRoles] = useState<Record<string, Role>>({});
  const [formError, setFormError] = useState("");
  const [open, setOpen] = useState<string | null>(null);
  const [removing, setRemoving] = useState<string | null>(null);
  const [heir, setHeir] = useState("");
  const [history, setHistory] = useState<AuditEvent[] | null>(null);
  const [changes, setChanges] = useState<AuditEvent[] | null>(null);

  const load = useCallback(() => {
    api.users().then(setUsers).catch(onError);
    api.accountChanges().then((r) => setChanges(r.events)).catch(onError);
  }, [api, onError]);
  useEffect(() => load(), [load]);
  useEffect(() => {
    api.userApps().then((r) => setApps(r.apps)).catch(onError);
  }, [api, onError]);
  useEffect(() => {
    setHistory(null);
    if (open) api.userHistory(open).then((r) => setHistory(r.events)).catch(onError);
  }, [api, onError, open, users]);

  async function act(fn: () => Promise<unknown>) {
    try {
      await fn();
      load();
    } catch (e) {
      onError(e);
    }
  }

  return (
    <div className="page">
      <h1>Users</h1>
      <p className="muted small">
        <strong>Admins</strong> install and manage apps, settings and users here, and are admins in every app unless you untick one.{" "}
        <strong>Members</strong> can see the installed apps and open them. To let a member manage one app's settings without the
        Admin Dashboard, tick it under <strong>Admin in</strong>.
      </p>
      <p className="muted small">
        Apps with accounts sign each person in as themselves, and they see what's shared with them there.
      </p>

      <section className="card user-list">
        {!users ? (
          <p className="muted">Loading…</p>
        ) : (
          users.map((u) => (
            <div key={u.id} className="user-row">
              <span className="user-name">
                <strong>{u.username}</strong>
                {u.id === me.id && <span className="muted small"> (you)</span>}
              </span>
              <select
                value={u.role}
                aria-label="Role"
                onChange={(e) => void act(() => api.updateUser(u.id, { role: e.target.value }))}
              >
                <option value="admin">Admin</option>
                <option value="member">Member</option>
              </select>
              <AppRolePicker
                apps={apps}
                role={u.role}
                appRoles={u.app_roles ?? {}}
                onChange={(next) => void act(() => api.updateUser(u.id, { app_roles: next }))}
              />
              <span className="row-actions">
                <button className="link small" aria-expanded={open === u.id} onClick={() => setOpen(open === u.id ? null : u.id)}>
                  History
                </button>
                <button
                  className="link small"
                  onClick={async () => {
                    const name = await promptDialog({ title: `Rename ${u.username}`, text: "Every app follows: their things, shares and sign-ins move to the new name.", label: "New username", value: u.username, ok: "Rename" });
                    if (name && name.trim() !== u.username) void act(() => api.updateUser(u.id, { username: name.trim() }));
                  }}
                >
                  Rename
                </button>
                <button
                  className="link small"
                  onClick={async () => {
                    const pw = await promptDialog({ title: `New password for ${u.username}`, text: "8 or more characters. They'll be signed out everywhere.", label: "Password", secret: true, ok: "Set password" });
                    if (pw) void act(() => api.updateUser(u.id, { password: pw }));
                  }}
                >
                  Reset password
                </button>
                {u.id !== me.id && (
                  <button
                    className="link small danger"
                    aria-expanded={removing === u.id}
                    onClick={() => {
                      setRemoving(removing === u.id ? null : u.id);
                      setHeir("");
                    }}
                  >
                    <Icon name="trash" size={12} /> Remove
                  </button>
                )}
              </span>
              {removing === u.id && (
                <div className="full user-remove">
                  <p>
                    <strong>Remove {u.username}?</strong> They won't be able to sign in, and every app signs them out.
                  </p>
                  <label>
                    What they have in the apps (pages, tasks, calendars, contacts...){" "}
                    <select value={heir} aria-label="What happens to their things" onChange={(e) => setHeir(e.target.value)}>
                      <option value="">Delete it</option>
                      {users.filter((x) => x.id !== u.id).map((x) => (
                        <option key={x.id} value={x.id}>Give it to {x.username}</option>
                      ))}
                    </select>
                  </label>
                  <p className="row-actions">
                    <button
                      className="danger small"
                      onClick={async () => {
                        const to = users.find((x) => x.id === heir);
                        const text = to ? `Their things in every app go to ${to.username}.` : "Their own things in every app are deleted.";
                        if (await confirmDialog({ title: `Remove ${u.username}?`, text, ok: "Remove", danger: true })) {
                          setRemoving(null);
                          void act(() => api.deleteUser(u.id, heir));
                        }
                      }}
                    >
                      Remove {u.username}
                    </button>
                    <button className="secondary small" onClick={() => setRemoving(null)}>Cancel</button>
                  </p>
                </div>
              )}
              {open === u.id && (
                <div className="full user-history">
                  <AuditList events={history} />
                </div>
              )}
            </div>
          ))
        )}
      </section>

      <SignupSection api={api} apps={apps} onError={onError} />

      <h2>Add a person</h2>
      <form
        className="card add-user"
        onSubmit={async (e) => {
          e.preventDefault();
          setFormError("");
          try {
            await api.createUser(username.trim(), password, role, newAppRoles);
            setUsername("");
            setPassword("");
            setRole("member");
            setNewAppRoles({});
            load();
          } catch (err) {
            setFormError(err instanceof Error ? err.message : String(err));
          }
        }}
      >
        <input autoComplete="off" placeholder="Username" value={username} onChange={(e) => setUsername(e.target.value)} />
        <input type="password" autoComplete="new-password" placeholder="Starting password (8+ characters)" value={password} onChange={(e) => setPassword(e.target.value)} />
        <select value={role} onChange={(e) => { setRole(e.target.value as Role); setNewAppRoles({}); }} aria-label="Role">
          <option value="member">Member</option>
          <option value="admin">Admin</option>
        </select>
        <AppRolePicker apps={apps} role={role} appRoles={newAppRoles} onChange={setNewAppRoles} />
        <button className="secondary" disabled={!username.trim() || password.length < 8}>
          Add
        </button>
        {formError && <p className="error small full">{formError}</p>}
        <p className="muted small full">Share the starting password with them; they can change it under their account.</p>
      </form>

      <h2>Recent changes</h2>
      <section className="card">
        <p className="muted small">Roles, per-app roles, passwords reset, people and service accounts added or removed, and who did it.</p>
        <AuditList events={changes} withName />
      </section>
    </div>
  );
}

const MODES: { id: SignupMode; label: string; help: string }[] = [
  { id: "off", label: "Off", help: "Only admins add people, below." },
  { id: "invite", label: "Invite links", help: "You make a link for each person. It works once and expires." },
  { id: "open", label: "Open", help: "Anyone who can reach Home can make an account, as a member." },
];

/** Who can make an account in Home (ADR-0017), and invite links. */
function SignupSection({ api, apps, onError }: { api: Api; apps: AccountApp[]; onError: (e: unknown) => void }) {
  const [data, setData] = useState<SignupSettings | null>(null);
  const [role, setRole] = useState<Role>("member");
  const [inviteRoles, setInviteRoles] = useState<Record<string, Role>>({});
  const [days, setDays] = useState(7);
  const [note, setNote] = useState("");
  const [email, setEmail] = useState("");
  const [made, setMade] = useState<{ link: string; invite: Invite; emailed?: boolean; email_reason?: string; to?: string } | null>(null);
  const [copied, setCopied] = useState(false);

  const load = useCallback(() => {
    api.signupSettings().then(setData).catch(onError);
  }, [api, onError]);
  useEffect(() => load(), [load]);
  if (!data) return null;
  const mode = MODES.find((m) => m.id === data.mode);

  return (
    <>
      <h2>Signing up</h2>
      <section className="card signup">
        {!data.home && (
          <p className="muted small">
            People sign up in <strong>Home</strong>. Install it from Apps first; until then, add people below.
          </p>
        )}
        <label className="signup-mode">
          Who can make an account
          <select
            value={data.mode}
            onChange={(e) =>
              api
                .setSignupMode(e.target.value as SignupMode)
                .then(setData)
                .catch(onError)
            }
          >
            {MODES.map((m) => (
              <option key={m.id} value={m.id}>
                {m.label}
              </option>
            ))}
          </select>
        </label>
        {mode && <p className="muted small">{mode.help}</p>}
        {data.mode === "open" && (
          <p className="warn small">If Home can be reached from the internet, anyone there can make an account.</p>
        )}
        {data.mode !== "off" && (
          <form
            className="invite-form"
            onSubmit={async (e) => {
              e.preventDefault();
              try {
                const r = await api.createInvite(role, days, note, inviteRoles, email.trim());
                const base = r.home ? homeUrl(r.home) : "<Home's address>";
                setMade({
                  link: `${base}/signup?invite=${encodeURIComponent(r.code)}`,
                  invite: r.invite,
                  emailed: r.emailed,
                  email_reason: r.email_reason,
                  to: email.trim(),
                });
                setCopied(false);
                setNote("");
                setEmail("");
                setInviteRoles({});
                load();
              } catch (err) {
                onError(err);
              }
            }}
          >
            <input placeholder="Who it's for (optional)" value={note} maxLength={100} onChange={(e) => setNote(e.target.value)} />
            <input
              type="email"
              placeholder="Email it to (optional)"
              value={email}
              maxLength={254}
              onChange={(e) => setEmail(e.target.value)}
              title="Sent through the email server linked in Settings, Linked services"
            />
            <select value={role} onChange={(e) => { setRole(e.target.value as Role); setInviteRoles({}); }} aria-label="Role">
              <option value="member">Member</option>
              <option value="admin">Admin</option>
            </select>
            <AppRolePicker apps={apps} role={role} appRoles={inviteRoles} onChange={setInviteRoles} />
            <select value={days} onChange={(e) => setDays(Number(e.target.value))} aria-label="Expires">
              {[1, 3, 7, 14, 30].map((d) => (
                <option key={d} value={d}>
                  {d === 1 ? "1 day" : `${d} days`}
                </option>
              ))}
            </select>
            <button className="secondary">Make an invite link</button>
          </form>
        )}
        {made && (
          <div className="invite-made">
            {made.to && made.emailed && <p className="ok small">Emailed to {made.to}.</p>}
            {made.to && made.emailed === false && <p className="warn small">Not emailed: {made.email_reason}</p>}
            <p className="small">
              Send this to {made.invite.note || "them"}. It's shown only now, works once, and expires in {days === 1 ? "a day" : `${days} days`}.
            </p>
            <div className="invite-link">
              <code>{made.link}</code>
              <button
                className="secondary small"
                onClick={() => {
                  void navigator.clipboard?.writeText(made.link);
                  setCopied(true);
                }}
              >
                {copied ? "Copied" : "Copy"}
              </button>
            </div>
          </div>
        )}
        {data.invites.length > 0 && (
          <div className="invite-list">
            {data.invites.map((i) => (
              <div key={i.id} className="user-row">
                <span className="user-name">
                  {i.note || <span className="muted">No note</span>}
                  <span className="muted small">
                    {" "}
                    · {i.role === "admin" ? "Admin" : "Member"}
                    {Object.entries(i.app_roles ?? {}).map(([app, r]) => ` · ${r === "admin" ? "admin" : "member"} in ${apps.find((a) => a.id === app)?.name ?? app}`)}
                  </span>
                </span>
                <span className={`tag ${i.status === "open" ? "" : "muted"}`}>
                  {i.status === "used"
                    ? `Used by ${i.used_by}`
                    : i.status === "expired"
                      ? "Expired"
                      : `Open until ${new Date(i.expires_at * 1000).toLocaleDateString()}`}
                </span>
                <span className="row-actions">
                  <button className="link small danger" onClick={() => api.deleteInvite(i.id).then(load).catch(onError)}>
                    <Icon name="trash" size={12} /> {i.status === "open" ? "Cancel" : "Remove"}
                  </button>
                </span>
              </div>
            ))}
          </div>
        )}
      </section>
    </>
  );
}
