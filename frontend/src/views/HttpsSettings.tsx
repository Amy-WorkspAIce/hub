import { useEffect, useState } from "react";
import type { Api, GatewayStatus } from "../api";

/** Settings > HTTPS: the gateway that serves the hub and every app over HTTPS (AMY-12). */
export function HttpsSettings({ api, onError }: { api: Api; onError: (e: unknown) => void }) {
  const [status, setStatus] = useState<GatewayStatus | null>(null);
  const [lan, setLan] = useState("");
  const [ts, setTs] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    api
      .gateway()
      .then((s) => {
        setStatus(s);
        const here = window.location.hostname;
        setLan(s.lan_names.length ? s.lan_names.join(", ") : here.endsWith(".ts.net") ? "" : here);
        setTs(s.tailscale_name || (here.endsWith(".ts.net") ? here : ""));
      })
      .catch(onError);
  }, [api, onError]);

  async function save(enabled: boolean) {
    setBusy(true);
    setError("");
    try {
      setStatus(
        await api.saveGateway({
          enabled,
          lan_names: lan.split(/[\s,]+/).filter(Boolean),
          tailscale_name: ts.trim(),
        }),
      );
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  if (!status) return null;
  const on = status.enabled;
  const hubPort = status.ports.hub;
  const first = status.tailscale_name || status.lan_names[0];
  return (
    <section className="card setting">
      <div className="setting-head">
        <h2>HTTPS</h2>
        {on && <span className={`tag ${status.state === "running" ? "ok" : ""}`}>{status.state === "running" ? "On" : status.state}</span>}
      </div>
      <p className="muted small">
        Serves the Admin Dashboard and every app over HTTPS, each on its own port (the app's port + 1000, e.g. Tasks 8530 → 9530). Browsers
        only allow the microphone and notifications on secure pages. Apps don't change, and the plain-HTTP addresses keep working.
      </p>
      <form
        className="stack-form"
        onSubmit={(e) => {
          e.preventDefault();
          void save(true);
        }}
      >
        <label className="small">
          Addresses you open the suite by on your network (IP or name, comma-separated)
          <input placeholder="192.168.1.10, tower.local" value={lan} onChange={(e) => setLan(e.target.value)} />
        </label>
        <span className="muted small">
          These get certificates from the gateway's own certificate authority. Install it once on each device to trust them (below);
          until then browsers show a warning.
        </span>
        <label className="small">
          Tailscale name (optional)
          <input placeholder="tower.tail1234.ts.net" value={ts} onChange={(e) => setTs(e.target.value)} />
        </label>
        <span className="muted small">
          Gets a real certificate from Tailscale, trusted on every device in your tailnet with no setup. Needs Tailscale on this server
          (Unraid: the Tailscale plugin), and MagicDNS and HTTPS certificates turned on in the Tailscale admin console (DNS page). The
          name is on its Machines page.
        </span>
        {error && <p className="error small">{error}</p>}
        <div className="row-actions">
          <button className="primary" disabled={busy}>
            {busy ? "Starting…" : on ? "Save" : "Turn on HTTPS"}
          </button>
          {on && (
            <button type="button" className="link danger small" disabled={busy} onClick={() => void save(false)}>
              Turn off
            </button>
          )}
          {on && (
            <button type="button" className="link small" disabled={busy} onClick={() => void api.restartGateway().then(setStatus).catch(onError)}>
              Restart gateway
            </button>
          )}
        </div>
      </form>
      {status.error && <p className="error small">{status.error}</p>}
      {status.warning && <p className="notice small">{status.warning}</p>}
      {on && !status.hub_reachable && (
        <p className="notice small">The hub couldn't find its own container, so only the apps are on HTTPS (set AMY_HUB_CONTAINER).</p>
      )}
      {on && (
        <>
          <ul className="facts small">
            {hubPort && first && (
              <li>
                Admin Dashboard:{" "}
                <a href={`https://${first}:${hubPort}/`} target="_blank" rel="noreferrer">
                  https://{first}:{hubPort}
                </a>
              </li>
            )}
            {Object.entries(status.ports)
              .filter(([id]) => id !== "hub")
              .map(([id, port]) => (
                <li key={id}>
                  {id}: port {port}
                </li>
              ))}
          </ul>
          {status.lan_names.length > 0 && (
            <details className="small">
              <summary>Trust the local certificate on your devices</summary>
              <p>
                <a href="/api/gateway/ca.crt" download>
                  Download the certificate (amy-workspaice-ca.crt)
                </a>
                , then:
              </p>
              <ul>
                <li><strong>Windows:</strong> open it → Install Certificate → Local Machine → "Trusted Root Certification Authorities".</li>
                <li><strong>macOS:</strong> open it in Keychain Access (System), double-click it → Trust → "Always Trust".</li>
                <li><strong>iPhone/iPad:</strong> open it in Safari → Settings → Profile Downloaded → Install; then Settings → General → About → Certificate Trust Settings → turn it on.</li>
                <li><strong>Android:</strong> Settings → Security → Encryption &amp; credentials → Install a certificate → CA certificate.</li>
                <li><strong>Linux / Firefox:</strong> Firefox → Settings → Certificates → Import (trust for websites).</li>
              </ul>
              <p className="muted">It only vouches for this suite's addresses. Remove it from the same place if you stop using the suite.</p>
            </details>
          )}
        </>
      )}
    </section>
  );
}
