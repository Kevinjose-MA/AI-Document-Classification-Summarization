import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { srcPath } from "./helpers/bundle.mjs";
import { scrollMainToTop, MAIN_SCROLL_ID } from "../src/utils/layout.js";
import { saveBlob } from "../src/utils/files.js";

const read = (...p) => readFileSync(srcPath(...p), "utf8");

test("scrollMainToTop scrolls the <main> container, not the window", () => {
  const calls = [];
  globalThis.document = { getElementById: (id) => (id === MAIN_SCROLL_ID ? { scrollTo: (o) => calls.push(o) } : null) };
  try { scrollMainToTop(); } finally { delete globalThis.document; }
  assert.deepEqual(calls, [{ top: 0 }]);
});

test("saveBlob downloads the already-fetched blob under the document's filename", () => {
  const clicked = [];
  const link = { click() { clicked.push(this.download); }, remove() {} };
  const origCreate = URL.createObjectURL;
  globalThis.document = { createElement: () => link, body: { appendChild() {} } };
  URL.createObjectURL = () => "blob:test";
  try { saveBlob(new Blob(["x"]), "report.pdf"); } finally { delete globalThis.document; URL.createObjectURL = origCreate; }
  assert.equal(link.href, "blob:test");
  assert.deepEqual(clicked, ["report.pdf"]);
});

// Source guards for behaviour that server-side rendering cannot exercise.
test("documents page requests 10 per page and scrolls the main container", () => {
  const src = read("pages", "DocumentPage.jsx");
  assert.match(src, /const PER_PAGE = 10;/);
  assert.match(src, /per_page: PER_PAGE/);
  assert.doesNotMatch(src, /window\.scrollTo\(/);
});

test("viewer never opens API URLs without the token", () => {
  const src = read("pages", "DocumentViewer.jsx");
  assert.doesNotMatch(src, /API_BASE/);
  assert.doesNotMatch(src, /window\.open\(\s*fileUrl/);
  assert.match(src, /window\.open\(previewUrl/);
  assert.match(src, /api\.get\(`\/documents\/\$\{id\}\/download`, \{ responseType: "blob" \}\)/);
});

test("upload pages accept only backend-supported types and use safe error messages", () => {
  for (const f of [["pages", "UploadPage.jsx"], ["components", "UploadForm.jsx"]]) {
    const src = read(...f);
    const accepted = src.match(/const ACCEPTED = "([^"]+)"/)[1].split(",");
    assert.ok(!accepted.includes(".doc"), `${f.join("/")} must not offer .doc`);
    assert.match(src, /describeUploadError\(err\)/);
  }
});
