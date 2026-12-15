import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { contrastReport, loadFixture, openCard } from "./harness.mjs";

const CARD_FILE = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../custom_components/bill_pulse/www/bill-pulse-card.js");
const LUCE = "sensor.home_luce_riepilogo";

// Explicit entities so the Home Assistant-unavailable row (no contract attributes) is shown too.
const all = () => ({ ...loadFixture("home"), ...loadFixture("edge") });

async function withCard(config, states, opts, fn) {
  const ctx = await openCard(config, states, opts);
  try {
    return await fn(ctx);
  } finally {
    await ctx.close();
  }
}

/** Opens the button row whose text contains `match` (closing any other) and waits for the render. */
const openRow = (card, match) =>
  card.evaluate(async (el, match) => {
    const btn = [...el.shadowRoot.querySelectorAll("button.row")].find((b) => b.textContent.includes(match));
    if (!btn) throw new Error(`no row with ${match}`);
    if (btn.getAttribute("aria-expanded") !== "true") btn.click();
    await el.updateComplete;
  }, match);

// One normal row of each utility open in turn; "Luce 2" has the error block in ULTIMO AGGIORNAMENTO.
const OPEN_TARGETS = [
  ["Luce", "7,2 kWh"],
  ["Gas", "12,21"],
  ["Luce 2", "6,1 kWh"],
];

// light / dark = Home Assistant default themes; mockup-* = the approved mockup palette.
for (const theme of ["light", "dark", "mockup-light", "mockup-dark"]) {
  test(`contrast gate (${theme}): text >= 4.5:1, graphics >= 3:1 with each utility open`, async () => {
    await withCard({ show_closed: true, entities: Object.keys(all()) }, all(), { theme }, async ({ page, card }) => {
      for (const [label, match] of OPEN_TARGETS) {
        await openRow(card, match);
        const report = await contrastReport(page);
        const texts = report.map((r) => r.text);
        // the gate must actually see these elements
        for (const expected of ["Da pagare · 3 dic", "Pagata", "Chiusa", "Dettagli entità", "Accesso scaduto: dati non aggiornati", "ULTIMO AGGIORNAMENTO", "RATA MENSILE", "Non disponibile"]) {
          assert.ok(texts.includes(expected), `${theme}/${label}: ${expected} missing from report`);
        }
        if (label === "Luce 2") assert.ok(texts.includes("Non disponibili · ultimo dato 11 nov"), `${theme}: error update line missing`);
        assert.ok(report.filter((r) => r.kind === "graphic").length >= 10, `${theme}/${label}: too few graphics`);
        for (const r of report) {
          const min = r.kind === "text" ? 4.5 : 3;
          assert.ok(r.ratio >= min, `${theme}/${label}: "${r.text}" (${r.kind}, ${r.size}px/${r.weight}) ratio ${r.ratio} < ${min}`);
          if (r.kind === "text") assert.ok(r.size > 0 && r.weight > 0, `size/weight reported for ${r.text}`);
        }
      }
    });
  });
}

for (const theme of ["light", "dark", "mockup-light", "mockup-dark"]) {
  test(`contrast gate (${theme}): scheduled direct debit pill and tile`, async () => {
    const states = all();
    const at = states[LUCE].attributes;
    states[LUCE] = { ...states[LUCE], attributes: { ...at, last_bill: { ...at.last_bill, status: "scheduled" } } };
    await withCard({ entities: [LUCE] }, states, { theme }, async ({ page, card }) => {
      const check = (report, expected, where) => {
        for (const text of expected) {
          const found = report.filter((r) => r.text === text);
          assert.ok(found.length, `${theme}/${where}: ${text} missing from report`);
          for (const r of found) assert.ok(r.ratio >= 4.5, `${theme}/${where}: "${text}" ratio ${r.ratio} < 4.5`);
        }
      };
      check(await contrastReport(page), ["In addebito · 3 dic"], "closed row");
      await openRow(card, "7,2 kWh");
      check(await contrastReport(page), ["In addebito · 3 dic", "ADDEBITO", "3 dic"], "open row");
    });
  });
}

