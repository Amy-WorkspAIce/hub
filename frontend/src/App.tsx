import { useCallback, useEffect, useMemo, useState } from "react";
import { Api, AuthError, homeUrl, type HomePorts, type User } from "./api";
import { Icon } from "@amy-workspaice/suite/icons";
import { DialogHost } from "@amy-workspaice/suite/dialog";
import { useSuiteTheme } from "@amy-workspaice/suite/theme";
import { AccountView } from "./views/AccountView";
import { AppsView } from "./views/AppsView";
import { ServiceAccountsView } from "./views/ServiceAccountsView";
import { SettingsView } from "./views/SettingsView";
import { UsersView } from "./views/UsersView";

type View = "apps" | "users" | "service-accounts" | "settings" | "account";

const PATHS: Record<View, string> = { apps: "/", users: "/users", "service-accounts": "/service-accounts", settings: "/settings", account: "/account" };

/** The page for an address: one URL per page (AMY-157), so refresh, back/forward and links work. */
function viewAt(pathname: string): View {
  const path = pathname.replace(/\/+$/, "") || "/";
  return (Object.keys(PATHS) as View[]).find((v) => PATHS[v] === path) ?? "apps";
}

export function App() {
  const api = useMemo(() => new Api(), []);
  const [auth, setAuth] = useState<{ setupRequired: boolean; user: User | null; home?: HomePorts | null } | null>(null);
  const [view, setView] = useState<View>(() => viewAt(window.location.pathname));
  const [error, setError] = useState("");
  const [version, setVersion] = useState("");
  const [menuOpen, setMenuOpen] = useState(false);
  const [updates, setUpdates] = useState(0);
  const user = auth?.user ?? null;
  const admin = user?.role === "admin";

  const loadAuth = useCallback(async () => {
    try {
      const s = await api.authStatus();
      setAuth({ setupRequired: s.setup_required, user: s.user, home: s.home ?? null });
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setAuth({ setupRequired: false, user: null });
    }
  }, [api]);

  useEffect(() => {
    const back = () => setView(viewAt(window.location.pathname));
    window.addEventListener("popstate", back);
    return () => window.removeEventListener("popstate", back);
  }, []);

  useEffect(() => {
    void loadAuth();
    fetch("/health")
      .then((r) => r.json())
      .then((h) => setVersion(h.version ?? ""))
      .catch(() => {});
  }, [loadAuth]);

  const onError = useCallback((e: unknown) => {
    if (e instanceof AuthError) {
      setAuth((a) => (a ? { ...a, user: null } : a));
      return;
    }
    setError(e instanceof Error ? e.message : String(e));
  }, []);

  useEffect(() => {
    if (!admin) return;
    const load = () =>
      api
        .apps()
        .then((r) => setUpdates(r.apps.filter((a) => a.update_available).length))
        .catch(() => undefined);
    void load();
    const t = setInterval(load, 10 * 60 * 1000);
    return () => clearInterval(t);
  }, [api, admin]);

  if (!auth) return <div className="key-prompt"><p className="muted">Loading…</p></div>;
  if (auth.setupRequired) return <SetupForm api={api} onDone={(u) => setAuth({ setupRequired: false, user: u })} />;
  if (!user) return <LoginForm api={api} home={auth?.home ?? null} onDone={(u) => setAuth({ setupRequired: false, user: u, home: auth?.home ?? null })} />;
  if (!admin && auth.home?.running) return <ToHome home={auth.home} />;

  const go = (v: View) => {
    if (window.location.pathname !== PATHS[v]) history.pushState(null, "", PATHS[v]);
    setView(v);
    setMenuOpen(false);
    setError("");
  };
  const signOut = async () => {
    await api.logout().catch(() => undefined);
    setAuth({ setupRequired: false, user: null });
    history.replaceState(null, "", "/");
    setView("apps");
  };

  return (
    <div className="shell">
      <DialogHost />
      <aside className={`sidebar ${menuOpen ? "open" : ""}`}>
        <div className="brand">
          <Logo />
          {version && <span className="version">v{version}</span>}
        </div>
        <p className="readout product">Admin Dashboard</p>
        <nav>
          <button className={view === "apps" ? "active" : ""} onClick={() => go("apps")}>
            <Icon name="apps" /> Apps
            {admin && updates > 0 && (
              <span className="nav-badge" title={`${updates} update${updates === 1 ? "" : "s"} available`}>
                {updates}
              </span>
            )}
          </button>
          {admin && (
            <button className={view === "users" ? "active" : ""} onClick={() => go("users")}>
              <Icon name="user" /> Users
            </button>
          )}
          {admin && (
            <button className={view === "service-accounts" ? "active" : ""} onClick={() => go("service-accounts")}>
              <Icon name="lock" /> Service accounts
            </button>
          )}
          {admin && (
            <button className={view === "settings" ? "active" : ""} onClick={() => go("settings")}>
              <Icon name="settings" /> Settings
            </button>
          )}
        </nav>
        <div className="sidebar-footer">
          <button className={`account-link ${view === "account" ? "active" : ""}`} onClick={() => go("account")} title="Your account">
            <Icon name="user" size={14} /> {user.username}
            <span className="readout">{user.role}</span>
          </button>
          <button className="link small" onClick={() => void signOut()}>
            Sign out
          </button>
        </div>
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
        {view === "apps" && <AppsView api={api} admin={admin} onError={onError} onOpenSettings={() => go("settings")} onUpdates={setUpdates} />}
        {view === "users" && admin && <UsersView api={api} me={user} onError={onError} />}
        {view === "service-accounts" && admin && <ServiceAccountsView api={api} onError={onError} />}
        {view === "settings" && admin && <SettingsView api={api} onError={onError} />}
        {view === "account" && <AccountView api={api} user={user} onError={onError} />}
      </div>
    </div>
  );
}

