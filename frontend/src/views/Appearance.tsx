import { useEffect, useState } from "react";
import type { Api, AppearanceChoices, InstalledApp, SuiteAppearance, ThemeChoice } from "../api";
import { loadSuiteTheme } from "@amy-workspaice/suite/theme";

type Key = keyof ThemeChoice;
const MODE_LABELS: Record<string, string> = { dark: "Dark", light: "Light", system: "Match system" };
const CONTRAST_LABELS: Record<string, string> = { normal: "Normal", high: "High" };
const FONT_LABELS: Record<string, string> = { brand: "Amy-WorkspAIce", system: "Your device's font" };

/** Mode, color scheme, contrast and font. With `defaults`, each row also offers "Suite default"
 * (the value is then left out, so it follows whatever the admins set). */
export function ThemePicker({
  value,
  defaults,
  choices,
  onChange,
}: {
  value: Partial<ThemeChoice>;
  defaults?: ThemeChoice;
  choices: AppearanceChoices;
  onChange: (next: Partial<ThemeChoice>) => void;
}) {
  const set = (key: Key, v: string | undefined) => {
    const next = { ...value } as Record<string, string | undefined>;
    if (v === undefined) delete next[key];
    else next[key] = v;
    onChange(next as Partial<ThemeChoice>);
  };
  const row = (key: Key, label: string, options: string[], labels: Record<string, string>) => (
    <div className="theme-row">
      <span className="label-text">{label}</span>
      <div className="segmented" role="radiogroup" aria-label={label}>
        {defaults && (
          <button role="radio" aria-checked={value[key] === undefined} className={value[key] === undefined ? "active" : ""} onClick={() => set(key, undefined)} title={`Follow the suite: ${labels[defaults[key]] ?? defaults[key]}`}>
            Suite default
          </button>
        )}
        {options.map((o) => (
          <button key={o} role="radio" aria-checked={value[key] === o} className={value[key] === o ? "active" : ""} onClick={() => set(key, o)}>
            {labels[o] ?? o}
          </button>
        ))}
      </div>
    </div>
  );
  const accent = value.accent;
  return (
    <div className="theme-picker">
      {row("mode", "Mode", choices.modes, MODE_LABELS)}
      <div className="theme-row">
        <span className="label-text">Colors</span>
        <div className="swatches" role="radiogroup" aria-label="Colors">
          {defaults && (
            <button role="radio" aria-checked={accent === undefined} className={`swatch ${accent === undefined ? "active" : ""}`} onClick={() => set("accent", undefined)}>
              <span className="swatch-name">Suite default</span>
            </button>
          )}
          {choices.accents.map((a) => (
            <button key={a.id} role="radio" aria-checked={accent === a.id} className={`swatch ${accent === a.id ? "active" : ""}`} onClick={() => set("accent", a.id)}>
              <span className="swatch-dots" aria-hidden>
                <i style={{ background: a.dark[0] }} />
                <i style={{ background: a.dark[1] }} />
                <i style={{ background: a.light[0] }} />
                <i style={{ background: a.light[1] }} />
              </span>
              <span className="swatch-name">{a.label}</span>
            </button>
          ))}
        </div>
      </div>
      {row("contrast", "Contrast", choices.contrasts, CONTRAST_LABELS)}
      {row("font", "Font", choices.fonts, FONT_LABELS)}
    </div>
  );
}

/** Your own theme, on the account page. It applies here at once and in every app the next time
 * you switch to it. */
export function OwnTheme({ api, onError }: { api: Api; onError: (e: unknown) => void }) {
  const [choices, setChoices] = useState<AppearanceChoices | null>(null);
  const [own, setOwn] = useState<Partial<ThemeChoice> | null>(null);
  const [defaults, setDefaults] = useState<ThemeChoice | null>(null);

  useEffect(() => {
    api.appearanceChoices().then(setChoices).catch(onError);
    api
      .ownTheme()
      .then((t) => {
        setOwn(t.own);
        setDefaults(t.default);
      })
      .catch(onError);
  }, [api, onError]);

  if (!choices || !own || !defaults) return <p className="muted small">Loading…</p>;
  return (
    <>
      <p className="muted small">Every app follows this. Apps pick up a change the next time you switch back to them.</p>
      <ThemePicker
        value={own}
        defaults={defaults}
        choices={choices}
        onChange={async (next) => {
          setOwn(next);
          try {
            await api.saveOwnTheme(next);
            await loadSuiteTheme("hub");
          } catch (e) {
            onError(e);
          }
        }}
      />
    </>
  );
}