for (const theme of ["light", "dark", "mockup-light", "mockup-dark"]) {
  test(`contrast gate (${theme}): time bands text >= 4.5:1, bar fills >= 3:1`, async () => {
    await withCard({}, loadFixture("bands"), { theme }, async ({ page, card }) => {
      await openRow(card, "kWh");
      const report = await contrastReport(page, { fills: [".band-fill"] });
      const texts = report.map((r) => r.text);
      for (const expected of ["FASCE · OTTOBRE 2026", "F1", "F2", "F3", "104,12 kWh", "42%", "27%"]) {
        assert.ok(texts.includes(expected), `${theme}: ${expected} missing from report`);
      }
      assert.equal(report.filter((r) => r.text === ".band-fill").length, 3, `${theme}: bar fills missing from report`);
      for (const r of report) {
        const min = r.kind === "text" ? 4.5 : 3;
        assert.ok(r.ratio >= min, `${theme}: "${r.text}" (${r.kind}) ratio ${r.ratio} < ${min}`);
      }
    });
  });
}

for (const theme of ["light", "dark", "mockup-light", "mockup-dark"]) {
  test(`contrast gate (${theme}): internet rows, router icon >= 3:1, internet tone as text >= 4.5:1`, async () => {
    await withCard({}, loadFixture("internet"), { theme }, async ({ page, card }) => {
      // Internet open: its tile sits on the open-row surface; the others on the card background.
      await openRow(card, "Prossima fattura");
      // No text uses the internet tone today: a probe in each tile checks it would still pass as text.
      await card.evaluate((el) => {
        for (const tile of el.shadowRoot.querySelectorAll(".tile.internet")) {
          const probe = document.createElement("span");
          probe.textContent = "internet-tone";
          probe.style.cssText = "color: var(--bp-internet-fg); font-size: 11px; font-weight: 400";
          tile.append(probe);
        }
      });
      const report = await contrastReport(page);
      const texts = report.map((r) => r.text);
      for (const expected of ["Prossima fattura 26,90 € · 1 dic", "AL MESE", "CANONE MESE", "PROSSIMA FATTURA", "Importo", "26,90 €", "Fibra Base"]) {
        assert.ok(texts.includes(expected), `${theme}: ${expected} missing from report`);
      }
      assert.equal(report.filter((r) => r.text === "internet-tone").length, 3, `${theme}: internet-tone probes missing`);
      assert.ok(report.filter((r) => r.kind === "graphic").length >= 6, `${theme}: too few graphics`);
      for (const r of report) {
        const min = r.kind === "text" ? 4.5 : 3;
        assert.ok(r.ratio >= min, `${theme}: "${r.text}" (${r.kind}) ratio ${r.ratio} < ${min}`);
      }
    });
  });
}

for (const [theme, electric, gas] of [
  ["light", "rgb(79, 70, 229)", "rgb(18, 101, 138)"],
  ["dark", "rgb(165, 180, 252)", "rgb(114, 197, 234)"],
  ["mockup-dark", "rgb(165, 180, 252)", "rgb(114, 197, 234)"],
]) {
  test(`utility icons use the fixed per-theme colours (${theme})`, async () => {
    const internet = theme.endsWith("dark")
      ? { fg: "rgb(111, 214, 192)", bg: "rgba(45, 212, 191, 0.18)" }
      : { fg: "rgb(15, 107, 90)", bg: "rgba(20, 184, 166, 0.14)" };
    await withCard({}, { ...loadFixture("home"), ...loadFixture("internet") }, { theme }, async ({ card }) => {
      const c = await card.evaluate((el) => ({
        electric: getComputedStyle(el.shadowRoot.querySelector(".tile.electricity svg")).color,
        gas: getComputedStyle(el.shadowRoot.querySelector(".tile.gas svg")).color,
        internet: {
          fg: getComputedStyle(el.shadowRoot.querySelector(".tile.internet svg")).color,
          bg: getComputedStyle(el.shadowRoot.querySelector(".tile.internet")).backgroundColor,
        },
        dark: el.hasAttribute("dark"),
      }));
      assert.deepEqual(c, { electric, gas, internet, dark: theme.endsWith("dark") });
    });
  });
}

