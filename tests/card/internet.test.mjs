import { test } from "node:test";
import assert from "node:assert/strict";
import { loadFixture, openCard } from "./harness.mjs";

const NET = "sensor.dimensione_internet_riepilogo";
const NET2 = "sensor.dimensione_internet_2_riepilogo";
const NET3 = "sensor.dimensione_internet_3_riepilogo";

async function withCard(config, states, opts, fn) {
  const ctx = await openCard(config, states, opts);
  try {
    return await fn(ctx);
  } finally {
    await ctx.close();
  }
}

/** Energy supplies of home.json plus the internet lines. */
const all = () => ({ ...loadFixture("home"), ...loadFixture("internet") });

/** Internet fixture with top-level attributes of one entity replaced. */
function withAttrs(id, patch) {
  const states = loadFixture("internet");
  states[id] = { ...states[id], attributes: { ...states[id].attributes, ...patch } };
  return states;
}

const readRows = (card) =>
  card.evaluate((el) => {
    const t = (r, sel) => r.querySelector(sel)?.textContent.trim() ?? null;
    return [...el.shadowRoot.querySelectorAll(".row")].map((r) => ({
      tag: r.localName,
      name: t(r, ".name"),
      pill: t(r, ".pill"),
      provider: t(r, ".provider"),
      line: t(r, ".next-line"),
      consumption: t(r, ".consumption"),
      cost: t(r, ".cost-value"),
      meta: t(r, ".cost-meta"),
      tile: r.querySelector(".tile")?.className ?? null,
      icon: r.querySelector(".tile svg rect") ? "router" : null,
      ariaExpanded: r.getAttribute("aria-expanded"),
      ariaControls: r.getAttribute("aria-controls"),
    }));
  });

/** Opens the button row whose name is exactly `name` and waits for the render. */
const openRow = (card, name) =>
  card.evaluate(async (el, name) => {
    const btn = [...el.shadowRoot.querySelectorAll("button.row")].find((b) => b.querySelector(".name").textContent.trim() === name);
    if (!btn) throw new Error(`no row named ${name}`);
    if (btn.getAttribute("aria-expanded") !== "true") btn.click();
    await el.updateComplete;
  }, name);

const panel = (card) =>
  card.evaluate((el) => {
    const p = el.shadowRoot.querySelector(".panel");
    if (!p) return null;
    const t = (n) => n.textContent.trim();
    const next = p.querySelector(".next-bill");
    return {
      kpis: [...p.querySelectorAll(".kpi")].map((k) => [t(k.querySelector(".kpi-label")), t(k.querySelector(".kpi-value"))]),
      next: next
        ? {
            title: t(next.querySelector(".section-title")),
            titleTag: next.querySelector(".section-title").localName,
            rows: [...next.querySelectorAll("li")].map((f) => [t(f.querySelector(".fact-label")), t(f.querySelector(".fact-value"))]),
          }
        : null,
      facts: [...p.querySelectorAll(".fact")].map((f) => [t(f.querySelector(".fact-label")), t(f.querySelector(".fact-value"))]),
      updates: [...p.querySelectorAll(".update")].map((u) => [t(u.querySelector(".update-label")), t(u.querySelector(".update-value"))]),
      order: [...p.children].map((c) => c.className.split(" ")[0] || c.localName),
      text: p.textContent,
    };
  });

test("internet rows come after gas, count as active supplies, router icon in the teal tile", async () => {
  await withCard({}, all(), {}, async ({ card }) => {
    const rows = await readRows(card);
    assert.deepEqual(rows.map((r) => r.name), ["Luce", "Luce 2", "Gas", "Internet", "Internet 2", "Internet 3"]);
    const count = await card.evaluate((el) => el.shadowRoot.querySelector(".count").textContent.trim());
    assert.equal(count, "6 forniture attive");
    for (const r of rows.slice(3)) {
      assert.equal(r.tile, "tile internet");
      assert.equal(r.icon, "router");
      assert.equal(r.provider, "Dimensione");
      assert.equal(r.consumption, null, "no consumption line for internet");
    }
  });
});

test("internet rows: next bill, else offer name, else nothing; monthly fee with AL MESE", async () => {
  await withCard({}, loadFixture("internet"), {}, async ({ card }) => {
    const rows = await readRows(card);
    assert.deepEqual(
      rows.map(({ name, pill, line, cost, meta }) => ({ name, pill, line, cost, meta })),
      [
        { name: "Internet", pill: "Da pagare · 16 dic", line: "Prossima fattura 26,90 € · 1 dic", cost: "29,90 €", meta: "AL MESE" },
        { name: "Internet 2", pill: "Pagata", line: "Fibra Base", cost: "24,90 €", meta: "AL MESE" },
        { name: "Internet 3", pill: null, line: null, cost: "—", meta: null },
      ],
    );
    const text = await card.evaluate((el) => el.shadowRoot.textContent);
    assert.doesNotMatch(text, /null|undefined|NaN/);
  });
});

