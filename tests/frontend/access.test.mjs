import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { signInNotice, watchRefusals, SIGN_IN_URL } from "../../static/access.mjs";

const REFUSED = { error: "This device needs the token.", code: "sign_in_needed" };

const json = (status, body) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

// One request through the watcher. Returns what the page was told to show and
// the body the caller still reads for itself.
async function run(resp, url, init) {
  const shown = [];
  const got = await watchRefusals(async () => resp, (n) => shown.push(n))(url, init);
  const body = await got.json();
  await new Promise((r) => setImmediate(r));
  return { shown, status: got.status, body };
}

describe("signInNotice", () => {
  it("shows the server's sentence and a link when a token exists", () => {
    assert.deepEqual(signInNotice(403, REFUSED), { text: REFUSED.error, href: SIGN_IN_URL });
  });

  it("gives no link when there is no token to sign in with", () => {
    assert.equal(signInNotice(403, { error: "Set one.", code: "no_token" }).href, null);
  });

  it("leaves every other refusal to its own message", () => {
    assert.equal(signInNotice(403, { error: "Another address.", code: "other_address" }), null);
    assert.equal(signInNotice(400, REFUSED), null);
    assert.equal(signInNotice(403, null), null);
  });
});

describe("watchRefusals", () => {
  it("reports a refused save and leaves the body for the caller", async () => {
    const out = await run(json(403, REFUSED), "/api/plans", { method: "POST" });
    assert.equal(out.shown.length, 1);
    assert.equal(out.shown[0].href, SIGN_IN_URL);
    assert.equal(out.status, 403);
    assert.deepEqual(out.body, REFUSED);
  });

  it("clears the notice once a change goes through", async () => {
    const out = await run(json(200, {}), "/api/plans", { method: "POST" });
    assert.deepEqual(out.shown, [null]);
  });

  it("says nothing about what the page does by itself", async () => {
    for (const resp of [json(403, REFUSED), json(200, {})]) {
      const out = await run(resp, "/api/gear/seed", { method: "POST", background: true });
      assert.deepEqual(out.shown, []);
    }
  });

  it("ignores reads and other servers", async () => {
    assert.deepEqual((await run(json(200, {}), "/api/plans")).shown, []);
    assert.deepEqual((await run(json(200, {}), "https://tap.example/sync", { method: "POST" })).shown, []);
  });
});

describe("the page", () => {
  const read = (p) => readFileSync(new URL(`../../${p}`, import.meta.url), "utf8");

  it("opens sign-in in another tab, so typed text stays", () => {
    const link = read("templates/index.html").match(/<a id="signInBannerLink"[^>]*>/)[0];
    assert.match(link, /target="_blank"/);
  });

  it("seeds gear on load as a background write", () => {
    assert.match(read("static/app.js"), /seedGearFromManifest\(\{ background: true \}\)\.then\(loadGear\)/);
  });
});