test("mockup geometry: radii, row height, tile, KPI grid, typography", async () => {
  await withCard({ show_closed: true, entities: Object.keys(all()) }, all(), {}, async ({ card }) => {
    await openRow(card, "7,2 kWh");
    const g = await card.evaluate((el) => {
      const r = el.shadowRoot;
      const cs = (sel) => getComputedStyle(r.querySelector(sel));
      const row = r.querySelector("button.row");
      const tile = r.querySelector(".tile");
      return {
        rowHeight: row.getBoundingClientRect().height,
        rowRadius: cs("button.row").borderTopLeftRadius,
        openRadius: cs(".rows > li.open").borderTopLeftRadius,
        tile: [tile.getBoundingClientRect().width, tile.getBoundingClientRect().height, cs(".tile").borderTopLeftRadius],
        name: [cs(".name").fontSize, cs(".name").fontWeight],
        pill: [cs(".pill").fontSize, cs(".pill").fontWeight, cs(".pill").paddingTop, cs(".pill").paddingLeft],
        provider: cs(".provider").fontSize,
        consumption: cs(".consumption").fontSize,
        cost: [cs(".cost-value").fontSize, cs(".cost-value").fontWeight],
        meta: [cs(".cost-meta").fontSize, cs(".cost-meta").letterSpacing],
        kpiCols: cs(".kpis").gridTemplateColumns.split(" ").length,
        kpiGap: cs(".kpis").columnGap,
        kpi: [cs(".kpi").borderTopLeftRadius, cs(".kpi").paddingTop, cs(".kpi").paddingLeft, cs(".kpi").borderTopStyle],
        fact: cs(".fact").fontSize,
        section: [cs(".section-title").fontSize, cs(".section-title").letterSpacing],
        more: [cs("button.more").borderTopLeftRadius, cs("button.more").minHeight],
        title: [cs(".title").fontSize, cs(".title").fontWeight],
        count: cs(".count").fontSize,
      };
    });
    assert.ok(g.rowHeight >= 72, `row ${g.rowHeight}`);
    assert.equal(g.rowRadius, "10px");
    assert.equal(g.openRadius, "10px");
    assert.deepEqual(g.tile, [40, 40, "10px"]);
    assert.deepEqual(g.name, ["16px", "500"]);
    assert.deepEqual(g.pill, ["12px", "500", "2px", "8px"]);
    assert.equal(g.provider, "13px");
    assert.equal(g.consumption, "13px");
    assert.deepEqual(g.cost, ["16px", "500"]);
    assert.equal(g.meta[0], "11px");
    assert.ok(Math.abs(parseFloat(g.meta[1]) - 0.66) < 0.02, `meta letter-spacing ${g.meta[1]}`);
    assert.equal(g.kpiCols, 3);
    assert.equal(g.kpiGap, "8px");
    assert.deepEqual(g.kpi, ["10px", "10px", "12px", "solid"]);
    assert.equal(g.fact, "13px");
    assert.equal(g.section[0], "11px");
    assert.deepEqual(g.more, ["22px", "44px"]);
    assert.deepEqual(g.title, ["22px", "400"]);
    assert.equal(g.count, "13px");
  });
});

test("every button is at least 44px tall", async () => {
  await withCard({ show_closed: true, entities: Object.keys(all()) }, all(), {}, async ({ card }) => {
    for (const [, match] of OPEN_TARGETS) {
      await openRow(card, match);
      const heights = await card.evaluate((el) =>
        [...el.shadowRoot.querySelectorAll("button")].map((b) => [b.textContent.replace(/\s+/g, " ").trim(), b.getBoundingClientRect().height]),
      );
      assert.ok(heights.length >= 5);
      for (const [t, h] of heights) assert.ok(h >= 44, `${t}: ${h}px`);
    }
  });
});

test(":focus-visible draws a visible outline on rows and on Dettagli entità", async () => {
  await withCard({}, loadFixture("home"), {}, async ({ page, card }) => {
    await openRow(card, "7,2 kWh");
    const outline = () =>
      card.evaluate((el) => {
        const a = el.shadowRoot.activeElement;
        const s = getComputedStyle(a);
        return { cls: a.className, style: s.outlineStyle, width: parseFloat(s.outlineWidth), visible: a.matches(":focus-visible") };
      });
    await page.keyboard.press("Tab");
    const row = await outline();
    assert.match(row.cls, /row/);
    assert.equal(row.visible, true);
    assert.notEqual(row.style, "none");
    assert.ok(row.width >= 2);
    await page.keyboard.press("Tab");
    const more = await outline();
    assert.match(more.cls, /more/);
    assert.notEqual(more.style, "none");
    assert.ok(more.width >= 2);
  });
});