test("internet row: next bill without a usable date omits it; without an amount falls back to the offer", async () => {
  const cases = [
    [{ amount: 26.9, date: null }, "Prossima fattura 26,90 €"],
    [{ amount: 26.9, date: "dicembre" }, "Prossima fattura 26,90 €"],
    [{ amount: 0, date: "2026-12-01" }, "Prossima fattura 0,00 € · 1 dic"],
    [{ amount: null, date: "2026-12-01" }, "Fibra Casa"],
    [{ amount: "26,90", date: "2026-12-01" }, "Fibra Casa"],
    [null, "Fibra Casa"],
  ];
  for (const [next_bill, expected] of cases) {
    await withCard({ entities: [NET] }, withAttrs(NET, { next_bill }), {}, async ({ card }) => {
      const [row] = await readRows(card);
      assert.equal(row.line, expected, JSON.stringify(next_bill));
      const text = await card.evaluate((el) => el.shadowRoot.textContent);
      assert.doesNotMatch(text, /null|undefined|NaN/);
    });
  }
});

test("internet detail: CANONE MESE tile, PROSSIMA FATTURA section, Offerta and Fine contratto, no consumption update", async () => {
  await withCard({}, loadFixture("internet"), {}, async ({ card }) => {
    await openRow(card, "Internet");
    const p = await panel(card);
    assert.deepEqual(p.kpis, [
      ["CANONE MESE", "29,90 €"],
      ["FATTURA", "29,90 €"],
      ["SCADENZA", "16 dic"],
    ]);
    assert.deepEqual(p.next, { title: "PROSSIMA FATTURA", titleTag: "h3", rows: [["Importo", "26,90 €"], ["Data", "1 dic"]] });
    assert.deepEqual(p.facts, [["Offerta", "Fibra Casa"], ["Fine contratto", "15 ott 2027"]]);
    assert.deepEqual(p.updates, [["Contratto", "13 nov, 08:10"], ["Fattura", "13 nov, 08:10"]]);
    assert.deepEqual(p.order, ["kpis", "next-bill", "facts", "div", "more"]);
    assert.doesNotMatch(p.text, /Quota fissa|Consumi|Non fornito|null|undefined|NaN/);
  });
});

test("internet detail: section absent without next_bill amount, date row omitted without a date", async () => {
  await withCard({}, loadFixture("internet"), {}, async ({ card }) => {
    await openRow(card, "Internet 2");
    const p = await panel(card);
    assert.equal(p.next, null);
    assert.deepEqual(p.kpis, [
      ["CANONE MESE", "24,90 €"],
      ["FATTURA", "24,90 €"],
      ["STATO", "Pagata"],
    ]);
    assert.deepEqual(p.facts, [["Offerta", "Fibra Base"]]);
    assert.doesNotMatch(p.text, /PROSSIMA FATTURA|null|undefined|NaN/);
  });
  for (const next_bill of [null, { amount: null, date: "2026-12-01" }]) {
    await withCard({ entities: [NET] }, withAttrs(NET, { next_bill }), {}, async ({ card }) => {
      await openRow(card, "Internet");
      const p = await panel(card);
      assert.equal(p.next, null, JSON.stringify(next_bill));
      assert.doesNotMatch(p.text, /PROSSIMA FATTURA|null|undefined|NaN/);
    });
  }
  await withCard({ entities: [NET] }, withAttrs(NET, { next_bill: { amount: 26.9, date: null } }), {}, async ({ card }) => {
    await openRow(card, "Internet");
    assert.deepEqual((await panel(card)).next.rows, [["Importo", "26,90 €"]]);
  });
});

test("internet detail without offer, fee or bills: dashes, no facts, no null/undefined/NaN", async () => {
  await withCard({}, loadFixture("internet"), {}, async ({ card }) => {
    await openRow(card, "Internet 3");
    const p = await panel(card);
    assert.deepEqual(p.kpis, [
      ["CANONE MESE", "—"],
      ["FATTURA", "—"],
      ["STATO", "—"],
    ]);
    assert.equal(p.next, null);
    assert.deepEqual(p.facts, []);
    assert.deepEqual(p.updates.map(([l]) => l), ["Contratto", "Fattura"]);
    assert.doesNotMatch(p.text, /null|undefined|NaN/);
  });
});