/** Members work in Home: the Admin Dashboard is for setting the install up (AMY-76). With Home
 * installed and running they're sent there; without it they keep the app list here. */
function ToHome({ home }: { home: HomePorts }) {
  const url = homeUrl(home);
  useEffect(() => {
    window.location.replace(url);
  }, [url]);
  return (
    <div className="key-prompt">
      <div className="brand big">
        <Logo />
        <p className="readout product">Admin Dashboard</p>
      </div>
      <p className="muted">The Admin Dashboard is where admins install and set up apps. Your apps, files and search are in Home.</p>
      <a className="button primary" href={url}>
        Go to Home
      </a>
    </div>
  );
}

function SetupForm({ api, onDone }: { api: Api; onDone: (u: User) => void }) {
  const [apiKey, setApiKey] = useState("");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const mismatch = confirm.length > 0 && confirm !== password;
  return (
    <form
      className="key-prompt"
      onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true);
        setError("");
        try {
          onDone((await api.setup(apiKey.trim(), username.trim(), password)).user);
        } catch (err) {
          setError(err instanceof Error ? err.message : String(err));
        } finally {
          setBusy(false);
        }
      }}
    >
      <div className="brand big">
        <Logo />
        <p className="readout product">Admin Dashboard setup</p>
      </div>
      <p className="muted">
        Create the admin account. To prove this is your server, paste the Admin Dashboard's API key once: it's in the container log and in{" "}
        <code>/data/secrets/api_key</code>. After this you'll sign in with your username and password.
      </p>
      <input type="password" autoFocus placeholder="API key (amy-…)" value={apiKey} onChange={(e) => setApiKey(e.target.value)} />
      <input autoComplete="username" placeholder="Admin username" value={username} onChange={(e) => setUsername(e.target.value)} />
      <input type="password" autoComplete="new-password" placeholder="Password (8+ characters)" value={password} onChange={(e) => setPassword(e.target.value)} />
      <input type="password" autoComplete="new-password" placeholder="Confirm password" value={confirm} onChange={(e) => setConfirm(e.target.value)} />
      {mismatch && <p className="error small">The passwords don't match.</p>}
      <button type="submit" className="primary" disabled={busy || !apiKey || !username || password.length < 8 || confirm !== password}>
        {busy ? "Creating…" : "Create admin account"}
      </button>
      {error && <p className="error">{error}</p>}
    </form>
  );
}

function LoginForm({ api, onDone, home }: { api: Api; onDone: (u: User) => void; home: HomePorts | null }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  return (
    <form
      className="key-prompt"
      onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true);
        setError("");
        try {
          onDone((await api.login(username.trim(), password)).user);
        } catch (err) {
          setError(err instanceof Error ? err.message : String(err));
        } finally {
          setBusy(false);
        }
      }}
    >
      <div className="brand big">
        <Logo />
        <p className="readout product">Admin Dashboard</p>
      </div>
      {home && (
        <p className="card home-pointer">
          Here to work, not to set things up? <a href={homeUrl(home)}>Go to Home</a> to sign in and open your apps.
        </p>
      )}
      <input autoFocus autoComplete="username" placeholder="Username" value={username} onChange={(e) => setUsername(e.target.value)} />
      <input type="password" autoComplete="current-password" placeholder="Password" value={password} onChange={(e) => setPassword(e.target.value)} />
      <button type="submit" className="primary" disabled={busy || !username || !password}>
        {busy ? "Signing in…" : "Sign in"}
      </button>
      {error && <p className="error">{error}</p>}
      <p className="muted small">Forgot your password? Ask an admin to reset it.</p>
    </form>
  );
}

/** The brand lockup (the light-ground version shows in the light theme), or the suite's own
 * logo and name when an admin set them. */
function Logo() {
  const suite = useSuiteTheme();
  if (suite?.brand.logo || suite?.brand.name) {
    return (
      <span className="brand-custom">
        {suite.brand.logo && <img className="brand-logo custom" src={suite.brand.logo} alt={suite.brand.name ?? "Logo"} />}
        {suite.brand.name && !suite.brand.logo && <span className="brand-name">{suite.brand.name}</span>}
      </span>
    );
  }
  return (
    <>
      <img className="brand-logo on-dark" src="/brand/amy-workspaice-lockup.svg" alt="Amy-WorkspAIce" />
      <img className="brand-logo on-light" src="/brand/amy-workspaice-lockup-light.svg" alt="Amy-WorkspAIce" />
    </>
  );
}
