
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
  } catch {}
}

export const getPref = (name: string) => storageGet(`amy.hub.${name}`);
export const setPref = (name: string, value: string) => storageSet(`amy.hub.${name}`, value);

export class AuthError extends Error {}

export type Role = "admin" | "member";

/** A person: their suite role (the default everywhere), per-app overrides (AMY-156), and, for yourself, the apps you can administer. */
export type User = {
  id: string;
  username: string;
  role: Role;
  created_at?: number;
  app_roles?: Record<string, Role>;
  admin_in?: AccountApp[];
};

/** An app that signs people in with their hub account, where a per-app role means something. */
export type AccountApp = { id: string; name: string };

/** One change to a person or service account: who made it, and what changed. */
export type AuditEvent = { at: number; by: string; target: string; name: string; kind: string; detail: string };

export class Api {
  private async request<T>(path: string, init: RequestInit = {}): Promise<T> {
    const resp = await fetch(path, {
      ...init,
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "x-amy-hub": "1", ...init.headers },
    });
    if (resp.status === 401) throw new AuthError("Your session ended. Sign in again.");
    if (!resp.ok) {
      let detail = await resp.text();
      try {
        detail = JSON.parse(detail).detail ?? detail;
      } catch {}
      throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
    }
    return (resp.status === 204 ? undefined : await resp.json()) as T;
  }

  authStatus = () =>
    this.request<{ setup_required: boolean; user: User | null; home?: HomePorts | null }>("/api/auth/status");
  signupSettings = () => this.request<SignupSettings>("/api/signup");
  setSignupMode = (mode: SignupMode) =>
    this.request<SignupSettings>("/api/signup", { method: "PUT", body: JSON.stringify({ mode }) });
  createInvite = (role: string, days: number, note: string, appRoles: Record<string, Role> = {}, email = "") =>
    this.request<{ invite: Invite; code: string; home: HomePorts | null; emailed?: boolean; email_reason?: string }>("/api/signup/invites", {
      method: "POST",
      body: JSON.stringify({ role, days, note, app_roles: appRoles, email }),
    });
  deleteInvite = (id: string) => this.request<void>(`/api/signup/invites/${id}`, { method: "DELETE" });
  setup = (apiKey: string, username: string, password: string) =>
    this.request<{ user: User }>("/api/auth/setup", { method: "POST", body: JSON.stringify({ api_key: apiKey, username, password }) });
  login = (username: string, password: string) =>
    this.request<{ user: User }>("/api/auth/login", { method: "POST", body: JSON.stringify({ username, password }) });
  logout = () => this.request<unknown>("/api/auth/logout", { method: "POST" });
  changePassword = (current: string, next: string) =>
    this.request<unknown>("/api/auth/password", { method: "PUT", body: JSON.stringify({ current, new: next }) });
  users = () => this.request<User[]>("/api/users");
  createUser = (username: string, password: string, role: string, appRoles: Record<string, Role> = {}) =>
    this.request<User>("/api/users", { method: "POST", body: JSON.stringify({ username, password, role, app_roles: appRoles }) });
  userApps = () => this.request<{ apps: AccountApp[] }>("/api/users/apps");
  userHistory = (id: string) => this.request<{ events: AuditEvent[] }>(`/api/users/${id}/history`);
  accountChanges = () => this.request<{ events: AuditEvent[] }>("/api/users/changes?limit=30");
  serviceAccountHistory = (id: string) => this.request<{ events: AuditEvent[] }>(`/api/service-accounts/${id}/history`);
  updateUser = (id: string, patch: { username?: string; role?: string; password?: string; app_roles?: Record<string, Role> }) =>
    this.request<User>(`/api/users/${id}`, { method: "PATCH", body: JSON.stringify(patch) });
  deleteUser = (id: string, handTo = "") =>
    this.request<void>(`/api/users/${id}${handTo ? `?hand_to=${encodeURIComponent(handTo)}` : ""}`, { method: "DELETE" });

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
  customization = (id: string) => this.request<Customization>(`/api/apps/${id}/customize`);
  customize = (id: string, body: { features?: Record<string, boolean>; own_frontend?: boolean }) =>
    this.request<Customization>(`/api/apps/${id}/customize`, { method: "PUT", body: JSON.stringify(body) });
  settings = () => this.request<HubSettings>("/api/settings");
  gateway = () => this.request<GatewayStatus>("/api/gateway");
  saveGateway = (body: { enabled: boolean; lan_names: string[]; tailscale_name: string }) =>
    this.request<GatewayStatus>("/api/gateway", { method: "PUT", body: JSON.stringify(body) });
  restartGateway = () => this.request<GatewayStatus>("/api/gateway/restart", { method: "POST" });
  linkedServices = () => this.request<{ services: LinkedService[] }>("/api/linked-services");
  linkService = (id: string, body: { values: Record<string, string>; apps: string[] | null }) =>
    this.request<{ services: LinkedService[]; restarted: string[] }>(`/api/linked-services/${id}`, { method: "PUT", body: JSON.stringify(body) });
  unlinkService = (id: string) =>
    this.request<{ services: LinkedService[]; restarted: string[] }>(`/api/linked-services/${id}`, { method: "DELETE" });
  testService = (id: string, values: Record<string, string>) =>
    this.request<{ ok: boolean; message: string }>(`/api/linked-services/${id}/test`, { method: "POST", body: JSON.stringify({ values }) });
  backups = () => this.request<BackupStatus>("/api/backups");
  saveBackups = (body: { enabled: boolean; hour: number; keep: number }) =>
    this.request<BackupStatus>("/api/backups", { method: "PUT", body: JSON.stringify(body) });
  backUpNow = () => this.request<BackupStatus>("/api/backups/run", { method: "POST" });
  restoreBackup = (setId: string, appId: string) =>
    this.request<{ ok: boolean; restart_hub?: boolean }>(`/api/backups/${setId}/restore/${appId}`, { method: "POST" });
  saveGitHubCopy = (body: { enabled: boolean; repo: string; apps: string[]; token?: string }) =>
    this.request<BackupStatus>("/api/backups/github", { method: "PUT", body: JSON.stringify(body) });
  copyToGitHub = () => this.request<BackupStatus>("/api/backups/github/run", { method: "POST" });
  deleteBackup = (setId: string) => this.request<void>(`/api/backups/${setId}`, { method: "DELETE" });
  appearanceChoices = () => this.request<AppearanceChoices>("/api/appearance/choices");
  ownTheme = () => this.request<OwnTheme>("/api/account/theme");
  saveOwnTheme = (theme: Partial<ThemeChoice>) =>
    this.request<OwnTheme>("/api/account/theme", { method: "PUT", body: JSON.stringify(theme) });
  appearance = () => this.request<SuiteAppearance>("/api/settings/appearance");
  saveAppearance = (body: { default?: ThemeChoice; name?: string; clear_name?: boolean; css?: Record<string, string> }) =>
    this.request<SuiteAppearance>("/api/settings/appearance", { method: "PUT", body: JSON.stringify(body) });
  /** The file itself is the body; the hub checks it's a PNG, JPEG, WebP or SVG. */
  uploadLogo = (file: File) =>
    this.request<SuiteAppearance>("/api/settings/appearance/logo", { method: "PUT", body: file, headers: { "Content-Type": "application/octet-stream" } });
  deleteLogo = () => this.request<SuiteAppearance>("/api/settings/appearance/logo", { method: "DELETE" });
  saveGithubToken = (token: string) =>
    this.request<HubSettings>("/api/settings/github", { method: "PUT", body: JSON.stringify({ token }) });
  clearGithubToken = () => this.request<HubSettings>("/api/settings/github", { method: "DELETE" });
  saveExternalAi = (url: string, key: string) =>
    this.request<HubSettings>("/api/settings/ai", { method: "PUT", body: JSON.stringify({ url, key }) });
  clearExternalAi = () => this.request<HubSettings>("/api/settings/ai", { method: "DELETE" });

  serviceAccounts = () => this.request<ServiceAccountsResponse>("/api/service-accounts");
  dismissScopeChanges = () => this.request<void>("/api/service-accounts/scope-changes/dismiss", { method: "POST" });
  createServiceAccount = (body: { name: string; description: string; apps: Grants }) =>
    this.request<{ key: string; account: ServiceAccount }>("/api/service-accounts", { method: "POST", body: JSON.stringify(body) });
  updateServiceAccount = (id: string, body: { description?: string; apps?: Grants }) =>
    this.request<ServiceAccount>(`/api/service-accounts/${id}`, { method: "PUT", body: JSON.stringify(body) });
  rotateServiceAccount = (id: string) => this.request<{ key: string }>(`/api/service-accounts/${id}/rotate`, { method: "POST" });
  syncServiceAccount = (id: string) => this.request<unknown>(`/api/service-accounts/${id}/sync`, { method: "POST" });
  deleteServiceAccount = (id: string) => this.request<void>(`/api/service-accounts/${id}`, { method: "DELETE" });
  setServiceAccountRequests = (enabled: boolean) =>
    this.request<unknown>("/api/settings/service-account-requests", { method: "PUT", body: JSON.stringify({ enabled }) });
  approveRequest = (id: string, apps?: Grants) =>
    this.request<ServiceAccount>(`/api/service-account-requests/${id}/approve`, { method: "POST", body: JSON.stringify({ apps }) });
  denyRequest = (id: string) => this.request<unknown>(`/api/service-account-requests/${id}/deny`, { method: "POST" });
}

