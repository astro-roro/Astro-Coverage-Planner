// Where the planner puts each mosaic panel. app.js cannot be imported outside a
// page, so its functions are lifted out of the source and run as they are.
import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import * as skyGeometry from "../../static/sky-geometry.mjs";

const src = readFileSync(new URL("../../static/app.js", import.meta.url), "utf8");
const lift = name => {
  const m = src.match(new RegExp(`^function ${name}\\([\\s\\S]*?^}`, "m"));
  assert.ok(m, `${name} is in app.js`);
  return m[0];
};

function centres(ra, dec, { rows = 1, cols = 1, fov = [120, 60] } = {}) {
  const names = Object.keys(skyGeometry);
  const fn = new Function("planFovArcmin", ...names,
    `${lift("planMosaic")}\n${lift("mosaicPanelCenters")}\nreturn mosaicPanelCenters;`,
  )(() => fov, ...names.map(n => skyGeometry[n]));
  return fn({ target: { center_ra_deg: ra, center_dec_deg: dec, rotation_deg: 0,
                        mosaic: { rows, cols, overlap_pct: 0 } } });
}
const near = (got, want) => assert.ok(Math.abs(got - want) < 1e-9, `${got} is not ${want}`);

describe("mosaicPanelCenters", () => {
  it("wraps RA for a mosaic across 0 h, not -0.8 or 361", () => {
    const [west, east] = centres(0.2, 0, { cols: 2 });
    near(west.ra_deg, 359.2);
    near(east.ra_deg, 1.2);
    const [, far] = centres(359.5, 0, { cols: 2 });
    near(far.ra_deg, 0.5);
  });

  it("brings a panel past a pole down the far side, not to Dec 90.1", () => {
    const [over, below] = centres(40, 89.6, { rows: 2 });
    near(over.dec_deg, 89.9);
    near(over.ra_deg, 220);
    near(below.dec_deg, 89.1);
    near(below.ra_deg, 40);
    const south = centres(40, -89.6, { rows: 2 })[1];
    near(south.dec_deg, -89.9);
    near(south.ra_deg, 220);
  });

  it("leaves a mosaic away from both alone", () => {
    const [west, east] = centres(180, 0, { cols: 2 });
    near(west.ra_deg, 179);
    near(east.ra_deg, 181);
  });
});
