import { useCallback, useEffect, useState } from "react";
import type { Api, LinkedService } from "../api";
import { confirmDialog } from "@amy-workspaice/suite/dialog";

type Props = { api: Api; onError: (e: unknown) => void };

/** Settings > Linked services (AMY-252): outside services linked once for every app that uses them. */
export function LinkedServices({ api, onError }: Props) {
  const [services, setServices] = useState<LinkedService[] | null>(null);
  const [open, setOpen] = useState<string | null>(null);

  const load = useCallback(() => api.linkedServices().then((r) => setServices(r.services)).catch(onError), [api, onError]);
  useEffect(() => {
    void load();
  }, [load]);

  if (!services) return null;
  return (
    <section className="card setting">
      <h2>Linked services</h2>
      <p className="muted small">
        Services outside the suite, linked once here for every app that uses them. The apps get the address or key when they start, and
        may reach the address even when it's inside your network. Changing one restarts the apps that use it.
      </p>
      <ul className="linked-list">
        {services.map((s) => (
          <li key={s.id} className="linked-item">
            <div className="setting-head">
              <strong>{s.label}</strong>
              {s.linked ? <span className="tag ok">Linked</span> : <span className="tag">Not linked</span>}
              <span className="muted small">
                {s.apps.length ? `Used by ${s.apps.map((a) => a.name).join(", ")}` : "No installed app uses it"}
              </span>
              <button className="link small" onClick={() => setOpen(open === s.id ? null : s.id)}>
                {open === s.id ? "Close" : s.linked ? "Change" : "Link"}
              </button>
            </div>
            {open === s.id && (
              <LinkForm
                api={api}
                service={s}
                onError={onError}
                onSaved={(next) => {
                  setServices(next);
                  setOpen(null);
                }}
              />
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}

function LinkForm({
  api,
  service,
  onError,
  onSaved,
}: {
  api: Api;
  service: LinkedService;
  onError: (e: unknown) => void;
  onSaved: (services: LinkedService[]) => void;
}) {
  const [values, setValues] = useState<Record<string, string>>(() =>
    Object.fromEntries(service.fields.map((f) => [f.id, f.value || (f.choices?.length ? f.choices[0] : "")])),
  );
  const [allApps, setAllApps] = useState(service.all_apps);
  const [allowed, setAllowed] = useState<Set<string>>(() => new Set(service.apps.filter((a) => a.allowed).map((a) => a.id)));
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; message: string } | null>(null);
  const [error, setError] = useState("");

  async function test() {
    setBusy(true);
    setResult(null);
    try {
      setResult(await api.testService(service.id, values));
    } catch (e) {
      onError(e);
    } finally {
      setBusy(false);
    }
  }

  async function save() {
    setBusy(true);
    setError("");
    try {
      const r = await api.linkService(service.id, { values, apps: allApps ? null : [...allowed] });
      onSaved(r.services);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function unlink() {
    const names = service.apps.map((a) => a.name).join(", ");
    const ok = await confirmDialog({
      title: `Unlink ${service.label}?`,
      text: names ? `${names} will restart without it.` : "No installed app uses it yet.",
      ok: "Unlink",
      danger: true,
    });
    if (!ok) return;
    try {
      onSaved((await api.unlinkService(service.id)).services);
    } catch (e) {
      onError(e);
    }
  }

  return (
    <form
      className="stack-form"
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      <p className="muted small">
        {service.about}
        {service.docs && (
          <>
            {" "}
            <a href={service.docs} target="_blank" rel="noreferrer">
              More
            </a>
          </>
        )}
      </p>
      {service.fields.map((f) => (
        <label key={f.id} className="small">
          {f.label}
          {f.required === false && <span className="muted"> (optional)</span>}
          {f.choices && f.choices.length > 0 ? (
            <select value={values[f.id] || f.choices[0]} onChange={(e) => setValues({ ...values, [f.id]: e.target.value })}>
              {f.choices.map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
            </select>
          ) : (
            <input
              type={f.secret ? "password" : "text"}
              autoComplete="off"
              placeholder={f.secret && f.set ? "Saved. Leave empty to keep it." : f.placeholder || (f.url ? "http://192.168.1.10:2283" : "")}
              value={values[f.id] ?? ""}
              onChange={(e) => setValues({ ...values, [f.id]: e.target.value })}
            />
          )}
          {f.help && <span className="muted small">{f.help}</span>}
        </label>
      ))}
      {service.fields.some((f) => f.url) && (
        <p className="muted small">
          Don't use localhost: inside each app it means the app's own container, not your server. Use the address you'd open it at from
          another computer.
        </p>
      )}
      {service.apps.length > 0 && (
        <fieldset className="small">
          <legend>Which apps may use it</legend>
          <label className="check">
            <input type="checkbox" checked={allApps} onChange={(e) => setAllApps(e.target.checked)} /> Every app that uses it, now and
            later
          </label>
          {!allApps &&
            service.apps.map((a) => (
              <label key={a.id} className="check">
                <input
                  type="checkbox"
                  checked={allowed.has(a.id)}
                  onChange={(e) => {
                    const next = new Set(allowed);
                    if (e.target.checked) next.add(a.id);
                    else next.delete(a.id);
                    setAllowed(next);
                  }}
                />{" "}
                {a.name}
                {a.why && <span className="muted"> · {a.why}</span>}
              </label>
            ))}
        </fieldset>
      )}
      {result && <p className={`small ${result.ok ? "ok" : "error"}`}>{result.message}</p>}
      {error && <p className="error small">{error}</p>}
      <div className="row-actions">
        <button className="primary" disabled={busy}>
          {busy ? "Saving…" : service.linked ? "Save" : "Link"}
        </button>
        <button type="button" disabled={busy} onClick={() => void test()}>
          Test
        </button>
        {service.linked && (
          <button type="button" className="link danger small" disabled={busy} onClick={() => void unlink()}>
            Unlink
          </button>
        )}
      </div>
    </form>
  );
}
