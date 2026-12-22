import { useCallback, useEffect, useState } from "react";
import { homeUrl, type Api, type Invite, type SignupSettings, type SignupMode, type User } from "../api";
import { Icon } from "@amy-workspaice/suite/icons";
import { confirmDialog, promptDialog } from "@amy-workspaice/suite/dialog";

type Props = { api: Api; me: User; onError: (e: unknown) => void };

/** Admins manage who can sign in: add people, change roles, reset passwords, remove. */
export function UsersView({ api, me, onError }: Props) {
  const [users, setUsers] = useState<User[] | null>(null);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [role, setRole] = useState("member");
  const [formError, setFormError] = useState("");

  const load = useCallback(() => {
    api.users().then(setUsers).catch(onError);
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

  return (
    <div className="page">
      <h1>Users</h1>
      <p className="muted small">
        <strong>Admins</strong> install and manage apps, settings and users. <strong>Members</strong> can see the installed apps and
        open them.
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
              <span className="row-actions">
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
                    onClick={async () => {
                      if (await confirmDialog({ title: `Remove ${u.username}?`, text: "They won't be able to sign in.", ok: "Remove", danger: true })) void act(() => api.deleteUser(u.id));
                    }}
                  >
                    <Icon name="trash" size={12} /> Remove
                  </button>
                )}
              </span>
            </div>
          ))
        )}
      </section>

      <SignupSection api={api} onError={onError} />

      <h2>Add a person</h2>
      <form
        className="card add-user"
        onSubmit={async (e) => {
          e.preventDefault();
          setFormError("");
          try {
            await api.createUser(username.trim(), password, role);
            setUsername("");
            setPassword("");
            setRole("member");
            load();
          } catch (err) {
            setFormError(err instanceof Error ? err.message : String(err));
          }
        }}
      >
        <input autoComplete="off" placeholder="Username" value={username} onChange={(e) => setUsername(e.target.value)} />
        <input type="password" autoComplete="new-password" placeholder="Starting password (8+ characters)" value={password} onChange={(e) => setPassword(e.target.value)} />
        <select value={role} onChange={(e) => setRole(e.target.value)} aria-label="Role">
          <option value="member">Member</option>
          <option value="admin">Admin</option>
        </select>
        <button className="secondary" disabled={!username.trim() || password.length < 8}>
          Add
        </button>
        {formError && <p className="error small full">{formError}</p>}
        <p className="muted small full">Share the starting password with them; they can change it under their account.</p>
      </form>
    </div>
  );
}

const MODES: { id: SignupMode; label: string; help: string }[] = [
  { id: "off", label: "Off", help: "Only admins add people, below." },
  { id: "invite", label: "Invite links", help: "You make a link for each person. It works once and expires." },
  { id: "open", label: "Open", help: "Anyone who can reach Home can make an account, as a member." },
];

/** Who can make an account in Home (ADR-0017), and invite links. */
function SignupSection({ api, onError }: { api: Api; onError: (e: unknown) => void }) {
  const [data, setData] = useState<SignupSettings | null>(null);
  const [role, setRole] = useState("member");
  const [days, setDays] = useState(7);
  const [note, setNote] = useState("");
  const [made, setMade] = useState<{ link: string; invite: Invite } | null>(null);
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
                const r = await api.createInvite(role, days, note);
                const base = r.home ? homeUrl(r.home) : "<Home's address>";
                setMade({ link: `${base}/signup?invite=${encodeURIComponent(r.code)}`, invite: r.invite });
                setCopied(false);
                setNote("");
                load();
              } catch (err) {
                onError(err);
              }
            }}
          >
            <input placeholder="Who it's for (optional)" value={note} maxLength={100} onChange={(e) => setNote(e.target.value)} />
            <select value={role} onChange={(e) => setRole(e.target.value)} aria-label="Role">
              <option value="member">Member</option>
              <option value="admin">Admin</option>
            </select>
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
                  <span className="muted small"> · {i.role === "admin" ? "Admin" : "Member"}</span>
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
