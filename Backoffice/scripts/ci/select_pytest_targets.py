#!/usr/bin/env python3
"""Map a git diff to pytest targets so CI does not run the full suite.

Modes
-----
skip      The diff has nothing that can change behaviour (CSS, templates, docs, assets).
selected  Run only the test files that match the changed paths.
smoke     Run the curated smoke/critical suite (``SMOKE_TARGETS``: app boot, critical routes,
          plugin contract) plus any mapped tests. Chosen when (OPS-3):
          * dependency / image / migration / config / conftest / shared-fixture files change
            (``is_smoke_trigger``) - these can break everything while mapping to no test, or
          * changed ``app/`` / ``config/`` / ``plugins/`` Python maps to no test at all
            (never silently skipped).

There is no full-suite fallback here — that takes too long for a PR. The full suite (plus coverage)
runs nightly in ``.github/workflows/nightly-tests.yml``.

Usage (from repo root or Backoffice/):
    python Backoffice/scripts/ci/select_pytest_targets.py --base-ref "$BASE"
    python Backoffice/scripts/ci/select_pytest_targets.py --base-ref "$BASE" --github-output
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve()
BACKOFFICE_ROOT = SCRIPT_PATH.parents[2]
REPO_ROOT = BACKOFFICE_ROOT.parent

WORKFLOW_PATH = ".github/workflows/backoffice-ci.yml"
SELECTOR_TEST = "tests/unit/test_scripts/test_select_pytest_targets.py"

IGNORE_SUFFIXES = frozenset(
    {
        ".md",
        ".css",
        ".scss",
        ".map",
        ".svg",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".ico",
        ".woff",
        ".woff2",
        ".ttf",
        ".eot",
        ".html",
        ".jinja",
        ".j2",
        ".po",
        ".pot",
        ".mo",
        ".json",
        ".txt",
        ".yml",
        ".yaml",
        ".toml",
        ".cfg",
        ".ini",
        ".xml",
        ".idml",
        ".docx",
        ".xlsx",
        ".xls",
        ".csv",
    }
)

RENDER_PREFIXES = (
    "plugins/ifrc/pb_progress/",
    "plugins/upr/",
    "plugins/fdrs/",
)

# Smoke / critical suite: boots the app factory, hits the critical admin/focal/public routes and
# runs the plugin contract. Missing files are dropped, so renames never make the selector fail.
SMOKE_TARGETS = (
    "tests/unit/test_app/test_app_init.py",
    "tests/unit/test_app/test_bootstrap.py",
    "tests/integration/test_critical_routes_admin.py",
    "tests/integration/test_critical_routes_focal.py",
    "tests/integration/test_public_routes.py",
    "tests/unit/test_plugins/test_plugin_contract.py",
)

# Infrastructure files that can break every test but map to no test by name.
SMOKE_TRIGGER_NAMES = frozenset(
    {
        "Dockerfile",
        ".dockerignore",
        "entrypoint.sh",
        "sshd_config",
        "pytest.ini",
        "conftest.py",
        "shared_fixtures.py",
        "db_safety.py",
        "run.py",
    }
)
SMOKE_TRIGGER_PREFIXES = ("migrations/", "config/", "docker/")
# Python that must never map to "nothing": changed files here without a matching test run smoke.
MUST_BE_TESTED_PREFIXES = ("app/", "config/", "plugins/")

# DB-free AI / upload guards (CI job ``ai-guards``; ``--noconftest``). Keep in
# sync with files on disk; ``TestDbFreeGuards`` asserts every path exists.
DB_FREE_GUARD_TESTS = (
    "tests/unit/test_plugins/test_plugin_upload_scanning.py",
    "tests/unit/test_routes/test_app_upload_scanning.py",
    "tests/unit/test_services/test_ai_permission_epoch_wiring.py",
    "tests/unit/test_services/test_ai_runtime_hardening.py",
    "tests/unit/test_utils/test_file_scanning.py",
    "tests/unit/test_services/test_ai_history_safety.py",
    "tests/unit/test_utils/test_ai_pricing.py",
    "tests/unit/test_utils/test_ai_source_trust.py",
    "tests/unit/test_services/test_ai_dev_map_paths.py",
    "tests/unit/test_services/test_ai_regression_runner.py",
    "tests/unit/test_services/test_ai_ws_docs_qa.py",
)

# Dedicated tests for infrastructure files (added on top of the smoke suite).
INFRA_EXTRA_TESTS = {
    "Dockerfile": ("tests/unit/test_app/test_container_hardening.py",),
    "entrypoint.sh": ("tests/unit/test_app/test_container_hardening.py",),
    "sshd_config": ("tests/unit/test_app/test_container_hardening.py",),
    "docker/": ("tests/unit/test_app/test_container_hardening.py",),
    "migrations/": ("tests/unit/test_scripts/test_check_alembic_single_head.py",),
    "tests/shared_fixtures.py": ("tests/unit/test_utils/test_db_safety_guard.py",),
    "tests/db_safety.py": ("tests/unit/test_utils/test_db_safety_guard.py",),
}


@dataclass(frozen=True)
class PytestPlan:
    mode: str
    targets: tuple[str, ...]
    reason: str
    needs_render_libs: bool

    @property
    def skip(self) -> bool:
        return self.mode == "skip"


def _posix(path: str | Path) -> str:
    posix = str(path).replace("\\", "/")
    if posix.startswith("./"):
        return posix[2:]
    return posix


def to_backoffice_rel(raw: str) -> str | None:
    """Return a Backoffice-relative posix path, or a sentinel for repo CI files."""
    posix = _posix(raw)
    if posix == WORKFLOW_PATH:
        return WORKFLOW_PATH
    prefix = "Backoffice/"
    if posix.startswith(prefix):
        return posix[len(prefix) :]
    if posix.startswith("backoffice/"):
        return posix[len("backoffice/") :]
    return None


def is_pytest_file(rel: str) -> bool:
    """True for pytest modules, not scripts that merely start with ``test_``."""
    name = Path(rel).name
    if not name.endswith(".py"):
        return False
    if not (name.startswith("test_") or name.endswith("_test.py")):
        return False
    parts = Path(rel).parts
    return "tests" in parts


def is_smoke_trigger(rel: str) -> bool:
    """True for files that can break the whole app/test run without mapping to a test (OPS-3)."""
    name = Path(rel).name
    if name.startswith("requirements") and name.endswith(".txt"):
        return True
    if name in SMOKE_TRIGGER_NAMES:
        return True
    return rel.startswith(SMOKE_TRIGGER_PREFIXES)


def _infra_extra_tests(rel: str) -> tuple[str, ...]:
    extras: list[str] = []
    for key, tests in INFRA_EXTRA_TESTS.items():
        if rel == key or (key.endswith("/") and rel.startswith(key)):
            extras.extend(tests)
    return tuple(extras)


def _loose_name_matches(rel: str, test_files: list[Path], root: Path) -> set[str]:
    """Fallback for unmapped Python: any test module whose name contains the changed module's stem."""
    stem = Path(rel).stem
    if len(stem) < 4 or stem == "__init__":
        return set()
    needle = f"test_{stem}"
    return {
        _posix(path.relative_to(root))
        for path in test_files
        if needle in path.name or f"{stem}_test" in path.name
    }


