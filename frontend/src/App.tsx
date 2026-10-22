import { useCallback, useEffect, useMemo, useState } from "react";
import { Api, AuthError, getApiKey, setApiKey } from "./api";
import { Icon } from "./icons";
import { AppsView } from "./views/AppsView";
import { SettingsView } from "./views/SettingsView";

type View = "apps" | "settings";

export function App() {
  const [key, setKey] = useState(getApiKey);
  const api = useMemo(() => new Api(key), [key]);
  const [view, setView] = useState<View>("apps");
  const [error, setError] = useState("");
  const [version, setVersion] = useState("");
  const [menuOpen, setMenuOpen] = useState(false);
  const [updates, setUpdates] = useState(0);

  useEffect(() => {
    fetch("/health")
      .then((r) => r.json())
      .then((h) => setVersion(h.version ?? ""))
      .catch(() => {});
  }, []);

  // The sidebar's update count, also when another page is open.
  useEffect(() => {
    if (!key) return;
    const load = () => api.apps().then((r) => setUpdates(r.apps.filter((a) => a.update_available).length)).catch(() => undefined);
    void load();
    const t = setInterval(load, 10 * 60 * 1000);
    return () => clearInterval(t);
  }, [api, key]);

  const logout = useCallback(() => {
    setApiKey("");
    setKey("");
  }, []);

  const onError = useCallback(
    (e: unknown) => {
      if (e instanceof AuthError) logout();
      setError(e instanceof Error ? e.message : String(e));
    },
    [logout],
  );

  if (!key) {
    return (
      <KeyPrompt
        error={error}
        onSubmit={(k) => {
          setError("");
          setApiKey(k);
          setKey(k);
        }}
      />
    );
  }

  const go = (v: View) => {
    setView(v);
    setMenuOpen(false);
  };

  return (
    <div className="shell">
      <aside className={`sidebar ${menuOpen ? "open" : ""}`}>
        <div className="brand">
          <Logo />
          {version && <span className="version">v{version}</span>}
        </div>
        <p className="readout product">Hub</p>
        <nav>
          <button className={view === "apps" ? "active" : ""} onClick={() => go("apps")}>
            <Icon name="apps" /> Apps
            {updates > 0 && (
              <span className="nav-badge" title={`${updates} update${updates === 1 ? "" : "s"} available`}>
                {updates}
              </span>
            )}
          </button>
          <button className={view === "settings" ? "active" : ""} onClick={() => go("settings")}>
            <Icon name="settings" /> Settings
          </button>
        </nav>
      </aside>
      {menuOpen && <div className="scrim" onClick={() => setMenuOpen(false)} />}
      <div className="main">
        <button className="menu-toggle" aria-label="Menu" onClick={() => setMenuOpen((o) => !o)}>
          <Icon name="apps" size={20} />
        </button>
        {error && (
          <p className="error banner" onClick={() => setError("")}>
            {error}
          </p>
        )}
        {view === "apps" && <AppsView api={api} onError={onError} onOpenSettings={() => go("settings")} onUpdates={setUpdates} />}
        {view === "settings" && <SettingsView api={api} onError={onError} onSignOut={logout} />}
      </div>
    </div>
  );
}

function KeyPrompt({ error, onSubmit }: { error: string; onSubmit: (key: string) => void }) {
  const [value, setValue] = useState("");
  return (
    <form
      className="key-prompt"
      onSubmit={(e) => {
        e.preventDefault();
        if (value.trim()) onSubmit(value.trim());
      }}
    >
      <div className="brand big">
        <Logo />
        <p className="readout">Hub</p>
      </div>
      <p className="muted">
        Enter the hub's API key. On first start it is printed in the container logs and saved to{" "}
        <code>/data/secrets/api_key</code>.
      </p>
      <input type="password" autoFocus placeholder="amy-..." value={value} onChange={(e) => setValue(e.target.value)} />
      <button type="submit" className="primary">
        Continue
      </button>
      {error && <p className="error">{error}</p>}
    </form>
  );
}

/** The brand lockup; the light-ground version shows in the light theme. */
function Logo() {
  return (
    <>
      <img className="brand-logo on-dark" src="/brand/amy-workspaice-lockup.svg" alt="Amy-WorkspAIce" />
      <img className="brand-logo on-light" src="/brand/amy-workspaice-lockup-light.svg" alt="Amy-WorkspAIce" />
    </>
  );
}
