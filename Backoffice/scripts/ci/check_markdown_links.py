#!/usr/bin/env python3
"""Check that relative links in tracked Markdown files point at files that exist (OPS-17).

Scope: ``[text](target)`` inline links, ``![alt](target)`` images and ``[id]: target`` reference
definitions in every tracked ``*.md`` file. Not checked: external URLs (http/https/mailto/tel/...),
pure ``#anchor`` links, and anything inside fenced code blocks or inline code spans (so code
examples never produce false positives). Link fragments (``file.md#section``) are stripped - only
the path is verified.

Resolution rules mirror GitHub's renderer:
* ``foo/bar.md``, ``./x``, ``../x`` are relative to the linking file.
* ``/docs/x.md`` is relative to the repository root.

Allowlist (``markdown_links_allowlist.txt`` next to this script): one entry per line,
``<md-file-glob>  ::  <link-target-glob>  # reason``. ``#`` starts a comment. Use it for links to
files that are intentionally absent (generated, gitignored, or on another remote) - never to
paper over a typo.

Usage::

    python Backoffice/scripts/ci/check_markdown_links.py            # check, exit 1 on broken links
    python Backoffice/scripts/ci/check_markdown_links.py --list     # print every broken link
    python Backoffice/scripts/ci/check_markdown_links.py --files docs/README.md Backoffice/README.md
"""
from __future__ import annotations

import argparse
import fnmatch
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

REPO_ROOT = Path(__file__).resolve().parents[3]
ALLOWLIST_PATH = Path(__file__).with_name("markdown_links_allowlist.txt")

# Directories never scanned (vendored / generated / third-party content).
SKIP_PARTS = {"node_modules", ".venv", "venv", ".git", "site-packages", "__pycache__", ".worktrees", ".playwright-mcp"}

EXTERNAL_RE = re.compile(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]*:|//)")
FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
INLINE_CODE_RE = re.compile(r"(`+)(?:(?!\1).)+?\1")
# [text](target "title")  - target may be <wrapped in angle brackets> and may contain balanced (...)
INLINE_LINK_RE = re.compile(r"!?\[(?:[^\[\]]|\[[^\]]*\])*\]\(\s*(<[^>]*>|(?:[^()\s]|\([^()\s]*\))+)(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)")
REF_DEF_RE = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*(<[^>]*>|\S+)")


@dataclass(frozen=True)
class BrokenLink:
    file: str
    line: int
    target: str
    resolved: str

    def __str__(self) -> str:
        return f"{self.file}:{self.line}: broken link '{self.target}' (no such path: {self.resolved})"


def tracked_markdown_files(root: Path) -> list[Path]:
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z", "--", "*.md"],
            cwd=root, capture_output=True, check=True, text=True,
        ).stdout
        files = [root / p for p in out.split("\0") if p]
    except (OSError, subprocess.CalledProcessError):
        files = sorted(root.rglob("*.md"))
    return [f for f in files if f.is_file() and not (set(f.relative_to(root).parts) & SKIP_PARTS)]


def load_allowlist(path: Path = ALLOWLIST_PATH) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    if not path.is_file():
        return entries
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if "::" not in line:
            raise SystemExit(f"{path.name}: bad entry (need 'file-glob :: target-glob'): {raw!r}")
        file_glob, target_glob = (part.strip() for part in line.split("::", 1))
        entries.append((file_glob, target_glob))
    return entries


def is_allowed(rel_file: str, target: str, allowlist: list[tuple[str, str]]) -> bool:
    return any(fnmatch.fnmatch(rel_file, fg) and fnmatch.fnmatch(target, tg) for fg, tg in allowlist)


def extract_links(text: str) -> list[tuple[int, str]]:
    """Return (line_number, raw_target) for links outside fenced code and inline code spans."""
    links: list[tuple[int, str]] = []
    fence: str | None = None
    for number, line in enumerate(text.splitlines(), start=1):
        match = FENCE_RE.match(line)
        if match:
            marker = match.group(1)
            if fence is None:
                fence = marker[0] * 3
            elif marker[0] == fence[0]:
                fence = None
            continue
        if fence is not None:
            continue
        scrubbed = INLINE_CODE_RE.sub(lambda m: " " * len(m.group(0)), line)
        ref = REF_DEF_RE.match(scrubbed)
        if ref:
            links.append((number, ref.group(1)))
        for found in INLINE_LINK_RE.finditer(scrubbed):
            links.append((number, found.group(1)))
    return links


def resolve_target(md_file: Path, raw_target: str, root: Path) -> Path | None:
    """Filesystem path a link points at, or None when it is not a checkable local path."""
    target = raw_target.strip()
    if target.startswith("<") and target.endswith(">"):
        target = target[1:-1].strip()
    if not target or target.startswith("#") or EXTERNAL_RE.match(target):
        return None
    target = target.split("#", 1)[0].split("?", 1)[0]
    if not target:
        return None
    target = unquote(target)
    base = root if target.startswith("/") else md_file.parent
    return (base / target.lstrip("/")).resolve() if target.startswith("/") else (base / target).resolve()


def check_file(md_file: Path, root: Path, allowlist: list[tuple[str, str]]) -> list[BrokenLink]:
    rel_file = md_file.relative_to(root).as_posix()
    try:
        text = md_file.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        text = md_file.read_text(encoding="utf-8", errors="replace")
    broken: list[BrokenLink] = []
    for number, raw in extract_links(text):
        resolved = resolve_target(md_file, raw, root)
        if resolved is None or resolved.exists():
            continue
        target = raw.strip().strip("<>")
        if is_allowed(rel_file, target, allowlist):
            continue
        try:
            shown = resolved.relative_to(root.resolve()).as_posix()
        except ValueError:
            shown = str(resolved)
        broken.append(BrokenLink(rel_file, number, target, shown))
    return broken


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--files", nargs="*", help="check only these files (repo-relative or absolute)")
    parser.add_argument("--list", action="store_true", help="print all broken links (default behaviour; kept for scripts)")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    root: Path = args.root.resolve()
    allowlist = load_allowlist()
    if args.files:
        files = [(Path(f) if Path(f).is_absolute() else root / f) for f in args.files]
    else:
        files = tracked_markdown_files(root)

    broken: list[BrokenLink] = []
    for md_file in files:
        broken.extend(check_file(md_file, root, allowlist))

    for item in broken:
        print(item)
    print(f"Checked {len(files)} markdown files: {len(broken)} broken relative link(s).")
    return 1 if broken else 0


if __name__ == "__main__":
    sys.exit(main())
