import { test } from "node:test";
import assert from "node:assert/strict";
import { openCard } from "./harness.mjs";

test("the card element is defined", async () => {
  const { page, close } = await openCard({}, {});
  try {
    assert.equal(await page.evaluate(() => !!customElements.get("bill-pulse-card")), true);
  } finally {
    await close();
  }
});

test("setConfig rejects entities that is not an array of strings", async () => {
  const { card, close } = await openCard({}, {});
  try {
    const result = await card.evaluate((el) => {
      const attempt = (config) => {
        try {
          el.setConfig(config);
          return "ok";
        } catch (e) {
          return e instanceof Error ? "error" : "other";
        }
      };
      return [
        attempt({ entities: "x" }),
        attempt({ entities: [1] }),
        attempt({ entities: ["sensor.a"] }),
        attempt({}),
      ];
    });
    assert.deepEqual(result, ["error", "error", "ok", "ok"]);
  } finally {
    await close();
  }
});

test("getStubConfig returns an empty config and getCardSize a number", async () => {
  const { card, close } = await openCard({}, {});
  try {
    assert.deepEqual(await card.evaluate((el) => el.constructor.getStubConfig()), {});
    assert.equal(await card.evaluate((el) => el.getCardSize()), 3);
  } finally {
    await close();
  }
});

test("the card logs its name and version once", async () => {
  const { logs, close } = await openCard({}, {});
  try {
    const hits = logs.filter((l) => l.includes("BILL-PULSE-CARD") && l.includes("0.10.0"));
    assert.equal(hits.length, 1);
  } finally {
    await close();
  }
});

test("window.customCards lists the card once", async () => {
  const { page, close } = await openCard({}, {});
  try {
    const entries = await page.evaluate(() =>
      window.customCards.filter((c) => c.type === "bill-pulse-card"),
    );
    assert.equal(entries.length, 1);
    assert.equal(entries[0].name, "Bill Pulse Card");
    assert.equal(entries[0].preview, true);
    assert.ok(entries[0].description.length > 0);
  } finally {
    await close();
  }
});

test("a card loaded before ha-panel-lovelace still registers", async () => {
  const { page, close } = await openCard({}, {}, { late: true });
  try {
    assert.equal(await page.evaluate(() => !!customElements.get("bill-pulse-card")), true);
  } finally {
    await close();
  }
});

test("setHass merges the patch into a new hass object", async () => {
  const { card, close } = await openCard({}, { "sensor.a": { state: "ok", attributes: {} } });
  try {
    const { setHass } = await import("./harness.mjs");
    await setHass(card, { states: { "sensor.b": { state: "closed", attributes: {} } } });
    const keys = await card.evaluate((el) => [Object.keys(el.hass.states), el.hass.locale.language]);
    assert.deepEqual(keys, [["sensor.b"], "it"]);
  } finally {
    await close();
  }
});

test("contrastReport returns text and graphic entries", async () => {
  const { page, card, close } = await openCard({}, {}, { theme: "dark" });
  try {
    const { contrastReport } = await import("./harness.mjs");
    await card.evaluate((el) => {
      const root = el.shadowRoot;
      const box = document.createElement("div");
      box.style.cssText = "background:#ffffff;color:#000000";
      box.innerHTML =
        '<span>Black on white</span><svg width="8" height="8" style="color:#777777"><rect width="8" height="8" fill="currentColor"/></svg>';
      root.appendChild(box);
    });
    const report = await contrastReport(page);
    const text = report.find((r) => r.text === "Black on white");
    assert.equal(text.kind, "text");
    assert.ok(Math.abs(text.ratio - 21) < 0.1, `ratio ${text.ratio}`);
    const graphic = report.find((r) => r.kind === "graphic");
    assert.ok(graphic.ratio > 4 && graphic.ratio < 5, `ratio ${graphic.ratio}`);
  } finally {
    await close();
  }
});

for (const [theme, bg] of [["light", "rgb(255, 255, 255)"], ["dark", "rgb(28, 28, 28)"]]) {
  test(`harness: ha-card has the card background and is a block (${theme})`, async () => {
    const { card, close } = await openCard({}, {}, { theme });
    try {
      const style = await card.evaluate((el) => {
        const haCard = el.shadowRoot.querySelector("ha-card");
        const s = getComputedStyle(haCard);
        return { bg: s.backgroundColor, display: s.display, radius: s.borderTopLeftRadius };
      });
      assert.deepEqual(style, { bg, display: "block", radius: "12px" });
    } finally {
      await close();
    }
  });
}

test("harness: contrastReport accounts for opacity and skips hidden elements", async () => {
  const { page, card, close } = await openCard({}, {});
  try {
    const { contrastReport } = await import("./harness.mjs");
    await card.evaluate((el) => {
      const box = document.createElement("div");
      box.style.cssText = "background:#ffffff;color:#000000";
      box.innerHTML =
        "<span>full</span><div style='opacity:0.5'><span>half</span></div>" +
        "<span style='visibility:hidden'>invisible</span><span style='display:none'>gone</span>";
      el.shadowRoot.appendChild(box);
    });
    const report = await contrastReport(page);
    const ratio = (t) => report.find((r) => r.text === t)?.ratio;
    assert.ok(ratio("half") < ratio("full") - 5, `${ratio("half")} vs ${ratio("full")}`);
    assert.equal(ratio("invisible"), undefined);
    assert.equal(ratio("gone"), undefined);
  } finally {
    await close();
  }
});
