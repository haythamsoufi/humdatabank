#!/usr/bin/env node
/**
 * Opt-in minification of first-party classic scripts (FE-21).
 *
 *   npm run build:js            # writes app/static/dist/js/<same relative path>
 *   npm run build:js -- --check # exits 1 if dist/ is missing or stale
 *   npm run build:js -- --strict # fail on files esbuild cannot parse (default: warn + skip)
 *
 * The app serves these files only when USE_MINIFIED_JS=1 (see static_url() in
 * app/templating/template_context.py); with the flag off, or when a file has no dist copy, the
 * original source is served, so this step is always safe to skip.
 *
 * What is NOT minified, on purpose:
 *   - ES modules (any file with top-level import/export). They are loaded through the scoped
 *     import maps in app/assets/static_import_map.py, which map source URLs.
 *   - js/sw.js: served by the /sw.js route, which replaces the literal 'ASSET_VERSION_PLACEHOLDER'.
 *   - already-minified vendor files (*.min.js) and anything under js/**\/lib/ vendor bundles
 *     (jspdf, html2pdf).
 *
 * esbuild is run per file in "transform" mode with no `format`, so top-level declarations keep
 * their names (classic scripts share one global scope). Local variables are renamed.
 */
'use strict';

const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');

const ROOT = path.resolve(__dirname, '..', '..');
const SRC_DIR = path.join(ROOT, 'app', 'static', 'js');
const OUT_DIR = path.join(ROOT, 'app', 'static', 'dist', 'js');
const MANIFEST = path.join(ROOT, 'app', 'static', 'dist', 'manifest.json');

const args = new Set(process.argv.slice(2));
const CHECK = args.has('--check');
const STRICT = args.has('--strict');

const MODULE_SYNTAX = /^\s*(?:import\s*(?:[\w${*]|['"])|import\s*\{|export\s+(?:default|const|let|var|function|class|async|\{|\*))/m;

function* walk(dir) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) yield* walk(full);
    else if (entry.isFile() && entry.name.endsWith('.js')) yield full;
  }
}

function skipReason(rel, source) {
  if (rel === 'sw.js') return 'service worker (placeholder replaced by route)';
  if (/\.min\.js$/.test(rel)) return 'already minified';
  if (/(^|\/)lib\/(jspdf|html2pdf)[^/]*$/.test(rel)) return 'vendored bundle';
  if (MODULE_SYNTAX.test(source)) return 'ES module (loaded via import map)';
  return null;
}

function sha(text) {
  return crypto.createHash('sha256').update(text).digest('hex').slice(0, 16);
}

function main() {
  let esbuild;
  try {
    esbuild = require('esbuild');
  } catch (e) {
    console.error('esbuild is not installed. Run `npm install` in Backoffice/ first.');
    process.exit(2);
  }

  const manifest = { files: {} };
  const skipped = [];
  const failed = [];
  let bytesIn = 0;
  let bytesOut = 0;
  let stale = 0;

  for (const file of walk(SRC_DIR)) {
    const rel = path.relative(SRC_DIR, file).split(path.sep).join('/');
    const source = fs.readFileSync(file, 'utf8');
    const reason = skipReason(rel, source);
    if (reason) {
      skipped.push(`${rel} (${reason})`);
      continue;
    }
    let code;
    try {
      code = esbuild.transformSync(source, {
        loader: 'js',
        minify: true,
        legalComments: 'none',
        charset: 'utf8',
        sourcefile: rel,
      }).code;
    } catch (e) {
      failed.push(`${rel}: ${String(e.message || e).split('\n')[0]}`);
      continue;
    }
    const out = path.join(OUT_DIR, ...rel.split('/'));
    manifest.files[rel] = { source: sha(source), output: sha(code) };
    bytesIn += Buffer.byteLength(source);
    bytesOut += Buffer.byteLength(code);
    if (CHECK) {
      if (!fs.existsSync(out) || fs.readFileSync(out, 'utf8') !== code) stale += 1;
      continue;
    }
    fs.mkdirSync(path.dirname(out), { recursive: true });
    fs.writeFileSync(out, code);
  }

  if (!CHECK) {
    fs.mkdirSync(path.dirname(MANIFEST), { recursive: true });
    fs.writeFileSync(MANIFEST, JSON.stringify(manifest, null, 2));
  }

  const built = Object.keys(manifest.files).length;
  console.log(
    `build:js ${CHECK ? 'checked' : 'built'} ${built} files ` +
      `(${(bytesIn / 1024).toFixed(0)} KB -> ${(bytesOut / 1024).toFixed(0)} KB), skipped ${skipped.length}`,
  );
  if (failed.length) {
    console.warn(`could not minify ${failed.length} file(s); source is served for them:`);
    failed.forEach((f) => console.warn('  ' + f));
  }
  if ((STRICT && failed.length) || (CHECK && stale)) {
    if (CHECK && stale) console.error(`${stale} dist file(s) missing or stale; run npm run build:js`);
    process.exit(1);
  }
}

main();
