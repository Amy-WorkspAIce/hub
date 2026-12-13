// Client for the hub API. Signed-in browsers use the session cookie the hub sets.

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

export const getPref = (name: string) => storageGet(`amy.hub.${name}`);
export const setPref = (name: string, value: string) => storageSet(`amy.hub.${name}`, value);

export class AuthError extends Error {}

export type User = { id: string; username: string; role: "admin" | "member"; created_at?: number };

export class Api {
  private async request<T>(path: string, init: RequestInit = {}): Promise<T> {
    const resp = await fetch(path, {
      ...init,
      credentials: "same-origin",
      // The hub only accepts cookie-signed changes that carry this header (cross-site pages can't add it).
      headers: { "Content-Type": "application/json", "x-amy-hub": "1", ...init.headers },
    });
    if (resp.status === 401) throw new AuthError("Your session ended. Sign in again.");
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

  authStatus = () => this.request<{ setup_required: boolean; user: User | null }>("/api/auth/status");
  setup = (apiKey: string, username: string, password: string) =>
    this.request<{ user: User }>("/api/auth/setup", { method: "POST", body: JSON.stringify({ api_key: apiKey, username, password }) });
  login = (username: string, password: string) =>
    this.request<{ user: User }>("/api/auth/login", { method: "POST", body: JSON.stringify({ username, password }) });
  logout = () => this.request<unknown>("/api/auth/logout", { method: "POST" });
  changePassword = (current: string, next: string) =>
    this.request<unknown>("/api/auth/password", { method: "PUT", body: JSON.stringify({ current, new: next }) });
  users = () => this.request<User[]>("/api/users");
  createUser = (username: string, password: string, role: string) =>
    this.request<User>("/api/users", { method: "POST", body: JSON.stringify({ username, password, role }) });
  updateUser = (id: string, patch: { role?: string; password?: string }) =>
    this.request<User>(`/api/users/${id}`, { method: "PATCH", body: JSON.stringify(patch) });
  deleteUser = (id: string) => this.request<void>(`/api/users/${id}`, { method: "DELETE" });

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
  /** What Open passes to an app: a one-time token naming you (apps with accounts) or its key. */
  signIn = (id: string) => this.request<{ identity?: string; key?: string; port: number }>(`/api/apps/${id}/sign-in`);
  checkUpdates = () => this.request<{ updates: Record<string, { available: boolean | null; error: string | null }> }>("/api/apps/check-updates", { method: "POST" });
  updateAll = () => this.request<{ queued: string[] }>("/api/apps/update-all", { method: "POST" });
  history = (id: string) => this.request<{ events: AppEvent[] }>(`/api/apps/${id}/history`);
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
  https_host_port?: number | null;
  gpu: boolean;
  provides: string[];
  requires: string[];
  has_key: boolean;
  accounts?: boolean; // Open signs you in with your own account
  settings: Record<string, string>;
  state: string;
  status: string;
  /** Why it isn't running (start error, out of memory, exit code). */
  stop_reason?: string | null;
  stopped_at?: string | null;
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

/** Something that happened to an app: it stopped, went missing, was repaired... */
export type AppEvent = { at: number; app: string; kind: string; detail: string };