/** Per app: what the account may do there (Tasks: {projects: ["AMY"], role: "editor"}); {} leaves it to the app. */
export type Grants = Record<string, Record<string, unknown>>;

/** Something a service account can be given in an app (its manifest's scopes, AMY-116). */
export type ScopeInfo = { id: string; label: string; description: string; write: boolean; admin?: boolean };

export type ServiceApp = { id: string; name: string; port: number | null; installed: boolean; supported: boolean; scopes?: ScopeInfo[]; items?: GrantItems | null };
export type GrantItems = { key: string; label: string; create_scope?: string | null };

export type SyncState = { ok: boolean; error: string | null; at: number; notes?: string[] };

export type ServiceAccount = {
  id: string;
  name: string;
  description: string;
  apps: (ServiceApp & { grants: Record<string, unknown>; sync: SyncState | null })[];
  created_by: string;
  created_at: number;
  source: "admin" | "request";
};

export type ServiceAccountRequest = {
  id: string;
  name: string;
  description: string;
  apps: (ServiceApp & { grants: Record<string, unknown> })[];
  client: string;
  created_at: number;
  status: "pending" | "approved" | "denied" | "expired";
  decided_by: string | null;
  decided_at: number | null;
};

export type ServiceAccountsResponse = {
  accounts: ServiceAccount[];
  requests: ServiceAccountRequest[];
  apps: ServiceApp[];
  requests_enabled: boolean;
  scope_changes: ScopeChange[];
};

