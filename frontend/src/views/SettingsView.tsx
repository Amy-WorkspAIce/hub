import { useEffect, useState } from "react";
import type { Api, HubSettings, SystemInfo } from "../api";
import { SuiteAppearanceSettings } from "./Appearance";
import { BackupSettings } from "./BackupSettings";
import { HttpsSettings } from "./HttpsSettings";
import { LinkedServices } from "./LinkedServices";

type Props = { api: Api; onError: (e: unknown) => void };

export function SettingsView({ api, onError }: Props) {
  const [settings, setSettings] = useState<HubSettings | null>(null);
  const [system, setSystem] = useState<SystemInfo | null>(null);

  useEffect(() => {
    api.settings().then(setSettings).catch(onError);
    api.system().then(setSystem).catch(onError);
  }, [api, onError]);

  if (!settings) return <div className="page"><p className="muted">Loading…</p></div>;

  return (
    <div className="page settings">
      <h1>Settings</h1>
      <GitHub api={api} settings={settings} onChange={setSettings} />
      <ExternalAi api={api} settings={settings} onChange={setSettings} />
      <LinkedServices api={api} onError={onError} />
      <HttpsSettings api={api} onError={onError} />
      <BackupSettings api={api} onError={onError} />
      <SuiteAppearanceSettings api={api} onError={onError} />

      <section className="card setting">
        <h2>System</h2>
        {system ? (
          <ul className="facts small">
            <li>
              Docker: {system.docker.ok ? <span className="ok">connected (v{system.docker.version})</span> : <span className="error">{system.docker.error}</span>}
            </li>
            <li>
              GPU for apps:{" "}
              {system.gpu_mode === "runtime"
                ? "NVIDIA runtime"
                : system.gpu_mode === "device-request"
                  ? "NVIDIA container toolkit (if installed; apps fall back to CPU otherwise)"
                  : "unknown"}
            </li>
            <li>
              App data: {system.apps_dir ? <code>{system.apps_dir}/&lt;app&gt;</code> : "Docker volumes (amy-<app>-data)"}
            </li>
            <li>
              Apps come from GitHub repos in <code>{system.github.org}</code> tagged <code>{system.github.topic}</code>.
            </li>
          </ul>
        ) : (
          <p className="muted small">Loading…</p>
        )}
      </section>

      <section className="card setting">
        <h2>Admin Dashboard API key</h2>
        <p className="muted small">
          People sign in with their accounts (Users). The hub API key (<code>/data/secrets/api_key</code>) is only for scripts and
          tools calling the Admin Dashboard's API, and acts as an admin.
        </p>
      </section>

      <p className="muted small">Amy-WorkspAIce Admin Dashboard v{settings.version}</p>
    </div>
  );
}

function GitHub({ api, settings, onChange }: { api: Api; settings: HubSettings; onChange: (s: HubSettings) => void }) {
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const g = settings.github;
  const canPull = g.kind === "classic" && g.scopes.some((s) => s === "read:packages" || s === "write:packages");

  async function run(fn: () => Promise<HubSettings>) {
    setBusy(true);
    setError("");
    try {
      onChange(await fn());
      setToken("");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card setting">
      <div className="setting-head">
        <h2>GitHub access</h2>
        {g.token_set ? <span className="tag ok">Connected</span> : <span className="tag">Not connected</span>}
      </div>
      <p className="muted small">
        Public apps install without this. A token shows the <strong>private</strong> apps your GitHub account can see, and lets the hub
        download their images.
      </p>
      {g.token_set ? (
        <>
          <div className="row-between">
            <span>
              {g.username ? (
                <>
                  Connected as <strong>@{g.username}</strong>
                </>
              ) : (
                "Token set"
              )}
              {g.source === "env" && <span className="muted small"> (from AMY_GITHUB_TOKEN)</span>}
            </span>
            {g.source !== "env" && (
              <button className="link danger" disabled={busy} onClick={() => void run(api.clearGithubToken)}>
                Remove
              </button>
            )}
          </div>
          {!canPull && g.kind && (
            <p className="warn small">
              This token can list private apps but probably can't download their images: GitHub's container registry needs a
              <strong> classic</strong> token with the <code>read:packages</code> scope.
            </p>
          )}
        </>
      ) : (
        <form
          className="inline-form"
          onSubmit={(e) => {
            e.preventDefault();
            if (token.trim()) void run(() => api.saveGithubToken(token.trim()));
          }}
        >
          <input type="password" autoComplete="off" placeholder="ghp_…" value={token} onChange={(e) => setToken(e.target.value)} />
          <button className="primary" disabled={busy || !token.trim()}>
            {busy ? "Checking…" : "Save"}
          </button>
        </form>
      )}
      {error && <p className="error small">{error}</p>}
      <p className="muted small">
        Create a <strong>classic</strong> token at{" "}
        <a href="https://github.com/settings/tokens/new?scopes=repo,read:packages&description=Amy-WorkspAIce%20Hub" target="_blank" rel="noreferrer">
          github.com/settings/tokens
        </a>{" "}
        with <code>repo</code> and <code>read:packages</code>. It's stored on your server only (in <code>/data/secrets</code>).
      </p>
    </section>
  );
}

function ExternalAi({ api, settings, onChange }: { api: Api; settings: HubSettings; onChange: (s: HubSettings) => void }) {
  const [url, setUrl] = useState("");
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function run(fn: () => Promise<HubSettings>) {
    setBusy(true);
    setError("");
    try {
      onChange(await fn());
      setUrl("");
      setKey("");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card setting">
      <div className="setting-head">
        <h2>Existing AI Platform</h2>
        {settings.external_ai && <span className="tag ok">Connected</span>}
      </div>
      <p className="muted small">
        Already running an AI Platform the Admin Dashboard didn't install (for example from the Unraid template)? Connect it and apps that need AI
        will use it. An AI Platform installed through the Admin Dashboard takes precedence.
      </p>
      {settings.external_ai ? (
        <div className="row-between">
          <code>{settings.external_ai.url}</code>
          <button className="link danger" disabled={busy} onClick={() => void run(api.clearExternalAi)}>
            Disconnect
          </button>
        </div>
      ) : (
        <form
          className="stack-form"
          onSubmit={(e) => {
            e.preventDefault();
            void run(() => api.saveExternalAi(url.trim(), key.trim()));
          }}
        >
          <input placeholder="http://192.168.1.10:8484" value={url} onChange={(e) => setUrl(e.target.value)} />
          <input type="password" autoComplete="off" placeholder="Its API key (amy-…)" value={key} onChange={(e) => setKey(e.target.value)} />
          <div>
            <button className="secondary" disabled={busy || !url.trim() || !key.trim()}>
              {busy ? "Checking…" : "Connect"}
            </button>
          </div>
        </form>
      )}
      {error && <p className="error small">{error}</p>}
    </section>
  );
}
