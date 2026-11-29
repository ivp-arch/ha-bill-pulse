import { test } from "node:test";
import assert from "node:assert/strict";
import { openCard } from "./harness.mjs";

async function withEditor(fn) {
  const { page, card, close } = await openCard({}, {});
  try {
    await fn({ page, card });
  } finally {
    await close();
  }
}

test("getConfigForm schema: fields, selectors and filter", async () => {
  await withEditor(async ({ page }) => {
    const schema = await page.evaluate(() => customElements.get("bill-pulse-card").getConfigForm().schema);
    assert.deepEqual(schema, [
      { name: "title", selector: { text: {} } },
      {
        name: "entities",
        selector: { entity: { multiple: true, filter: { domain: "sensor", integration: "bill_pulse", device_class: "enum" } } },
      },
      { name: "show_closed", default: false, selector: { boolean: {} } },
    ]);
  });
});

test("computeLabel returns the Italian labels", async () => {
  await withEditor(async ({ page }) => {
    const labels = await page.evaluate(() => {
      const f = customElements.get("bill-pulse-card").getConfigForm();
      return ["title", "entities", "show_closed", "other"].map((name) => f.computeLabel({ name }));
    });
    assert.deepEqual(labels, ["Titolo", "Forniture", "Mostra forniture chiuse", undefined]);
  });
});

test("computeHelper returns the helper texts for entities and show_closed only", async () => {
  await withEditor(async ({ page }) => {
    const helpers = await page.evaluate(() => {
      const f = customElements.get("bill-pulse-card").getConfigForm();
      return ["title", "entities", "show_closed"].map((name) => f.computeHelper({ name }));
    });
    assert.deepEqual(helpers, [
      undefined,
      "Scegli i sensori «Riepilogo». Lascia vuoto per mostrare tutte le forniture.",
      "Le forniture chiuse compaiono in fondo, senza dettaglio.",
    ]);
  });
});

test("assertConfig accepts {} and a full config, throws on wrong types", async () => {
  await withEditor(async ({ page }) => {
    const r = await page.evaluate(() => {
      const { assertConfig } = customElements.get("bill-pulse-card").getConfigForm();
      const attempt = (c) => {
        try {
          assertConfig(c);
          return "ok";
        } catch (e) {
          return e instanceof Error ? "error" : "other";
        }
      };
      return [
        attempt({}),
        attempt({ title: "Casa", entities: ["sensor.a"], show_closed: true }),
        attempt({ entities: [] }),
        attempt({ entities: "sensor.a" }),
        attempt({ entities: [1] }),
        attempt({ title: 5 }),
        attempt({ show_closed: "false" }),
      ];
    });
    assert.deepEqual(r, ["ok", "ok", "ok", "error", "error", "error", "error"]);
  });
});

test("setConfig rejects the same invalid values as assertConfig", async () => {
  await withEditor(async ({ card }) => {
    const r = await card.evaluate((el) => {
      const attempt = (c) => {
        try {
          el.setConfig(c);
          return "ok";
        } catch (e) {
          return e instanceof Error ? "error" : "other";
        }
      };
      return [attempt({ show_closed: "false" }), attempt({ title: 5 }), attempt({ show_closed: false, title: "x" }), attempt({ entities: [] })];
    });
    assert.deepEqual(r, ["error", "error", "ok", "ok"]);
  });
});

test("title null behaves like no title and editor-shaped configs are accepted", async () => {
  await withEditor(async ({ card }) => {
    const r = await card.evaluate(async (el) => {
      const { assertConfig } = customElements.get("bill-pulse-card").getConfigForm();
      const out = {};
      assertConfig({ title: null });
      el.setConfig({ title: null });
      await el.updateComplete;
      out.nullTitle = el.shadowRoot.querySelector(".title").textContent.trim();
      assertConfig({ title: "", entities: undefined });
      el.setConfig({ title: "", entities: undefined });
      await el.updateComplete;
      out.entities = el._config.entities;
      return out;
    });
    assert.deepEqual(r, { nullTitle: "Casa", entities: [] });
  });
});