def is_ignorable(rel: str) -> bool:
    if rel == WORKFLOW_PATH or is_pytest_file(rel):
        return False
    suffix = Path(rel).suffix.lower()
    if suffix in IGNORE_SUFFIXES:
        return True
    # Static / template trees never have a pytest counterpart worth running.
    if rel.startswith("app/static/") or rel.startswith("app/templates/"):
        return True
    if "/static/" in rel and not rel.endswith(".py"):
        return True
    return False


def _iter_existing_tests(root: Path) -> list[Path]:
    found: list[Path] = []
    for base in ("tests", "plugins"):
        directory = root / base
        if not directory.is_dir():
            continue
        for path in directory.rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            name = path.name
            if name.startswith("test_") or name.endswith("_test.py"):
                found.append(path)
    return found


def _name_candidates(rel: str) -> set[str]:
    path = Path(rel)
    stem = path.stem
    names = {f"test_{stem}.py"}
    parts = path.with_suffix("").parts
    if parts and parts[0] == "app" and len(parts) >= 3:
        names.add(f"test_{'_'.join(parts[2:])}.py")
        names.add(f"test_{'_'.join(parts[1:])}.py")
    if parts and parts[0] == "scripts" and len(parts) >= 2:
        names.add(f"test_{stem}.py")
        names.add("test_scripts_layout.py")
    return names


