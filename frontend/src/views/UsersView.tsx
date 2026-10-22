import { useCallback, useEffect, useState } from "react";
import type { Api, User } from "../api";
import { Icon } from "../icons";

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
        For now, opening an app gives full access to it; per-person access inside each app comes with suite-wide sign-in.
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
                  onClick={() => {
                    const pw = prompt(`New password for ${u.username} (8+ characters). They'll be signed out everywhere.`);
                    if (pw) void act(() => api.updateUser(u.id, { password: pw }));
                  }}
                >
                  Reset password
                </button>
                {u.id !== me.id && (
                  <button
                    className="link small danger"
                    onClick={() => {
                      if (confirm(`Remove ${u.username}? They won't be able to sign in.`)) void act(() => api.deleteUser(u.id));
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
