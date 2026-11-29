// Test harness for bill-pulse-card: serves the repo over HTTP, mimics the parts of Home
// Assistant the card depends on (ha-panel-lovelace, theme variables, hass) in Chromium.
import { createServer } from "node:http";
import { readFile } from "node:fs/promises";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const CARD_URL = "/custom_components/bill_pulse/www/bill-pulse-card.js";
const READY_TIMEOUT_MS = 5000;
const TYPES = { ".js": "text/javascript", ".mjs": "text/javascript", ".html": "text/html", ".json": "application/json" };

// "light" / "dark": Home Assistant's real default theme, frontend 20261028.4
// (src/resources/theme/color/{color,semantic,core}.globals.ts; light text colours resolve through
// --ha-color-neutral-05 / -40, primary through --ha-color-primary-40). "mockup-light" /
// "mockup-dark": the palette of the approved mockup (T_LIGHT / T_DARK), kept for comparison.
const HA_STATUS = { success: "#43a047", warning: "#ffa600", error: "#db4437", info: "#039be5" };
const MOCKUP_STATUS = { success: "#4caf50", warning: "#ff9800", error: "#db4437", info: "#039be5" };
export const THEMES = {
  light: { dark: false, page: "#fafafa", card: "#ffffff", surface: "#e5e5e5", text: "#141414", muted: "#5e5e5e", divider: "rgba(0, 0, 0, 0.12)", link: "#009ac7", ...HA_STATUS },
  dark: { dark: true, page: "#111111", card: "#1c1c1c", surface: "#282828", text: "#e1e1e1", muted: "#9b9b9b", divider: "rgba(225, 225, 225, 0.12)", link: "#009ac7", ...HA_STATUS },
  "mockup-light": { dark: false, page: "#fafafa", card: "#ffffff", surface: "#f5f5f5", text: "#212121", muted: "#6b6b6b", divider: "#e0e0e0", link: "#03a9f4", ...MOCKUP_STATUS },
  "mockup-dark": { dark: true, page: "#111111", card: "#1c1c1c", surface: "#242424", text: "#e1e1e1", muted: "#9b9b9b", divider: "#2f2f2f", link: "#03a9f4", ...MOCKUP_STATUS },
};

function themeVars(t) {
  return {
    "--primary-background-color": t.page,
    "--ha-card-background": t.card,
    "--card-background-color": t.card,
    "--secondary-background-color": t.surface,
    "--primary-text-color": t.text,
    "--secondary-text-color": t.muted,
    "--divider-color": t.divider,
    "--primary-color": t.link,
    "--success-color": t.success,
    "--warning-color": t.warning,
    "--error-color": t.error,
    "--info-color": t.info,
  };
}

const IMPORT_MAP = {
  imports: {
    lit: "/node_modules/lit/index.js",
    "lit/": "/node_modules/lit/",
    "@lit/reactive-element": "/node_modules/@lit/reactive-element/reactive-element.js",
    "@lit/reactive-element/": "/node_modules/@lit/reactive-element/",
    "lit-html": "/node_modules/lit-html/lit-html.js",
    "lit-html/": "/node_modules/lit-html/",
    "lit-element/": "/node_modules/lit-element/",
  },
};

const PAGE = `<!doctype html>
<html><head><meta charset="utf-8">
<script type="importmap">${JSON.stringify(IMPORT_MAP)}</script>
<script type="module">
  import { LitElement, html, css } from "lit";
  // What HA does: the card reads html/css from the prototype of the panel's parent class.
  LitElement.prototype.html = html;
  LitElement.prototype.css = css;
  // Minimal ha-card, styles copied from HA frontend 20261028.4 src/components/ha-card.ts
  // (--ha-border-radius-lg is not defined here, so its fallback is 12px).
  customElements.define("ha-card", class extends LitElement {
    static styles = css\`
      :host {
        background: var(--ha-card-background, var(--card-background-color, white));
        box-shadow: var(--ha-card-box-shadow, none);
        box-sizing: border-box;
        border-radius: var(--ha-card-border-radius, var(--ha-border-radius-lg, 12px));
        border-width: var(--ha-card-border-width, 1px);
        border-style: solid;
        border-color: var(--ha-card-border-color, var(--divider-color, #e0e0e0));
        color: var(--primary-text-color);
        display: block;
        position: relative;
      }
    \`;
    render() {
      return html\`<slot></slot>\`;
    }
  });
  window.__definePanel = () => {
    if (!customElements.get("ha-panel-lovelace")) {
      customElements.define("ha-panel-lovelace", class extends LitElement {});
    }
  };
  if (!location.search.includes("late")) window.__definePanel();
</script>
<script type="module" src="${CARD_URL}"></script>
</head><body style="margin:0"></body></html>`;