# plugin.py / routes.py / metadata are setup + settings wiring. Mapping those
# to plugins/<id>/tests or visuals/tests pulls Excel/render suites that need
# fixtures the Actions checkout does not ship.
CORE_PLUGIN_FILENAMES = frozenset({"plugin.py", "routes.py", "__init__.py", "metadata.py"})


def _existing_rel(root: Path, rel: str) -> str | None:
    return rel if (root / rel).is_file() else None


def _plugin_unit_targets(plugin: str, filename: str, root: Path) -> set[str]:
    """Unit tests for first-party plugin metadata, plugin class, and HTTP routes."""
    targets: set[str] = set()
    meta = _existing_rel(root, "tests/unit/test_plugins/test_plugin_metadata.py")
    if meta and filename in CORE_PLUGIN_FILENAMES:
        targets.add(meta)

    if filename in {"plugin.py", "__init__.py"}:
        match = _existing_rel(root, f"tests/unit/test_plugins/test_{plugin}_plugin.py")
        if match:
            targets.add(match)
    return targets


def _plugin_targets(rel: str, root: Path, test_files: list[Path]) -> set[str]:
    parts = Path(rel).parts
    if len(parts) < 2 or parts[0] != "plugins":
        return set()

    filename = parts[-1]
    if len(parts) == 2 and filename == "metadata.py":
        return _plugin_unit_targets("metadata", filename, root)

    plugin = parts[1]
    if plugin.endswith(".py"):
        return set()

    if filename in CORE_PLUGIN_FILENAMES:
        return _plugin_unit_targets(plugin, filename, root)

    names = _name_candidates(rel)
    prefix = ("plugins", plugin)
    hits = {
        _posix(path.relative_to(root))
        for path in test_files
        if path.relative_to(root).parts[:2] == prefix and path.name in names
    }

    if hits:
        return hits
    targets: set[str] = set()
    for extra in (
        Path("plugins") / plugin / "tests",
        Path("plugins") / plugin / "visuals" / "tests",
    ):
        if (root / extra).is_dir():
            targets.add(_posix(extra))
    plugin_app_tests = root / "tests" / "unit" / "test_plugins"
    if plugin_app_tests.is_dir():
        for path in plugin_app_tests.glob(f"test_{plugin}*.py"):
            targets.add(_posix(path.relative_to(root)))
    return targets


# Runtime half of the plugin contract. Any Python change to a plugin, the plugin loader or the
# starter package runs these, so a plugin without a resolvable settings page cannot merge.
PLUGIN_CONTRACT_TESTS = (
    "tests/unit/test_plugins/test_plugin_contract.py",
    "tests/unit/test_plugins/test_plugin_route_access.py",
    "tests/unit/test_plugins/test_plugin_entry_form_asset_access.py",
    "tests/unit/test_plugins/test_first_party_plugins.py",
)
PLUGIN_CONTRACT_PREFIXES = ("plugins/", "app/plugins/", "app/sample_plugin_package/")


def _plugin_contract_targets(rel: str, root: Path) -> set[str]:
    if not rel.endswith(".py") or is_pytest_file(rel):
        return set()
    if not (rel.startswith(PLUGIN_CONTRACT_PREFIXES) or rel == "scripts/ci/check_plugin_contract.py"):
        return set()
    return {t for t in PLUGIN_CONTRACT_TESTS if (root / t).is_file()}


def map_changed_file(rel: str, root: Path, test_files: list[Path]) -> set[str]:
    if not rel:
        return set()
    if rel == WORKFLOW_PATH or rel == "scripts/ci/select_pytest_targets.py":
        return {SELECTOR_TEST} if (root / SELECTOR_TEST).is_file() else set()
    full = root / rel
    if is_pytest_file(rel):
        return {_posix(rel)} if full.is_file() else set()

    hits: set[str] = set()
    # Plugin paths use plugin-scoped mapping only. A global stem match would
    # pair every routes.py with plugins/upr/tests/test_routes.py.
    if not rel.startswith("plugins/"):
        names = _name_candidates(rel)
        hits = {
            _posix(path.relative_to(root))
            for path in test_files
            if path.name in names
        }
    hits.update(_plugin_targets(rel, root, test_files))
    hits.update(_plugin_contract_targets(rel, root))
    if rel.startswith("scripts/") and not rel.startswith("scripts/ci/"):
        layout = root / "tests" / "unit" / "test_scripts" / "test_scripts_layout.py"
        if layout.is_file():
            hits.add("tests/unit/test_scripts/test_scripts_layout.py")
    return hits