/** The suite's look (admins): defaults, name, logo, custom CSS. */
export function SuiteAppearanceSettings({ api, onError }: { api: Api; onError: (e: unknown) => void }) {
  const [choices, setChoices] = useState<AppearanceChoices | null>(null);
  const [s, setS] = useState<SuiteAppearance | null>(null);
  const [apps, setApps] = useState<InstalledApp[]>([]);
  const [name, setName] = useState("");
  const [cssApp, setCssApp] = useState("*");
  const [css, setCss] = useState("");
  const [saved, setSaved] = useState("");

  useEffect(() => {
    api.appearanceChoices().then(setChoices).catch(onError);
    api
      .appearance()
      .then((a) => {
        setS(a);
        setName(a.name ?? "");
        setCss(a.css["*"] ?? "");
      })
      .catch(onError);
    api
      .apps()
      .then((r) => setApps(r.apps))
      .catch(() => undefined);
  }, [api, onError]);

  if (!choices || !s) return null;

  const save = async (body: Parameters<Api["saveAppearance"]>[0], note: string) => {
    try {
      setS(await api.saveAppearance(body));
      await loadSuiteTheme("hub");
      setSaved(note);
    } catch (e) {
      onError(e);
    }
  };

  return (
    <section className="card setting">
      <h2>Appearance</h2>
      <p className="muted small">
        The suite's look for everyone. People can still pick their own mode, colors, contrast and font in their account;
        what they leave on "Suite default" follows these.
      </p>
      <ThemePicker value={s.default} choices={choices} onChange={(next) => void save({ default: next as ThemeChoice }, "Defaults saved.")} />

      <h3>Name and logo</h3>
      <p className="muted small">Shown at the top of the Admin Dashboard and every app instead of the Amy-WorkspAIce logo.</p>
      <div className="token-row">
        <input value={name} maxLength={40} placeholder="Amy-WorkspAIce" onChange={(e) => setName(e.target.value)} aria-label="Suite name" />
        <button className="secondary" disabled={name === (s.name ?? "")} onClick={() => void save(name.trim() ? { name } : { clear_name: true }, "Name saved.")}>
          Save name
        </button>
      </div>
      <div className="token-row">
        <label className="button secondary file-button">
          {s.logo ? "Replace logo" : "Upload logo"}
          <input
            type="file"
            hidden
            accept="image/png,image/jpeg,image/webp,image/svg+xml"
            onChange={async (e) => {
              const file = e.target.files?.[0];
              e.target.value = "";
              if (!file) return;
              try {
                setS(await api.uploadLogo(file));
                await loadSuiteTheme("hub");
                setSaved("Logo saved.");
              } catch (err) {
                onError(err);
              }
            }}
          />
        </label>
        {s.logo && (
          <button
            className="link danger"
            onClick={async () => {
              try {
                setS(await api.deleteLogo());
                await loadSuiteTheme("hub");
                setSaved("Logo removed.");
              } catch (err) {
                onError(err);
              }
            }}
          >
            Remove logo
          </button>
        )}
        <span className="muted small">PNG, JPEG, WebP or SVG, up to 1 MB. About 180 × 28 shows best.</span>
      </div>

      <h3>Custom CSS</h3>
      <p className="muted small">
        Added after each app's own styles, so it can change anything. The design tokens (<code>--magenta</code>, <code>--night-000</code>, <code>--font-sans</code>…) are the
        safest things to change; class names can change between versions.
      </p>
      <div className="token-row">
        <select
          value={cssApp}
          aria-label="Which app"
          onChange={(e) => {
            setCssApp(e.target.value);
            setCss(s.css[e.target.value] ?? "");
          }}
        >
          <option value="*">Every app (and the Admin Dashboard)</option>
          <option value="hub">Admin Dashboard only</option>
          {apps.map((a) => (
            <option key={a.id} value={a.id}>
              {a.name} only
            </option>
          ))}
        </select>
      </div>
      <textarea className="code-input" rows={8} spellCheck={false} value={css} placeholder=":root { --font-sans: Georgia, serif; }" onChange={(e) => setCss(e.target.value)} />
      <div>
        <button className="secondary" disabled={css === (s.css[cssApp] ?? "")} onClick={() => void save({ css: { ...s.css, [cssApp]: css } }, "Custom CSS saved.")}>
          Save CSS
        </button>
      </div>
      {saved && <p className="ok small">{saved}</p>}
    </section>
  );
}
