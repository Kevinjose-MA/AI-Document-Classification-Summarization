// Bundles a small JSX test entry with the esbuild that already ships with Vite, so
// components can be rendered with react-dom/server under `node --test` without
// adding a test framework. Network/browser-only modules are replaced by stubs.
import { build } from "esbuild";
import { mkdtempSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { pathToFileURL, fileURLToPath } from "node:url";

const SRC = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../src");

const STUBS = {
  Sidebar: 'export default function Sidebar() { return null; }',
  Topbar: 'export default function Topbar() { return null; }',
  ChatBox: 'export default function ChatBox(p) { return <div data-stub="chatbox" data-document-id={String(p.documentId)} />; }',
  axios: 'const api = { get: async () => ({ data: {} }), post: async () => ({ data: {} }), patch: async () => ({ data: {} }) }; export default api;',
};

// `features` overrides src/config/features.js for one bundle (e.g. { CHAT_ENABLED: true }),
// so the preserved chat UI can still be tested while the shipped default is off.
const stubPlugin = (features) => ({
  name: "stubs",
  setup(b) {
    if (features) {
      b.onResolve({ filter: /\/config\/features$/ }, () => ({ path: "features", namespace: "stub" }));
    }
    b.onResolve({ filter: /\/(Sidebar|Topbar|ChatBox)$/ }, (a) => ({ path: a.path.split("/").pop(), namespace: "stub" }));
    b.onResolve({ filter: /\/api\/axios$/ }, () => ({ path: "axios", namespace: "stub" }));
    b.onLoad({ filter: /.*/, namespace: "stub" }, (a) => ({
      contents: a.path === "features"
        ? Object.entries(features).map(([k, v]) => `export const ${k} = ${JSON.stringify(v)};`).join(";")
        : STUBS[a.path],
      loader: "jsx", resolveDir: SRC,
    }));
  },
});

export async function importJsx(entrySource, { features } = {}) {
  const out = await build({
    stdin: { contents: entrySource, loader: "jsx", resolveDir: SRC },
    bundle: true, write: false, platform: "node", format: "esm", jsx: "automatic",
    define: { "import.meta.env": "{}" }, plugins: [stubPlugin(features)], logLevel: "silent",
    // Bundled CommonJS (react-dom/server) requires Node built-ins such as "stream".
    banner: { js: 'import { createRequire as __cr } from "node:module"; const require = __cr(import.meta.url);' },
  });
  const dir = mkdtempSync(path.join(tmpdir(), "fe-test-"));
  const file = path.join(dir, "entry.mjs");
  writeFileSync(file, out.outputFiles[0].text);
  try {
    return await import(pathToFileURL(file).href);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

export const srcPath = (...p) => path.join(SRC, ...p);