test("320px with a 200-character offer name: no horizontal overflow, text wraps", async () => {
  const states = all();
  const longName = "Superofferta".repeat(17).slice(0, 200);
  assert.equal(longName.length, 200);
  states[LUCE] = structuredClone(states[LUCE]);
  states[LUCE].attributes.contract.offer_name = longName;
  await withCard({ show_closed: true, entities: Object.keys(states) }, states, { width: 320 }, async ({ card }) => {
    await openRow(card, "7,2 kWh");
    const r = await card.evaluate((el, longName) => {
      const root = el.shadowRoot;
      const over = [];
      const check = (n, label) => {
        if (n.scrollWidth > n.clientWidth) over.push(`${label}: ${n.scrollWidth} > ${n.clientWidth}`);
      };
      check(el, "host");
      check(root.querySelector("ha-card"), "ha-card");
      root.querySelectorAll(".row, .panel, .kpi, .fact, .update").forEach((n, i) => check(n, `${n.className}#${i}`));
      const value = [...root.querySelectorAll(".fact-value")].find((v) => v.textContent === longName);
      const panel = root.querySelector(".panel").getBoundingClientRect();
      const vr = value.getBoundingClientRect();
      return { over, width: el.getBoundingClientRect().width, lines: vr.height / (parseFloat(getComputedStyle(value).lineHeight) || parseFloat(getComputedStyle(value).fontSize) * 1.2), inside: vr.right <= panel.right + 0.5 };
    }, longName);
    assert.equal(r.width, 320);
    assert.deepEqual(r.over, []);
    assert.ok(r.inside, "offer value stays inside the panel");
    assert.ok(r.lines > 2, `offer value wraps (${r.lines} lines)`);
  });
});

test("source: no hex colour or rgba( outside --bp-* custom property definitions", () => {
  const offenders = readFileSync(CARD_FILE, "utf8")
    .split("\n")
    .map((line, i) => [i + 1, line])
    .filter(([, line]) => /#[0-9a-fA-F]{3,8}\b|rgba\(/.test(line) && !/^\s*--_?bp-[\w-]+\s*:/.test(line));
  assert.deepEqual(offenders, []);
});

test("--bp-* variables set on an ancestor (card_mod on a wrapping ha-card) override the defaults", async () => {
  await withCard({ show_closed: true, entities: Object.keys(all()) }, all(), {}, async ({ card }) => {
    const got = await card.evaluate(async (el) => {
      const wrap = el.parentElement;
      wrap.style.setProperty("--bp-surface", "rgb(1, 2, 3)");
      wrap.style.setProperty("--bp-text", "rgb(250, 251, 252)");
      wrap.style.setProperty("--bp-card", "rgb(4, 5, 6)");
      el.shadowRoot.querySelector("button.row").click();
      await el.updateComplete;
      const open = el.shadowRoot.querySelector(".rows > li.open");
      const kpi = el.shadowRoot.querySelector(".panel .kpi");
      return {
        surface: getComputedStyle(open).backgroundColor,
        text: getComputedStyle(el.shadowRoot.querySelector("ha-card")).color,
        tile: getComputedStyle(kpi).backgroundColor,
      };
    });
    assert.deepEqual(got, { surface: "rgb(1, 2, 3)", text: "rgb(250, 251, 252)", tile: "rgb(4, 5, 6)" });
  });
});

test("without outside values the defaults still follow the HA theme", async () => {
  await withCard({}, loadFixture("home"), { theme: "dark" }, async ({ card }) => {
    const bg = await card.evaluate(async (el) => {
      el.shadowRoot.querySelector("button.row").click();
      await el.updateComplete;
      return getComputedStyle(el.shadowRoot.querySelector(".rows > li.open")).backgroundColor;
    });
    assert.equal(bg, "rgb(40, 40, 40)"); // --secondary-background-color of HA's default dark theme
  });
});

test("--bp-* variables set by card_mod on the card's own ha-card override the defaults too", async () => {
  await withCard({}, loadFixture("home"), { theme: "dark" }, async ({ card }) => {
    const got = await card.evaluate(async (el) => {
      const inner = el.shadowRoot.querySelector("ha-card");
      inner.style.setProperty("--bp-text", "rgb(9, 9, 9)");
      inner.style.setProperty("--bp-surface", "rgb(1, 2, 3)");
      el.shadowRoot.querySelector("button.row").click();
      await el.updateComplete;
      return {
        text: getComputedStyle(inner).color,
        surface: getComputedStyle(el.shadowRoot.querySelector(".rows > li.open")).backgroundColor,
      };
    });
    assert.deepEqual(got, { text: "rgb(9, 9, 9)", surface: "rgb(1, 2, 3)" });
  });
});
