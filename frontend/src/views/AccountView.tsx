import { useState } from "react";
import type { Api, User } from "../api";
import { OwnTheme } from "./Appearance";

type Props = { api: Api; user: User; onError: (e: unknown) => void };

/** Your own account: change password, appearance. */
export function AccountView({ api, user, onError }: Props) {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [message, setMessage] = useState("");

  return (
    <div className="page settings">
      <h1>Your account</h1>
      <section className="card setting">
        <h2>
          {user.username} <span className="readout">{user.role}</span>
        </h2>
      </section>

      <section className="card setting">
        <h2>Change password</h2>
        <form
          className="stack-form"
          onSubmit={async (e) => {
            e.preventDefault();
            setMessage("");
            try {
              await api.changePassword(current, next);
              setCurrent("");
              setNext("");
              setConfirm("");
              setMessage("Password changed. Other devices were signed out.");
            } catch (err) {
              onError(err);
            }
          }}
        >
          <input type="password" autoComplete="current-password" placeholder="Current password" value={current} onChange={(e) => setCurrent(e.target.value)} />
          <input type="password" autoComplete="new-password" placeholder="New password (8+ characters)" value={next} onChange={(e) => setNext(e.target.value)} />
          <input type="password" autoComplete="new-password" placeholder="Confirm new password" value={confirm} onChange={(e) => setConfirm(e.target.value)} />
          {confirm && confirm !== next && <p className="error small">The passwords don't match.</p>}
          <div>
            <button className="secondary" disabled={!current || next.length < 8 || confirm !== next}>
              Change password
            </button>
          </div>
          {message && <p className="ok small">{message}</p>}
        </form>
      </section>

      <section className="card setting">
        <h2>Appearance</h2>
        <OwnTheme api={api} onError={onError} />
      </section>
    </div>
  );
}
