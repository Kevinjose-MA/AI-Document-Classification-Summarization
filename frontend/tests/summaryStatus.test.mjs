import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { srcPath } from "./helpers/bundle.mjs";
import { summaryNotice, SUMMARY_STATUS } from "../src/utils/summaryStatus.js";

test("status values match the backend (app/services/extractor.py)", () => {
  const py = readFileSync(srcPath("..", "..", "backend", "app", "services", "extractor.py"), "utf8");
  const value = (name) => py.match(new RegExp(name + String.raw` *= *"([^"]+)"`))?.[1];
  assert.equal(value("SUMMARY_STATUS_EXTRACTIVE"), SUMMARY_STATUS.EXTRACTIVE);
  assert.equal(value("SUMMARY_STATUS_UNAVAILABLE"), SUMMARY_STATUS.UNAVAILABLE);
});

test("quoted fallback is flagged as not being an AI summary", () => {
  const n = summaryNotice({ summary_status: "extractive_fallback", purpose: "Kochi Metro notice." });
  assert.equal(n.tone, "warning");
  assert.match(n.title, /AI summary unavailable/);
  assert.match(n.text, /quoted directly from the document/);
});

test("missing text gives an explicit unavailable notice", () => {
  const n = summaryNotice({ summary_status: "unavailable" });
  assert.match(n.title, /Summary unavailable/);
});

test("normal AI summaries and missing summaries show no notice", () => {
  assert.equal(summaryNotice({ purpose: "AI summary" }), null);
  assert.equal(summaryNotice(null), null);
  assert.equal(summaryNotice(undefined), null);
});

test("document viewer renders the notice and hides the purpose when unavailable", () => {
  const src = readFileSync(srcPath("pages", "DocumentViewer.jsx"), "utf8");
  assert.match(src, /const notice\s+= summaryNotice\(summary\);/);
  assert.match(src, /\{notice && \(/);
  assert.match(src, /data-testid="summary-notice"/);
  assert.match(src, /summary\.purpose && summary\.summary_status !== SUMMARY_STATUS\.UNAVAILABLE/);
});
