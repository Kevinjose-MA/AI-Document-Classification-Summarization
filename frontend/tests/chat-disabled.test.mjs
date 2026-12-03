import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync, existsSync } from "node:fs";
import path from "node:path";
import { srcPath } from "./helpers/bundle.mjs";
import { CHAT_ENABLED } from "../src/config/features.js";

const read = (...p) => readFileSync(srcPath(...p), "utf8");

test("chat is switched off in this build", () => {
  assert.equal(CHAT_ENABLED, false);
});

test("chat implementation is preserved", () => {
  assert.match(read("components", "ChatBox.jsx"), /\/documents\/chat/);
});

test("document viewer shows the Chat tab and panel only when chat is enabled", () => {
  const src = read("pages", "DocumentViewer.jsx");
  assert.match(src, /\.\.\.\(CHAT_ENABLED \? \[\{ id: "chat", label: "Chat" \}\] : \[\]\)/);
  assert.doesNotMatch(src, /^\s*\{ id: "chat", label: "Chat" \},/m, "unconditional Chat tab");
  assert.match(src, /\{CHAT_ENABLED && activeTab === "chat" && \(/);
  assert.equal((src.match(/<ChatBox\b/g) || []).length, 1);
});

// Runs against the production build (`npm run build`); skipped if dist/ is absent.
const assets = srcPath("..", "dist", "assets");
test("production bundle does not ship the chat UI or call the chat API",
  { skip: !existsSync(assets) && "run `npm run build` first" }, () => {
    const js = readdirSync(assets).filter((f) => f.endsWith(".js"))
      .map((f) => readFileSync(path.join(assets, f), "utf8")).join("\n");
    assert.doesNotMatch(js, /documents\/chat/);
    assert.doesNotMatch(js, /Open Chat/);
  });