def _substantive_rels(base_ref: str) -> set[str] | None:
    """Backoffice-relative paths whose diff is more than an import-path move.

    A rename that only rewrites ``app.utils`` / ``app.services`` / ``app.middleware``
    imports does not need the whole matching test file. Those files already
    contain failures that are independent of the move; selecting all of them
    turns a package move into a full-suite run.
    """
    try:
        diff = subprocess.check_output(
            [
                "git",
                "-C",
                str(REPO_ROOT),
                "diff",
                "-M",
                "--find-renames",
                "-U0",
                f"{base_ref}...HEAD",
            ],
            text=True,
        )
    except subprocess.CalledProcessError:
        return None

    substantive: set[str] = set()
    current: str | None = None
    current_hit = False

    def finish() -> None:
        nonlocal current, current_hit
        if current_hit and current:
            rel = to_backoffice_rel(current)
            if rel:
                substantive.add(rel)
        current = None
        current_hit = False

    for line in diff.splitlines():
        if line.startswith("diff --git "):
            finish()
            parts = line.split(" b/", 1)
            current = parts[1] if len(parts) == 2 else None
            continue
        if current is None or not (line.startswith("+") or line.startswith("-")):
            continue
        if line.startswith("+++") or line.startswith("---"):
            continue
        body = line[1:].strip()
        if not body or body.startswith(("#", '"""', "'''")):
            continue
        if any(token in body for token in ("app.utils", "app/utils", "app.services", "app.middleware")):
            continue
        current_hit = True
    finish()
    return substantive


def plan_pytest_run(
    changed_paths: list[str],
    root: Path | None = None,
    *,
    substantive_rels: set[str] | None = None,
) -> PytestPlan:
    """Decide skip vs selected from repo-relative changed paths."""
    root = root or BACKOFFICE_ROOT
    rels: list[str] = []
    for raw in changed_paths:
        mapped = to_backoffice_rel(raw)
        if mapped:
            rels.append(mapped)

    if not rels:
        return PytestPlan("skip", (), "No Backoffice files in the diff", False)

    # OPS-3: infrastructure files (requirements, Dockerfile, migrations, config, conftest, shared
    # fixtures...) always run the smoke suite, even though most are "ignorable" by suffix.
    smoke_triggers = [rel for rel in rels if is_smoke_trigger(rel)]

    actionable = [rel for rel in rels if not is_ignorable(rel)]
    if substantive_rels is not None:
        actionable = [rel for rel in actionable if rel in substantive_rels]
    if not actionable and not smoke_triggers:
        return PytestPlan("skip", (), "Diff is non-Python (templates/static/docs)", False)

    test_files = _iter_existing_tests(root)
    targets: set[str] = set()
    unmapped: list[str] = []
    for rel in actionable:
        hits = map_changed_file(rel, root, test_files)
        if not any((root / hit).exists() for hit in hits):
            hits = hits | _loose_name_matches(rel, test_files, root)
            if (
                not any((root / hit).exists() for hit in hits)
                and rel.endswith(".py")
                and rel.startswith(MUST_BE_TESTED_PREFIXES)
            ):
                unmapped.append(rel)
        targets.update(hits)

    run_smoke = bool(smoke_triggers or unmapped)
    reasons: list[str] = []
    if smoke_triggers:
        for rel in smoke_triggers:
            targets.update(_infra_extra_tests(rel))
        reasons.append("infrastructure change (" + ", ".join(sorted(smoke_triggers)[:5]) + ")")
    if unmapped:
        reasons.append("no matching tests for " + ", ".join(sorted(unmapped)[:5]))
    if run_smoke:
        targets.update(SMOKE_TARGETS)

    existing = tuple(
        sorted(t for t in targets if (root / t).exists())
    )
    needs_render = any(t.startswith(RENDER_PREFIXES) for t in existing)
    if run_smoke:
        if not existing:
            # Never exit green on "nothing to run" when something risky changed.
            raise SystemExit(
                "OPS-3: risky change but no smoke targets exist on disk: " + "; ".join(reasons)
            )
        return PytestPlan("smoke", existing, "Smoke suite: " + "; ".join(reasons), needs_render)
    if not existing:
        return PytestPlan(
            "skip",
            (),
            "Changed Python files have no matching tests",
            False,
        )

    return PytestPlan("selected", existing, "Mapped changed files to tests", needs_render)


