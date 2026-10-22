// Client for the hub API.

const KEY_STORAGE = "amy.hub.apiKey";

function storageGet(key: string): string {
  try {
    return localStorage.getItem(key) ?? "";
  } catch {
    return "";
  }
}

function storageSet(key: string, value: string): void {
  try {
    localStorage.setItem(key, value);
  } catch {
    // Storage unavailable (private mode); value lives only for this session.
  }
}

export const getApiKey = () => storageGet(KEY_STORAGE);
export const setApiKey = (key: string) => storageSet(KEY_STORAGE, key);
export const getPref = (name: string) => storageGet(`amy.hub.${name}`);
export const setPref = (name: string, value: string) => storageSet(`amy.hub.${name}`, value);

export class AuthError extends Error {}

export class Api {
  constructor(private key: string) {}

  private async request<T>(path: string, init: RequestInit = {}): Promise<T> {
    const resp = await fetch(path, {
      ...init,
      headers: { Authorization: `Bearer ${this.key}`, "Content-Type": "application/json", ...init.headers },
    });
    if (resp.status === 401) throw new AuthError("Invalid API key");
    if (!resp.ok) {
      let detail = await resp.text();
      try {
        detail = JSON.parse(detail).detail ?? detail;
      } catch {
        // not JSON
      }
      throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
    }
    return (resp.status === 204 ? undefined : await resp.json()) as T;
  }

  system = () => this.request<SystemInfo>("/api/system");
  catalog = (refresh = false) => this.request<CatalogResponse>(`/api/catalog${refresh ? "?refresh=true" : ""}`);
  apps = () => this.request<AppsResponse>("/api/apps");
  install = (body: { id: string; variant?: string; settings: Record<string, string>; host_port?: number }) =>
    this.request<{ job: Job }>("/api/apps", { method: "POST", body: JSON.stringify(body) });
  action = (id: string, action: "start" | "stop" | "restart" | "update") =>
    this.request<{ ok?: boolean; job?: Job }>(`/api/apps/${id}/${action}`, { method: "POST" });
  uninstall = (id: string, deleteData: boolean) =>
    this.request<{ notes: string[] }>(`/api/apps/${id}?delete_data=${deleteData}`, { method: "DELETE" });
  credentials = (id: string) => this.request<{ key: string; port: number }>(`/api/apps/${id}/credentials`);
  checkUpdates = () => this.request<{ updates: Record<string, { available: boolean | null; error: string | null }> }>("/api/apps/check-updates", { method: "POST" });
  logs = (id: string) => this.request<{ logs: string }>(`/api/apps/${id}/logs?tail=300`);
  settings = () => this.request<HubSettings>("/api/settings");
  saveGithubToken = (token: string) =>
    this.request<HubSettings>("/api/settings/github", { method: "PUT", body: JSON.stringify({ token }) });
  clearGithubToken = () => this.request<HubSettings>("/api/settings/github", { method: "DELETE" });
  saveExternalAi = (url: string, key: string) =>
    this.request<HubSettings>("/api/settings/ai", { method: "PUT", body: JSON.stringify({ url, key }) });
  clearExternalAi = () => this.request<HubSettings>("/api/settings/ai", { method: "DELETE" });
}

export type Variant = { id: string; name: string; tag: string; description: string; gpu: boolean };
export type Setting = { name: string; label: string; description: string; default: string; secret: boolean; required: boolean; variants: string[] };

export type Manifest = {
  id: string;
  name: string;
  description: string;
  image: string;
  variants: Variant[];
  port: number;
  settings: Setting[];
  provides: Record<string, unknown>;
  requires: Record<string, { optional: boolean }>;
  available: boolean;
};

export type CatalogApp = {
  manifest: Manifest;
  source: { kind: "github" | "local"; repo: string | null; url: string | null; private: boolean };
  installed: boolean;
  suggested_port: number;
  missing_services: string[];
};

export type CatalogResponse = {
  apps: CatalogApp[];
  problems: string[];
  stale: boolean;
  fetched_at: number;
  token_set: boolean;
};

export type Job = {
  action: "install" | "update";
  phase: string;
  completed: number;
  total: number;
  done: boolean;
  error: string | null;
  warning: string | null;
};

export type InstalledApp = {
  id: string;
  name: string;
  description: string;
  variant: string;
  variants: Variant[];
  image: string;
  host_port: number;
  gpu: boolean;
  provides: string[];
  requires: string[];
  has_key: boolean;
  settings: Record<string, string>;
  state: string;
  status: string;
  job: Job | null;
  update_available: boolean;
  installed_at: number;
  updated_at: number;
};

export type AppsResponse = {
  apps: InstalledApp[];
  pending: { id: string; job: Job }[];
  docker_error: string | null;
  updates_checked_at: number | null;
  services: { ai: { url: string; source: string } | null };
};

export type SystemInfo = {
  version: string;
  docker: { ok: boolean; version?: string; error?: string };
  gpu_mode: "runtime" | "device-request" | null;
  github: { org: string; topic: string };
  apps_dir: string | null;
};

export type HubSettings = {
  github: { token_set: boolean; source: "env" | "settings" | null; username: string | null; scopes: string[]; kind: string | null };
  external_ai: { url: string } | null;
  version: string;
};
