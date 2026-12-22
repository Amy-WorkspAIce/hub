import { useEffect, useState } from "react";
import type { AccountApp, Api, User } from "../api";
import { OwnTheme } from "./Appearance";

type Props = { api: Api; user: User; onError: (e: unknown) => void };

/** Your own account: change password, appearance. */
export function AccountView({ api, user, onError }: Props) {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [message, setMessage] = useState("");
  const [adminIn, setAdminIn] = useState<AccountApp[] | null>(null);
  useEffect(() => {
    api
      .authStatus()
      .then((s) => setAdminIn(s.user?.admin_in ?? []))
      .catch(onError);
  }, [api, onError]);

  return (
    <div className="page settings">
      <h1>Your account</h1>
      <section className="card setting">
        <h2>
          {user.username} <span className="readout">{user.role}</span>
        </h2>
        <p className="muted small">
          {user.role === "admin"
            ? "You manage the Admin Dashboard: apps, settings, people and service accounts."
            : "You can see the installed apps and open them. The Admin Dashboard's settings are for admins."}
        </p>
        {adminIn && (
          <p className="small">
            {adminIn.length ? (
              <>
                You're an admin in <strong>{adminIn.map((a) => a.name).join(", ")}</strong>: you can change those apps' own settings.
              </>
            ) : (
              "You're a member in every app: you use them, but don't manage their settings."
            )}
          </p>
        )}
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
