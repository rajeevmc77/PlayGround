// Run with: node --test tests/js/  (also run from pytest by tests/test_viewer_js.py)
// The /users page's cells (moved here from app.py's render_table, whose photo-column tests these
// replace), status lines and active-only switch.
import { test } from "node:test";
import assert from "node:assert/strict";

import {
  apiUrl,
  failureText,
  photoCell,
  rowCells,
  statusText,
  switchLink,
} from "../../static/users_page.mjs";

const PHOTO_URL = "https://lh3.googleusercontent.com/a/abc=s100";
const asha = (photo) => ({ name: "Asha Rao", emails: ["asha@x.com"], addresses: [], photo });

test("photoCell: a photo is a small 32x32 icon named after the user", () => {
  const { image } = photoCell(asha(PHOTO_URL));
  assert.equal(image.src, PHOTO_URL);
  assert.equal(image.width, 32);
  assert.equal(image.height, 32);
  assert.equal(image.alt, "Asha Rao");
  assert.equal(image.referrerPolicy, "no-referrer");
});

test("photoCell: a missing photo shows a dash and no image", () => {
  assert.deepEqual(photoCell(asha(null)), { text: "—" });
});

test("photoCell: a user without a photo key shows a dash", () => {
  assert.deepEqual(photoCell({ name: "Asha Rao", emails: [], addresses: [] }), { text: "—" });
});

test("photoCell: a hostile photo URL stays one property value, never markup", () => {
  const hostile = 'https://x/"onerror="alert(1)';
  const cell = photoCell(asha(hostile));
  assert.equal(cell.image.src, hostile);
  assert.equal(Object.keys(cell).join(), "image");
});

test("rowCells: columns are #, Photo, Name, Email(s), Address(es)", () => {
  const user = { ...asha(null), emails: ["a@x", "b@x"], addresses: ["1 Main St", "Pune"] };
  const cells = rowCells(user, 0);
  assert.deepEqual(cells, [
    { text: "1" },
    { text: "—" },
    { text: "Asha Rao" },
    { text: "a@x, b@x" },
    { text: "1 Main St, Pune" },
  ]);
});

test("rowCells: no addresses shows a dash; missing lists don't throw", () => {
  const cells = rowCells({ name: "Ben", photo: null }, 4);
  assert.equal(cells[0].text, "5");
  assert.equal(cells[3].text, "");
  assert.equal(cells[4].text, "—");
});

test("statusText: counts entries, or active accounts when filtered, and names the source", () => {
  assert.equal(
    statusText({ count: 3, source: "People API", active_only: false }),
    "3 entries — source: People API",
  );
  assert.equal(
    statusText({ count: 1, source: "Admin SDK", active_only: true }),
    "1 active accounts — source: Admin SDK",
  );
});

test("failureText: lists each API's reason it was given", () => {
  assert.equal(
    failureText({ detail: "No access", people_api_error: "HTTP 403", admin_sdk_error: "HTTP 401" }),
    "Access denied: No access — People API error: HTTP 403 — Admin SDK error: HTTP 401",
  );
  assert.equal(
    failureText({ detail: "Needs admin", admin_sdk_error: "HTTP 403" }),
    "Access denied: Needs admin — Admin SDK error: HTTP 403",
  );
});

test("apiUrl: passes the page's active_only=true through, and nothing else", () => {
  assert.equal(apiUrl("?active_only=true"), "/api/users?active_only=true");
  assert.equal(apiUrl(""), "/api/users");
  assert.equal(apiUrl("?active_only=false"), "/api/users");
});

test("switchLink: offers the other view", () => {
  assert.deepEqual(switchLink(""), {
    href: "/users?active_only=true",
    text: "Show only active accounts",
  });
  assert.deepEqual(switchLink("?active_only=true"), { href: "/users", text: "Show all accounts" });
});