export type ScopeChange = { at: number; account: string; name: string; app: string; app_name: string; given: string[]; withheld: string[] };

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
  installing: boolean;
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
  accounts?: boolean;
  settings: Record<string, string>;
  state: string;
  status: string;
  /** Why it isn't running (start error, out of memory, exit code). */
  stop_reason?: string | null;
  stopped_at?: string | null;
  job: Job | null;
  update_available: boolean;
  /** Its HTTPS port on the gateway, when the gateway is on. */
  gateway_port?: number | null;
  /** What the running app reports on its health check. */
  version?: string | null;
  installed_at: number;
  updated_at: number;
};

export type AppsResponse = {
  apps: InstalledApp[];
  pending: { id: string; job: Job }[];
  docker_error: string | null;
  updates_checked_at: number | null;
  services: { ai: { url: string; source: string } | null };
  /** The HTTPS gateway, when it's on: the hub's HTTPS port and the addresses with certificates. */
  gateway?: { hub_port: number; names: string[] } | null;
};

export type GatewayStatus = {
  enabled: boolean;
  lan_names: string[];
  tailscale_name: string;
  ports: Record<string, number>;
  state: string;
  error: string | null;
  warning: string | null;
  hub_reachable: boolean;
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

export type ThemeChoice = { mode: "dark" | "light" | "system"; accent: string; contrast: "normal" | "high"; font: "brand" | "system" };
export type AppearanceChoices = {
  modes: string[];
  accents: { id: string; label: string; dark: [string, string]; light: [string, string] }[];
  contrasts: string[];
  fonts: string[];
};
/** Your own picks (missing = follow the suite default) and the defaults. */
export type OwnTheme = { own: Partial<ThemeChoice>; default: ThemeChoice };
export type SuiteAppearance = {
  default: ThemeChoice;
  name: string | null;
  logo: boolean;
  logo_version: number;
  css: Record<string, string>;
};

export type BackupResult = { ok: boolean; error?: string; size?: number; version?: string };
export type BackupSet = {
  id: string;
  at: number;
  finished_at?: number;
  ok?: boolean;
  unfinished?: boolean;
  size: number;
  files: Record<string, number>;
  apps: Record<string, BackupResult>;
};
export type BackupStatus = {
  enabled: boolean;
  hour: number;
  keep: number;
  last_run?: number;
  folder: string;
  in_data_volume: boolean;
  free_bytes: number | null;
  running: { id: string; done: number; total: number; current: string } | null;
  backups: BackupSet[];
  github: {
    enabled: boolean;
    repo: string;
    apps: string[];
    token_set: boolean;
    last?: { ok: boolean; at: number; error?: string; changed?: boolean; files?: number; apps?: Record<string, string> } | null;
  };
};

/** Where Home is on this server (ADR-0017). */
export type HomePorts = { port: number; https_port?: number | null; gateway_port?: number | null; running?: boolean };
export type SignupMode = "off" | "invite" | "open";
export type Invite = {
  id: string;
  role: string;
  app_roles?: Record<string, Role>;
  note: string;
  created_by: string;
  created_at: number;
  expires_at: number;
  used_by: string | null;
  used_at: number | null;
  status: "open" | "used" | "expired";
};
export type SignupSettings = { mode: SignupMode; invites: Invite[]; home: HomePorts | null };

/** Home's address, as seen from this page. */
export function homeUrl(home: HomePorts): string {
  const host = window.location.hostname;
  if (window.location.protocol === "https:" && (home.gateway_port || home.https_port))
    return `https://${host}:${home.gateway_port || home.https_port}`;
  return `http://${host}:${home.port}`;
}

/** Hoster customization (AMY-87): parts of an app an admin can turn off, and its own frontend. */
export type Customization = {
  features: { id: string; label: string; description: string; default: boolean; on: boolean }[];
  own_frontend: boolean;
  frontend_location: string;
  frontend_kind: "folder" | "volume";
};

export type LinkedField = {
  id: string;
  label: string;
  secret: boolean;
  url: boolean;
  help: string;
  value: string;
  set: boolean;
  choices?: string[];
  placeholder?: string;
  required?: boolean;
};
export type LinkedService = {
  id: string;
  label: string;
  about: string;
  docs: string;
  linked: boolean;
  updated_at: number | null;
  all_apps: boolean;
  fields: LinkedField[];
  apps: { id: string; name: string; why: string; allowed: boolean }[];
};
