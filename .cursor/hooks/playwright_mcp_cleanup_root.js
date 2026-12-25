#!/usr/bin/env node
/**
 * Safety net: move stray Playwright MCP artifacts from the repo root into
 * .playwright-mcp/screenshots/ (explicit filenames land in cwd — see
 * microsoft/playwright-mcp#1731). Root /*.png and /*.pdf are already gitignored.
 */
const fs = require("fs");
const path = require("path");

const REPO_ROOT = path.resolve(__dirname, "..", "..");
const OUTPUT_DIR = path.join(REPO_ROOT, ".playwright-mcp", "screenshots");
const ROOT_EXTS = new Set([".png", ".jpeg", ".jpg", ".webp", ".pdf"]);
const SCAN_DIRS = [REPO_ROOT, path.join(REPO_ROOT, "Backoffice")];

function readStdin() {
  return new Promise((resolve) => {
    const chunks = [];
    process.stdin.on("data", (c) => chunks.push(c));
    process.stdin.on("end", () =>
      resolve(Buffer.concat(chunks).toString("utf8")),
    );
    process.stdin.on("error", () => resolve(""));
  });
}

function uniqueDest(dir, name) {
  const dest = path.join(dir, name);
  if (!fs.existsSync(dest)) return dest;
  const ext = path.extname(name);
  const stem = path.basename(name, ext);
  let i = 1;
  while (true) {
    const candidate = path.join(dir, `${stem}-${i}${ext}`);
    if (!fs.existsSync(candidate)) return candidate;
    i += 1;
  }
}

function moveStrays(dir) {
  let moved = 0;
  let names;
  try {
    names = fs.readdirSync(dir);
  } catch {
    return 0;
  }
  for (const name of names) {
    if (!ROOT_EXTS.has(path.extname(name).toLowerCase())) continue;
    const src = path.join(dir, name);
    let st;
    try {
      st = fs.statSync(src);
    } catch {
      continue;
    }
    if (!st.isFile()) continue;
    const dest = uniqueDest(OUTPUT_DIR, name);
    try {
      fs.renameSync(src, dest);
      moved += 1;
    } catch {
      /* ignore locked/in-use files */
    }
  }
  return moved;
}

async function main() {
  await readStdin(); // consume hook payload

  try {
    fs.mkdirSync(OUTPUT_DIR, { recursive: true });
    for (const dir of SCAN_DIRS) moveStrays(dir);
  } catch {
    /* fail open */
  }

  // Silent cleanup only — do not set followup_message (that auto-submits another turn).
  process.stdout.write(JSON.stringify({}));
}

main().catch(() => {
  process.stdout.write(JSON.stringify({}));
});
