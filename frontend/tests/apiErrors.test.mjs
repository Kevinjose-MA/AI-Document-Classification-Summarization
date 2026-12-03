import { test } from "node:test";
import assert from "node:assert/strict";
import { describeUploadError, describeFileError, NO_RESPONSE_MESSAGE } from "../src/utils/apiErrors.js";

const http = (status, data) => ({ response: { status, data } });

test("no HTTP response is reported as a connectivity problem, not a server verdict", () => {
  assert.equal(describeUploadError({ message: "Network Error" }), NO_RESPONSE_MESSAGE);
  assert.match(describeUploadError({ code: "ECONNABORTED" }), /timed out/);
  assert.equal(describeFileError({ message: "Network Error" }), NO_RESPONSE_MESSAGE);
});

test("5xx never shows server-provided detail", () => {
  const msg = describeUploadError(http(500, { detail: "driver failure at db-internal.example.invalid: Traceback ..." }));
  assert.equal(msg, "The server could not process this document (error 500). Please try again later.");
  assert.doesNotMatch(describeFileError(http(503, { detail: "internal" })), /internal/);
});

test("short user-facing 4xx details are shown", () => {
  const d = ".doc files are not supported yet. Convert to PDF or DOCX and upload again.";
  assert.equal(describeUploadError(http(415, { detail: d })), d);
  assert.equal(describeUploadError(http(429, { detail: "Daily upload limit (50) reached." })), "Daily upload limit (50) reached.");
});

test("non-string or oversized details fall back to safe defaults", () => {
  assert.match(describeUploadError(http(422, { detail: [{ loc: ["body", "file"], msg: "x" }] })), /not valid/);
  assert.match(describeUploadError(http(400, { detail: "x".repeat(301) })), /could not be accepted/);
  assert.match(describeUploadError(http(413, {})), /larger than the upload size limit/);
  assert.equal(describeUploadError(http(418, {})), "Upload failed (error 418).");
});

test("file errors map common statuses", () => {
  assert.match(describeFileError(http(404, {})), /could not be found/);
  assert.match(describeFileError(http(403, {})), /don't have access/);
});