function startServer() {
  const server = createServer(async (req, res) => {
    const url = new URL(req.url, "http://x");
    if (url.pathname === "/__harness.html") {
      res.writeHead(200, { "content-type": "text/html" }).end(PAGE);
      return;
    }
    const file = path.join(ROOT, decodeURIComponent(url.pathname));
    if (!file.startsWith(ROOT + path.sep)) {
      res.writeHead(403).end();
      return;
    }
    try {
      const body = await readFile(file);
      res.writeHead(200, { "content-type": TYPES[path.extname(file)] ?? "application/octet-stream" }).end(body);
    } catch {
      res.writeHead(404).end();
    }
  });
  return new Promise((resolve) => server.listen(0, "127.0.0.1", () => resolve(server)));
}

/** Reads a fixture file (e.g. "home") into a states object; keys starting with "_" are ignored. */
export function loadFixture(name) {
  const data = JSON.parse(readFileSync(path.join(ROOT, "tests/card/fixtures", `${name}.json`), "utf8"));
  return Object.fromEntries(Object.entries(data).filter(([k]) => !k.startsWith("_")));
}

function buildHass(states, entities, dark) {
  const list =
    entities ??
    Object.keys(states).map((entity_id) => ({ entity_id, platform: "bill_pulse", translation_key: "summary", hidden: false }));
  return {
    states,
    entities: Object.fromEntries(list.map((e) => [e.entity_id, e])),
    themes: { darkMode: dark },
    config: { time_zone: "Europe/Rome" },
    locale: { language: "it" },
  };
}

/**
 * Opens the card in Chromium. Returns { page, card, logs, close }: `card` is a JSHandle of the
 * <bill-pulse-card> element (config and hass already set and rendered), `logs` the console
 * messages so far. Options: theme "light" | "dark" (HA defaults) | "mockup-light" | "mockup-dark", width (px), timezoneId, entities (hass.entities
 * list of { entity_id, platform, translation_key, hidden }; default derived from states, all bill_pulse summaries), late (load the card script before ha-panel-lovelace exists).
 */
export async function openCard(
  config,
  states,
  { theme = "light", width = 480, timezoneId = "Europe/Rome", entities = null, late = false } = {},
) {
  const server = await startServer();
  const browser = await chromium.launch();
  const close = async () => {
    await browser.close();
    await new Promise((r) => server.close(r));
  };
  try {
    const context = await browser.newContext({ timezoneId, locale: "it-IT", viewport: { width: Math.max(width, 320) + 40, height: 900 } });
    const page = await context.newPage();
    const logs = [];
    const errors = [];
    page.on("console", (m) => logs.push(m.text()));
    page.on("pageerror", (e) => errors.push(String(e)));
    await page.goto(`http://127.0.0.1:${server.address().port}/__harness.html${late ? "?late" : ""}`);

    const t = THEMES[theme];
    if (!t) throw new Error(`unknown theme ${theme}`);
    await page.evaluate(
      ({ vars, page: bg }) => {
        for (const [k, v] of Object.entries(vars)) document.documentElement.style.setProperty(k, v);
        document.body.style.background = bg;
      },
      { vars: themeVars(t), page: t.page },
    );

    if (late) {
      await page.waitForTimeout(100);
      const early = await page.evaluate(() => !!customElements.get("bill-pulse-card"));
      if (early) throw new Error("late mode: card registered before ha-panel-lovelace was defined");
      await page.evaluate(() => window.__definePanel());
    }

    const ready = await page.evaluate(
      (ms) =>
        Promise.race([
          customElements.whenDefined("bill-pulse-card").then(() => "ready"),
          new Promise((r) => setTimeout(() => r("timeout"), ms)),
        ]),
      READY_TIMEOUT_MS,
    );
    if (ready !== "ready") {
      throw new Error(`bill-pulse-card was not defined in ${READY_TIMEOUT_MS} ms. Page errors: ${errors.join("; ") || "none"}`);
    }

    const hass = buildHass(states, entities, t.dark);
    const card = await page.evaluateHandle(
      async ({ config, hass, width }) => {
        const el = document.createElement("bill-pulse-card");
        el.style.display = "block";
        el.style.width = `${width}px`;
        el.setConfig(config);
        el.hass = hass;
        document.body.appendChild(el);
        await el.updateComplete;
        return el;
      },
      { config, hass, width },
    );
    return { page, card, logs, close };
  } catch (e) {
    await close();
    throw e;
  }
}

/** Assigns a new hass object (shallow merge of `patch` over the current one) and awaits the render. */
export async function setHass(card, patch) {
  await card.evaluate(async (el, patch) => {
    el.hass = { ...el.hass, ...patch };
    await el.updateComplete;
  }, patch);
}

