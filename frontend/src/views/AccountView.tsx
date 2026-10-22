import { useState } from "react";
import { getPref, setPref, type Api, type User } from "../api";

type Props = { api: Api; user: User; onError: (e: unknown) => void };
type Theme = "dark" | "light" | "system";

/** Your own account: change password, appearance. */
export function AccountView({ api, user, onError }: Props) {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [message, setMessage] = useState("");
  const [theme, setTheme] = useState<Theme>(() => (getPref("theme") as Theme) || "dark");

  const choose = (t: Theme) => {
    setTheme(t);
    setPref("theme", t);
    if (t === "system") document.documentElement.removeAttribute("data-theme");
    else document.documentElement.setAttribute("data-theme", t);
  };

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
        <div className="segmented" role="radiogroup" aria-label="Theme">
          {(["dark", "light", "system"] as Theme[]).map((t) => (
            <button key={t} role="radio" aria-checked={theme === t} className={theme === t ? "active" : ""} onClick={() => choose(t)}>
              {t === "system" ? "Match system" : t[0].toUpperCase() + t.slice(1)}
            </button>
          ))}
        </div>
      </section>
    </div>
  );
}
