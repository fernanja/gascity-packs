"""Hold `gc lint gascity` at its one known finding set (gc-pag2bh).

`gc lint gascity` walks every prompt template under the pack directory,
including the nested `gascity/roles` pack, and resolves `{{ template ... }}`
only from the fragment directories of the pack it was asked about. The roles
pack gets `gc-role-worker` from its own `[imports.gc] source = "../fragments"`;
`gascity/pack.toml` imports nothing, so linting the parent reports

    template: prompt:1:12: executing "prompt" at <{{template "gc-role-worker" .}}>:
    template "gc-role-worker" not defined

for each of the roles' prompt templates. Those prompts render correctly where
they are used (a city imports the roles pack, which brings the fragment), and
`gc lint gascity/roles` is clean; the same findings come from gc v1.5.1 and
from gascity main (edaf4e5f9, 2026-12-06). A parent that is linted inside a
city that composes the fragment pack reports none, which is why the failure
showed on the CI runner and not on the machine of whoever pushed.

So `.github/workflows/ci.yml` lints `gascity/fragments` and `gascity/roles`
in its loop and this test stands in for `gc lint gascity`:

* every roles prompt is reported, with exactly that message, and nothing else
  is reported: any other finding in the gascity pack (a formula, an order, a
  bd flag, a prompt outside roles/) fails here;
* when the linter learns to follow a nested pack's imports the findings
  disappear and this test fails too, so `gascity` goes back into the CI loop
  and this file is deleted in the same change.

The lint runs on a copy of the pack in a temporary directory, so a checkout
inside a city (a worker's worktree) sees the same findings as a runner.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
PACK_DIR = REPO_ROOT / "gascity"
ROLE_PROMPTS = "roles/agents/*/prompt.template.md"
MESSAGE = (
    'template: prompt:1:12: executing "prompt" at <{{template "gc-role-worker" .}}>: '
    'template "gc-role-worker" not defined'
)
# gc lint exits 0 when clean and 1 when it has findings; both are reports.
REPORTING_EXITS = (0, 1)


def gc_binary() -> str:
    pinned = os.environ.get("GC_TEST_BIN", "").strip() or shutil.which("gc") or ""
    if not pinned:
        pytest.skip("no gc binary; set GC_TEST_BIN or put gc on PATH")
    return pinned


def lint_copy_of_pack(gc_bin: str) -> dict:
    with tempfile.TemporaryDirectory(prefix="gascity-lint-") as tmp:
        # Resolved: on macOS the temporary directory is reached through a symlink
        # and gc reports the real path.
        copy = (Path(tmp) / "gascity").resolve()
        shutil.copytree(PACK_DIR, copy, symlinks=True)
        # A GC_* variable of the caller can name a city; lint must not see one.
        env = {k: v for k, v in os.environ.items() if not k.startswith("GC_")}
        proc = subprocess.run(
            [gc_bin, "lint", "gascity", "--json"],
            cwd=tmp,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        assert proc.returncode in REPORTING_EXITS, (
            f"gc lint exited {proc.returncode}, not a report.\n"
            f"stdout: {proc.stdout[:2000]}\nstderr: {proc.stderr[:2000]}"
        )
        report = json.loads(proc.stdout)
    packs = report.get("packs")
    assert isinstance(packs, list) and len(packs) == 1, packs
    assert packs[0].get("name") == "gascity", packs[0].get("name")
    # Paths come back absolute inside the temporary copy: make them relative to
    # the pack directory, the same form on every machine.
    findings = []
    for diag in packs[0].get("diagnostics") or []:
        path = Path(diag.get("path", ""))
        try:
            rel = path.resolve().relative_to(copy)
        except ValueError:
            rel = path
        findings.append((rel.as_posix(), diag.get("message", "")))
    return {"findings": sorted(findings)}


def test_gascity_lint_reports_only_the_roles_fragment_finding() -> None:
    observed = lint_copy_of_pack(gc_binary())["findings"]
    expected = sorted(
        (p.relative_to(PACK_DIR).as_posix(), MESSAGE) for p in PACK_DIR.glob(ROLE_PROMPTS)
    )
    assert expected, f"no prompt templates under {PACK_DIR / 'roles'}: this test is stale"

    new = [f for f in observed if f not in expected]
    assert not new, (
        "gc lint gascity reported findings beyond the known roles/gc-role-worker one "
        "(fix the pack):\n  " + "\n  ".join(f"{p}: {m}" for p, m in new)
    )
    gone = [f for f in expected if f not in observed]
    assert not gone, (
        "gc lint gascity no longer reports the known roles/gc-role-worker findings for:\n  "
        + "\n  ".join(p for p, _ in gone)
        + "\nThe linter now follows a nested pack's imports. Put `gascity` back in the "
        "lint loop of .github/workflows/ci.yml and delete this test in the same change."
    )