test("energy supplies keep the unsupported block line (Non fornito)", async () => {
  await withCard({}, all(), {}, async ({ card }) => {
    await openRow(card, "Luce 2");
    const p = await panel(card);
    assert.deepEqual(p.updates.map(([l]) => l), ["Consumi", "Contratto", "Fattura"]);
    assert.ok(p.updates.some(([, v]) => v === "Non fornito"));
  });
});

test("closed internet line: muted row with the router icon, at the bottom", async () => {
  const states = withAttrs(NET2, { supply_status: "closed" });
  states[NET2] = { ...states[NET2], state: "closed" };
  await withCard({ show_closed: true }, states, {}, async ({ card }) => {
    const rows = await readRows(card);
    assert.deepEqual(rows.map((r) => [r.name, r.pill]), [["Internet", "Da pagare · 16 dic"], ["Internet 3", null], ["Internet 2", "Chiusa"]]);
    assert.equal(rows[2].icon, "router");
  });
});

test("keyboard and aria: internet rows are buttons that toggle with Enter, panel linked by aria-controls", async () => {
  await withCard({}, loadFixture("internet"), {}, async ({ page, card }) => {
    const rows = await readRows(card);
    assert.deepEqual(rows.map((r) => [r.tag, r.ariaExpanded, r.ariaControls]), [
      ["button", "false", "bp-panel-0"],
      ["button", "false", "bp-panel-1"],
      ["button", "false", "bp-panel-2"],
    ]);
    await page.keyboard.press("Tab");
    await page.keyboard.press("Enter");
    await card.evaluate((el) => el.updateComplete);
    const state = await card.evaluate((el) => ({
      expanded: el.shadowRoot.querySelector("button.row").getAttribute("aria-expanded"),
      panel: el.shadowRoot.querySelector(".panel")?.id ?? null,
    }));
    assert.deepEqual(state, { expanded: "true", panel: "bp-panel-0" });
    await page.keyboard.press("Tab");
    const focused = await card.evaluate((el) => el.shadowRoot.activeElement?.className ?? null);
    assert.equal(focused, "more");
  });
});

test("internet at 320px: no horizontal overflow with a long offer and the next bill section", async () => {
  const states = loadFixture("internet");
  states[NET2] = structuredClone(states[NET2]);
  states[NET2].attributes.contract.offer_name = "Fibra".repeat(40);
  states[NET] = structuredClone(states[NET]);
  states[NET].attributes.next_bill = { amount: 123456.78, date: "2026-12-01" };
  for (const name of ["Internet", "Internet 2", "Internet 3"]) {
    await withCard({}, states, { width: 320 }, async ({ card }) => {
      await openRow(card, name);
      const over = await card.evaluate((el) => {
        const root = el.shadowRoot;
        const out = [];
        const check = (n, label) => {
          if (n.scrollWidth > n.clientWidth + 0.5) out.push(`${label}: ${n.scrollWidth} > ${n.clientWidth}`);
        };
        check(el, "host");
        check(root.querySelector("ha-card"), "ha-card");
        const panel = root.querySelector(".panel").getBoundingClientRect();
        root.querySelectorAll(".row, .panel, .kpi, .fact, .next-item, .update").forEach((n, i) => check(n, `${n.className}#${i}`));
        root.querySelectorAll(".panel *").forEach((n) => {
          if (n.getBoundingClientRect().right > panel.right + 0.5) out.push(`${n.className} outside the panel`);
        });
        return { out, width: el.getBoundingClientRect().width };
      });
      assert.equal(over.width, 320);
      assert.deepEqual(over.out, [], name);
    });
  }
});

test("internet tiles at 368px: CANONE MESE and every value on one line", async () => {
  await withCard({}, loadFixture("internet"), { width: 368 }, async ({ card }) => {
    const tiles = await card.evaluate(async (el) => {
      el.shadowRoot.querySelector("button.row").click();
      await el.updateComplete;
      const lines = (n) => {
        const s = getComputedStyle(n);
        const lh = parseFloat(s.lineHeight) || parseFloat(s.fontSize) * 1.5;
        return Math.round(n.getBoundingClientRect().height / lh);
      };
      return [...el.shadowRoot.querySelectorAll(".panel .kpi")].map((k) => [
        k.querySelector(".kpi-label").textContent.trim(),
        lines(k.querySelector(".kpi-label")),
        lines(k.querySelector(".kpi-value")),
      ]);
    });
    assert.equal(tiles[0][0], "CANONE MESE");
    assert.deepEqual(tiles.map((t) => [t[1], t[2]]), [[1, 1], [1, 1], [1, 1]]);
  });
});