/**
 * WCAG contrast of every text element (direct non-empty text node) and SVG icon in the card's
 * shadow DOM against its effective background. Returns [{ text, ratio, kind: "text" | "graphic", size, weight }]
 * (size = computed font-size in px, weight = computed font-weight; informational, for per-element thresholds).
 * `fills`: selectors of graphics drawn with background-color (e.g. bar fills); each match is reported
 * as kind "graphic" with the lower ratio of its colour against its parent's background (the track)
 * and against the background around that parent.
 */
export async function contrastReport(page, { fills = [] } = {}) {
  return page.evaluate((fills) => {
    const ctx = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
    ctx.canvas.width = ctx.canvas.height = 1;
    // Paint the CSS colour on a 1x1 canvas: always yields sRGB, even for color-mix() or other spaces.
    const rgba = (css) => {
      ctx.clearRect(0, 0, 1, 1);
      ctx.fillStyle = "#000";
      ctx.fillStyle = css;
      ctx.fillRect(0, 0, 1, 1);
      const [r, g, b, a] = ctx.getImageData(0, 0, 1, 1).data;
      return { r, g, b, a: a / 255 };
    };
    const over = (top, base) => ({
      r: top.r * top.a + base.r * (1 - top.a),
      g: top.g * top.a + base.g * (1 - top.a),
      b: top.b * top.a + base.b * (1 - top.a),
      a: 1,
    });
    const parentOf = (n) => n.parentNode instanceof ShadowRoot ? n.parentNode.host : n.parentNode;
    const background = (el) => {
      const layers = [];
      for (let n = el; n && n.nodeType === 1; n = parentOf(n)) {
        const c = rgba(getComputedStyle(n).backgroundColor);
        if (c.a > 0) layers.push(c);
        if (c.a === 1) break;
      }
      let base = rgba(getComputedStyle(document.body).backgroundColor);
      if (base.a === 0) base = { r: 255, g: 255, b: 255, a: 1 };
      if (layers.length && layers[layers.length - 1].a === 1) base = layers.pop();
      return layers.reduceRight((acc, l) => over(l, acc), base);
    };
    // Effective opacity (element and ancestors, across shadow roots) and visibility.
    const opacityOf = (el) => {
      let o = 1;
      for (let n = el; n && n.nodeType === 1; n = parentOf(n)) o *= Number(getComputedStyle(n).opacity);
      return o;
    };
    const hidden = (el) => {
      const st = getComputedStyle(el);
      if (st.visibility !== "visible") return true;
      for (let n = el; n && n.nodeType === 1; n = parentOf(n)) {
        if (getComputedStyle(n).display === "none") return true;
      }
      const r = el.getBoundingClientRect();
      return r.width === 0 || r.height === 0;
    };
    const lum = ({ r, g, b }) => {
      const f = (v) => ((v /= 255) <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
      return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
    };
    const ratio = (fg, bg) => {
      const [a, b] = [lum(fg), lum(bg)].sort((x, y) => y - x);
      return (a + 0.05) / (b + 0.05);
    };
    const elements = (root) => {
      const out = [];
      for (const el of root.querySelectorAll("*")) {
        out.push(el);
        if (el.shadowRoot) out.push(...elements(el.shadowRoot));
      }
      return out;
    };
    const card = document.querySelector("bill-pulse-card");
    const report = [];
    for (const el of elements(card.shadowRoot)) {
      const style = getComputedStyle(el);
      const own = [...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent.trim()).join(" ").trim();
      const isSvg = el.localName === "svg";
      if ((!own && !isSvg) || hidden(el)) continue;
      const color = rgba(style.color);
      color.a *= opacityOf(el);
      const fg = over(color, background(el));
      report.push({
        text: isSvg ? el.getAttribute("aria-label") || "svg" : own,
        ratio: Math.round(ratio(fg, background(el)) * 100) / 100,
        kind: isSvg ? "graphic" : "text",
        size: parseFloat(style.fontSize),
        weight: Number(style.fontWeight),
      });
    }
    for (const sel of fills) {
      for (const el of card.shadowRoot.querySelectorAll(sel)) {
        if (hidden(el)) continue;
        const track = parentOf(el);
        const color = rgba(getComputedStyle(el).backgroundColor);
        color.a *= opacityOf(el);
        const ratios = [background(track), background(parentOf(track))].map((bg) => ratio(over(color, bg), bg));
        report.push({ text: sel, ratio: Math.round(Math.min(...ratios) * 100) / 100, kind: "graphic", size: 0, weight: 0 });
      }
    }
    return report;
  }, fills);
}
