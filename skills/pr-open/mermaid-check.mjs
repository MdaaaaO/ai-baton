// Usage: node $BATON/skills/pr-open/mermaid-check.mjs --deps <dir> [--allow-none] <markdown-file>...
// <dir> is a scratchpad dir seeded with this skill's package.json + package-lock.json (`npm ci --no-audit --no-fund`
// there). jsdom, dompurify and mermaid are loaded from it, never from the folder the script is run in.
// Parses every ```mermaid block in each file (CRLF- and LF-terminated fences alike); prints
// `OK (<type>)` / `FAIL <error>` per block; exits 1 on any FAIL. A file with zero blocks also exits 1
// (a plan called for diagrams that never got drawn) unless --allow-none is passed. Exits 2, with an
// install hint on stderr, without --deps or when the three do not resolve from <dir> (deps not installed
// there yet, or the wrong directory). See SKILL.md § Diagrams.
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath, pathToFileURL } from 'node:url';

const args = process.argv.slice(2);
const at = args.indexOf('--deps');
const deps = at === -1 ? '' : args.splice(at, 2)[1] || '';

const load = async (name) => {
  const req = createRequire(path.join(path.resolve(deps), '/'));
  return (await import(pathToFileURL(req.resolve(name)).href)).default;
};

let JSDOM, dom, DOMPurifyFactory, mermaid;
try {
  if (!deps) throw new Error('no --deps <dir> given');
  ({ JSDOM } = await load('jsdom'));
  dom = new JSDOM('<!DOCTYPE html><body></body>', { pretendToBeVisual: true });
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  DOMPurifyFactory = await load('dompurify');
  mermaid = await load('mermaid');
} catch (e) {
  const skillDir = path.dirname(fileURLToPath(import.meta.url));
  console.error(`FAIL cannot load jsdom/dompurify/mermaid from --deps ${deps || '<dir>'}: ${String(e.message).split('\n')[0]}`);
  console.error(`install first: copy ${skillDir}/package.json and package-lock.json into a scratch dir, ` +
    `\`npm ci --no-audit --no-fund\` there, then pass that dir as --deps.`);
  process.exit(2);
}
globalThis.DOMPurify = DOMPurifyFactory(dom.window);
mermaid.initialize({ startOnLoad: false });

const allowNone = args.includes('--allow-none');
const files = args.filter((a) => a !== '--allow-none');

let bad = 0;
for (const f of files) {
  const src = fs.readFileSync(f, 'utf8');
  const blocks = [...src.matchAll(/```mermaid\r?\n([\s\S]*?)```/g)].map((m) => m[1]);
  if (blocks.length === 0) {
    console.log(`${f}: no mermaid blocks`);
    if (!allowNone) bad++;
  }
  for (const [i, b] of blocks.entries()) {
    try {
      const r = await mermaid.parse(b);
      console.log(`${f} #${i + 1}: OK (${r.diagramType})`);
    } catch (e) {
      bad++;
      console.log(`${f} #${i + 1}: FAIL ${String(e.message).split('\n').slice(0, 3).join(' | ')}`);
    }
  }
}
process.exit(bad ? 1 : 0);