def list_changed_files(base_ref: str | None, repo_root: Path | None = None) -> list[str]:
    repo_root = repo_root or REPO_ROOT
    if base_ref:
        cmd = [
            "git",
            "-C",
            str(repo_root),
            "diff",
            "--name-only",
            "--diff-filter=ACMR",
            f"{base_ref}...HEAD",
        ]
    else:
        staged = subprocess.check_output(
            ["git", "-C", str(repo_root), "diff", "--name-only", "--cached", "--diff-filter=ACMR"],
            text=True,
        )
        unstaged = subprocess.check_output(
            ["git", "-C", str(repo_root), "diff", "--name-only", "--diff-filter=ACMR"],
            text=True,
        )
        files = []
        seen: set[str] = set()
        for line in (staged + "\n" + unstaged).splitlines():
            path = line.strip()
            if path and path not in seen:
                seen.add(path)
                files.append(path)
        return files
    output = subprocess.check_output(cmd, text=True)
    return [line.strip() for line in output.splitlines() if line.strip()]


def _write_github_output(plan: PytestPlan) -> None:
    dest = os.environ.get("GITHUB_OUTPUT")
    if not dest:
        print("GITHUB_OUTPUT is not set", file=sys.stderr)
        sys.exit(2)
    with open(dest, "a", encoding="utf-8") as handle:
        handle.write(f"skip={'true' if plan.skip else 'false'}\n")
        handle.write(f"mode={plan.mode}\n")
        handle.write(f"needs_render_libs={'true' if plan.needs_render_libs else 'false'}\n")
        handle.write(f"reason={plan.reason}\n")
        handle.write(f"targets={' '.join(plan.targets)}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Select pytest targets from a git diff.")
    parser.add_argument(
        "--base-ref",
        default=None,
        metavar="SHA",
        help="Base commit to diff against (PR base or push before SHA).",
    )
    parser.add_argument(
        "--github-output",
        action="store_true",
        help="Append skip/mode/targets to $GITHUB_OUTPUT.",
    )
    parser.add_argument(
        "--print-db-free-guards",
        action="store_true",
        help="Print DB-free AI/upload guard test paths (space-separated) and exit.",
    )
    args = parser.parse_args(argv)

    if args.print_db_free_guards:
        print(" ".join(DB_FREE_GUARD_TESTS))
        return 0

    empty_base = (
        not args.base_ref
        or args.base_ref == "0000000000000000000000000000000000000000"
    )
    if args.base_ref and empty_base:
        # First push to a branch / unknown base: cannot map a diff, so run the smoke suite
        # rather than silently skipping (OPS-3) or running the full suite.
        smoke = tuple(sorted(t for t in SMOKE_TARGETS if (BACKOFFICE_ROOT / t).exists()))
        plan = PytestPlan(
            "smoke",
            smoke,
            "No base SHA available - running the smoke suite instead of a mapped selection",
            False,
        )
    else:
        try:
            changed = list_changed_files(args.base_ref)
        except subprocess.CalledProcessError as exc:
            print(f"git diff failed: {exc}", file=sys.stderr)
            return 2
        substantive = _substantive_rels(args.base_ref) if args.base_ref else None
        plan = plan_pytest_run(changed, substantive_rels=substantive)

    print(f"mode={plan.mode}")
    print(f"reason={plan.reason}")
    print(f"needs_render_libs={plan.needs_render_libs}")
    if plan.targets:
        print("targets:")
        for target in plan.targets:
            print(f"  {target}")
    if args.github_output:
        _write_github_output(plan)
    return 0


if __name__ == "__main__":
    sys.exit(main())
