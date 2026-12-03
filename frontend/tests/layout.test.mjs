import { test } from "node:test";
import assert from "node:assert/strict";
import { importJsx } from "./helpers/bundle.mjs";

const ENTRY = `
  import { renderToStaticMarkup } from "react-dom/server";
  import { MemoryRouter, Routes, Route } from "react-router-dom";
  import Layout from "./components/Layout";
  export const renderAt = (url) => renderToStaticMarkup(
    <MemoryRouter initialEntries={[url]}>
      <Routes><Route path="*" element={<Layout />} /></Routes>
    </MemoryRouter>);
`;
// The shipped build (CHAT_ENABLED = false) and the preserved chat UI (switched on).
const { renderAt } = await importJsx(ENTRY);
const { renderAt: renderWithChat } = await importJsx(ENTRY, { features: { CHAT_ENABLED: true } });

// ── Chat disabled (default) ─────────────────────────────────────────────────
test("no floating chat anywhere while chat is disabled", () => {
  for (const url of ["/", "/documents", "/upload", "/documents/abc123"]) {
    const html = renderAt(url);
    assert.doesNotMatch(html, /floating-chat|Open Chat|data-stub="chatbox"/, url);
    assert.doesNotMatch(html, /<main id="app-main" class="[^"]*\bpb-24\b/, `${url}: no chat padding`);
  }
});

test("main scroll container carries the id used by scrollMainToTop", () => {
  assert.match(renderAt("/documents"), /<main id="app-main"/);
});

// ── Preserved chat UI (when re-enabled) ─────────────────────────────────────
test("re-enabled: closed floating chat renders only the button, inside a click-through wrapper", () => {
  const html = renderWithChat("/documents");
  const wrapper = html.match(/<div data-testid="floating-chat" class="([^"]+)"/)[1].split(" ");
  assert.ok(wrapper.includes("pointer-events-none"), "wrapper must not intercept clicks");
  assert.ok(!wrapper.some((c) => c.startsWith("inset-x")), "wrapper must not span the viewport width");
  assert.doesNotMatch(html, /id="floating-chat-panel"/, "closed panel must not be rendered");
  assert.match(html, /aria-controls="floating-chat-panel"/);
  assert.doesNotMatch(html, /data-stub="chatbox"/);
  assert.match(html, /<button[^>]*class="pointer-events-auto[^"]*"[^>]*>Open Chat<\/button>/);
  assert.match(html, /aria-expanded="false"/);
});

test("re-enabled: floating chat is hidden on document-viewer pages; padding only where it shows", () => {
  assert.doesNotMatch(renderWithChat("/documents/abc123"), /floating-chat/);
  assert.match(renderWithChat("/upload"), /floating-chat/);
  assert.match(renderWithChat("/documents"), /<main id="app-main" class="[^"]*\bpb-24\b/);
  assert.doesNotMatch(renderWithChat("/documents/abc123"), /<main id="app-main" class="[^"]*\bpb-24\b/);
});
