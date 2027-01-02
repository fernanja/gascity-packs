from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest


FORMULAS = {
    "build-base",
    "build-basic",
    "build-basic-review",
    "build-from-convoy",
    "build-from-convoy-base",
    "build-from-decompose",
    "build-from-decompose-base",
    "build-from-plan",
    "build-from-plan-base",
    "build-from-requirements",
    "build-from-requirements-base",
    "build-from-review",
    "build-from-review-base",
    "code-review-base",
    "decomposition-base",
    "design-review",
    "do-work",
    "do-work-item",
    "fix-convoy",
    "fix-loop-base",
    "gap-analysis",
    "github-issue-fix",
    "github-issue-fix-base",
    "github-issue-fix-design-review-work",
    "github-issue-triage-base",
    "github-issue-triage",
    "github-pr-review",
    "implement",
    "implementation-base",
    "implementation-item-base",
    "planning-base",
    "publish",
    "review",
    "same-session-implement",
}

ROLE_AGENTS = {
    "design-author",
    "design-implementation-reviewer",
    "design-test-risk-reviewer",
    "gap-analyst",
    "implementation-reviewer",
    "implementation-worker",
    "issue-triager",
    "publisher",
    "requirements-planner",
    "review-synthesizer",
    "run-operator",
    "task-decomposer",
}

CATALOG_FORMULAS = {
    "build-basic",
    "build-from-convoy",
    "build-from-decompose",
    "build-from-plan",
    "build-from-requirements",
    "build-from-review",
    "design-review",
    "gap-analysis",
    "github-issue-fix",
    "github-issue-triage",
    "github-pr-review",
    "implement",
    "review",
}

BUILD_BASE_STEPS = [
    "prepare",
    "requirements",
    "plan",
    "plan-review",
    "decompose",
    "implement",
    "implement-same-session",
    "summarize-implementation",
    "review",
    "finalize",
    "publish",
]

BUILD_FROM_REVIEW_STEPS = {
    "review-body",
    "prepare-review",
    "review",
    "repair-review",
    "decide-repair",
    "finalize",
    "publish",
}

BUILD_FROM_CONVOY_STEPS = BUILD_FROM_REVIEW_STEPS | {
    "planning-body",
    "prepare-convoy",
    "implement",
    "implement-same-session",
}

BUILD_FROM_DECOMPOSE_STEPS = BUILD_FROM_CONVOY_STEPS | {
    "prepare-decompose",
    "decompose",
}

BUILD_FROM_PLAN_STEPS = BUILD_FROM_DECOMPOSE_STEPS | {
    "prepare-plan",
    "plan",
    "plan-review",
}

BUILD_FROM_REQUIREMENTS_STEPS = BUILD_FROM_PLAN_STEPS | {
    "prepare-requirements",
    "requirements",
}

# gc-2ua7i: a failed planning step stops a build-from-* build before anything
# is implemented, and a failed review gate stops it before review. The steps
# before the implementation drain are members of the `planning-body` scope;
# prepare-review, review, repair-review and decide-repair are members of
# `review-body` (gc-2n9i3: repair-review launches the fix loop and closes;
# decide-repair is blocked on the loop root and records the outcome). The
# drains need `planning-body` and belong to neither scope; `finalize` needs
# `review-body` and `publish` needs `finalize`.
BUILD_PLANNING_BODY = "planning-body"
BUILD_REVIEW_BODY = "review-body"
BUILD_SCOPE_BODIES = {
    BUILD_PLANNING_BODY: {
        "gc.kind": "scope",
        "gc.scope_name": "build-planning",
        "gc.scope_role": "body",
    },
    BUILD_REVIEW_BODY: {
        "gc.kind": "scope",
        "gc.scope_name": "build-review",
        "gc.scope_role": "body",
    },
}
BUILD_DRAIN_STEPS = {"implement", "implement-same-session"}
BUILD_REVIEW_SCOPE_STEPS = {"prepare-review", "review", "repair-review", "decide-repair"}
BUILD_UNSCOPED_STEPS = BUILD_DRAIN_STEPS | {"finalize", "publish"}
BUILD_SCOPE_KEYS = ("gc.scope_ref", "gc.scope_role", "gc.on_fail")
BUILD_FROM_FAMILY = (
    "build-from-review-base",
    "build-from-convoy-base",
    "build-from-decompose-base",
    "build-from-plan-base",
    "build-from-requirements-base",
    "build-from-review",
    "build-from-convoy",
    "build-from-decompose",
    "build-from-plan",
    "build-from-requirements",
)
# Entrypoints that start at review: no planning steps and no drain.
BUILD_FROM_REVIEW_ONLY = {"build-from-review-base", "build-from-review"}


def build_step_scope(step_id: str) -> str | None:
    """Scope body a build-from-* step must be a member of, or None."""
    if step_id in BUILD_SCOPE_BODIES or step_id in BUILD_UNSCOPED_STEPS:
        return None
    if step_id in BUILD_REVIEW_SCOPE_STEPS:
        return BUILD_REVIEW_BODY
    return BUILD_PLANNING_BODY


# (formula, gate step) -> (scope name in the gate doc, rows the rendered gate
# doc must carry as (gc.failure_class, gc.restart.entrypoint)).
BUILD_GATE_RESTART_ROWS = {
    ("build-from-requirements", "prepare-requirements"): ("planning", [
        ("requirements_inputs_invalid", "build-from-requirements"),
    ]),
    ("build-from-requirements", "prepare-plan"): ("planning", [
        ("requirements_not_approved", "build-from-requirements"),
    ]),
    ("build-from-plan", "prepare-plan"): ("planning", [
        ("requirements_not_approved", "build-from-plan"),
        ("requirements_artifact_invalid", "build-from-plan"),
        ("plan_inputs_invalid", "build-from-plan"),
    ]),
    ("build-from-plan", "prepare-decompose"): ("planning", [
        ("plan_review_not_approved", "build-from-plan"),
        ("plan_artifacts_missing", "build-from-plan"),
    ]),
    ("build-from-decompose", "prepare-decompose"): ("planning", [
        ("plan_artifact_invalid", "build-from-plan"),
        ("requirements_artifact_invalid", "build-from-plan"),
        ("plan_review_not_approved", "build-from-plan"),
        ("plan_artifacts_missing", "build-from-plan"),
    ]),
    ("build-from-plan", "prepare-convoy"): ("planning", [
        ("implementation_convoy_missing", "build-from-decompose"),
        ("implementation_convoy_invalid", "build-from-decompose"),
        ("implementation_already_complete", "build-from-review"),
    ]),
    ("build-from-convoy", "prepare-convoy"): ("planning", [
        ("implementation_convoy_missing", "build-from-decompose"),
        ("implementation_convoy_invalid", "build-from-decompose"),
        ("implementation_already_complete", "build-from-review"),
    ]),
    ("build-from-plan", "prepare-review"): ("review", [
        ("implementation_evidence_missing", "build-from-convoy"),
    ]),
    ("build-from-review", "prepare-review"): ("review", [
        ("implementation_evidence_missing", "build-from-convoy"),
        ("implementation_evidence_missing", "build-from-review"),
    ]),
}

METHODOLOGY_STAGE_CONTRACTS = {
    "planning-base": {
        "steps": ["prepare-planning", "requirements", "plan", "plan-review"],
        "target_required": False,
        "vars": {
            "artifact_root",
            "context_path",
            "requirements_path",
            "plan_path",
            "interaction_mode",
            "review_mode",
        },
    },
    "decomposition-base": {
        "steps": ["decompose"],
        "target_required": False,
        "vars": {"context_path", "plan_path", "decomposition_path"},
    },
    "implementation-base": {
        "steps": ["prepare-worktree", "implement", "close-source-anchor"],
        "target_required": True,
        "vars": {"context_path", "implementation_target", "summary_path", "push", "open_pr"},
    },
    "implementation-item-base": {
        "steps": ["implement-item"],
        "target_required": True,
        "vars": {"context_path", "implementation_target", "push", "open_pr"},
    },
    "code-review-base": {
        "steps": ["validate-context", "write-report"],
        "target_required": False,
        "vars": {
            "context_path",
            "subject_path",
            "report_path",
            "interaction_mode",
            "review_mode",
        },
        "mode": "report",
    },
    "fix-loop-base": {
        "steps": ["fix-body", "plan-fixes", "apply-fixes", "re-review"],
        "target_required": False,
        "vars": {
            "context_path",
            "findings_path",
            "implementation_formula",
            "implementation_target",
            "code_review_formula",
            "max_iterations",
            "review_verification_scope",
            "push",
            "open_pr",
        },
    },
}

METHODOLOGY_FORMULA_VARS = {
    "planning_formula": "planning-base",
    "decomposition_formula": "decomposition-base",
    "implementation_formula": "implement",
    "implementation_item_formula": "do-work-item",
    "code_review_formula": "review",
    "review_fix_formula": "fix-loop-base",
}

# Closed methodology metadata vocabulary; values outside these sets are
# contract violations (GC-METH-BR-034).
METHODOLOGY_METADATA_VOCABULARY = {
    "allowed_drain_policies": {"separate", "same-session"},
    "implementation_strategy": {"drain", "convoy-step"},
    "interaction_modes": {"interactive", "autonomous", "headless"},
    "review_modes": {"report", "agent", "interactive"},
}

# Top-level build formulas that must declare [metadata.gc.methodology]
# (GC-METH-BR-033), keyed by formula name -> pack dir relative to packs root.
TOP_LEVEL_BUILD_FORMULA_PACKS = {
    "build-base": "gascity",
    "build-basic": "gascity",
    "compound-build": "compound-engineering",
    "superpowers-build": "superpowers",
    "bmad-build": "bmad",
    "gstack-build": "gstack",
}

# Mode selector vars and their pinned defaults per formula
# (GC-METH-BR-019..024). github-issue-fix-base interaction_mode defaults empty
# because the snapshot step normalizes it from the backward-compatible `mode`
# alias into workflow root metadata gc.var.interaction_mode.
MODE_VAR_DEFAULTS = {
    "build-base": {"interaction_mode": "interactive", "review_mode": "agent"},
    "build-basic": {"interaction_mode": "interactive", "review_mode": "agent"},
    "planning-base": {"interaction_mode": "interactive", "review_mode": "report"},
    "code-review-base": {"interaction_mode": "autonomous", "review_mode": "report"},
    "review": {"interaction_mode": "autonomous", "review_mode": "report"},
    "github-issue-fix-base": {"interaction_mode": "", "review_mode": "agent"},
    "github-pr-review": {"interaction_mode": "interactive", "review_mode": "report"},
}

BUILD_ARTIFACT_CHECK_SCRIPT = "../assets/scripts/checks/build-artifact-valid.sh"

# Agents pre-run the gate from the rig root; this resolves the same pinned-pack
# script gc's parser picks (last formula layer that ships it), gc-yrouy.
MANUAL_BUILD_ARTIFACT_CHECK_COMMAND = (
    "GC_BEAD_ID=<claimed-step-id> "
    '"$(gc formula list --json | python3 -c \'import json,os,sys; c=[os.path.join(os.path.dirname(p),"assets/scripts/checks/build-artifact-valid.sh") for p in json.load(sys.stdin)["search_paths"]]; print([p for p in c if os.path.isfile(p)][-1])\')"'
)

CI_GATE_CHECK_TIMEOUT = "2m"

# Per-gate overrides of (script, timeout) for gates whose formula wires a
# stricter check than the shared BUILD_ARTIFACT_CHECK_SCRIPT / "5m" default.
BUILD_ARTIFACT_GATE_CHECK_OVERRIDES = {
    ("review", "write-report"): ("../assets/scripts/checks/preflight-evidence-valid.sh", "20m"),
    # The steps that end implementation chain the artifact gate with the
    # CI-green handoff gate (gc-68exu).
    # A GitHub outage holds the rig's one-at-a-time dispatcher for the whole
    # check timeout, and the gate itself takes seconds: two minutes, not five.
    ("implementation-base", "implement"): ("../assets/scripts/checks/implementation-handoff-valid.sh", CI_GATE_CHECK_TIMEOUT),
    ("do-work", "implement"): ("../assets/scripts/checks/implementation-handoff-valid.sh", CI_GATE_CHECK_TIMEOUT),
    ("implementation-item-base", "implement-item"): ("../assets/scripts/checks/implementation-handoff-valid.sh", CI_GATE_CHECK_TIMEOUT),
    ("do-work-item", "implement-item"): ("../assets/scripts/checks/implementation-handoff-valid.sh", CI_GATE_CHECK_TIMEOUT),
}

# Steps that hand a commit to review close on a recorded local commit, with CI
# deferred to publish (gc-68exu, reorganised by gc-gef2p8 as reviewer-first):
# formula -> step -> (check script, step doc).
CI_GREEN_HANDOFF_STEPS = {
    ("implementation-base", "implement"): ("implementation-handoff-valid.sh", "implementation-base/implement.md"),
    ("do-work", "implement"): ("implementation-handoff-valid.sh", "do-work/implement.md"),
    ("implementation-item-base", "implement-item"): (
        "implementation-handoff-valid.sh",
        "implementation-item-base/implement-item.md",
    ),
    ("do-work-item", "implement-item"): ("implementation-handoff-valid.sh", "do-work-item/implement-item.md"),
    ("fix-loop-base", "apply-fixes"): ("handoff-commit-ancestor.sh", "fix-loop-base/apply-fixes.md"),
}
# `gh` ignores SIGALRM, so the wrapper forks and terminates it (GNU timeout is
# not installed on macOS).
BOUNDED_CI_WAIT_PERL = (
    '$t=shift; $p=fork; exec @ARGV unless $p; $SIG{ALRM}=sub{kill "TERM",$p; exit 124}; '
    "alarm $t; waitpid $p,0; exit($? & 127 ? 128+($? & 127) : $?>>8)"
)
BOUNDED_CI_WAIT_COMMAND = f"`perl -e '{BOUNDED_CI_WAIT_PERL}' 1500 gh pr checks <number> --watch --interval 30`"
# The fix loop watches the exact run for the pushed head instead of polling
# every check on the pull request (gc-3mkjc), under the same wrapper.
BOUNDED_RUN_WAIT_COMMAND = f"`perl -e '{BOUNDED_CI_WAIT_PERL}' 1500 gh run watch <run-id> --exit-status`"
HARD_FAILURE_CLOSE_COMMAND = (
    '`gc bd update "<claimed-step-id>" --set-metadata gc.outcome=fail --set-metadata gc.failure_class=hard '
    '--set-metadata "gc.failure_reason='
)
MANUAL_PR_CI_GREEN_COMMAND = (
    "GC_BEAD_ID=<claimed-step-id> "
    '"$(gc formula list --json | python3 -c \'import json,os,sys; c=[os.path.join(os.path.dirname(p),"assets/scripts/checks/pr-ci-green.sh") for p in json.load(sys.stdin)["search_paths"]]; print([p for p in c if os.path.isfile(p)][-1])\')"'
)
MANUAL_HANDOFF_ANCESTOR_COMMAND = (
    "GC_BEAD_ID=<claimed-step-id> "
    '"$(gc formula list --json | python3 -c \'import json,os,sys; c=[os.path.join(os.path.dirname(p),"assets/scripts/checks/handoff-commit-ancestor.sh") for p in json.load(sys.stdin)["search_paths"]]; print([p for p in c if os.path.isfile(p)][-1])\')"'
)

# One produce attempt plus two bounded schema-repair attempts per artifact stage.
BUILD_ARTIFACT_GATE_MAX_ATTEMPTS = 3

# Input gates (gcas-6ut42h): the first step of an entrypoint that consumes an
# approved artifact validates it with the same gate script, one attempt. The
# gate keeps gc.on_fail=abort_scope: with max_attempts = 1 there is no
# re-spawned attempt bead for the engine to copy that key onto. The overrides
# of these steps in the next base up carry no check: there the artifact was
# produced and validated in the same workflow.
BUILD_INPUT_VALIDATION_GATES = {
    ("build-from-plan-base", "prepare-plan"): (
        "gc.build.requirements.v1",
        "gc.var.requirements_path,gc.build.requirements_path",
    ),
    ("build-from-decompose-base", "prepare-decompose"): (
        "gc.build.plan.v1",
        "gc.var.plan_path,gc.build.plan_path",
    ),
}
BUILD_INPUT_GATE_MAX_ATTEMPTS = 1
BUILD_INPUT_GATE_STEPS = {step_id for _formula, step_id in BUILD_INPUT_VALIDATION_GATES}

# Producer stages whose artifact may leave a requirement uncovered only with a
# permit quoting the requirements artifact (gc-gdyaz). The switch travels as
# step metadata so the rule and the step text that explains it install together.
COVERAGE_PERMIT_STEPS = {
    ("build-from-plan-base", "plan"): "build-from-plan-base/plan.md",
    ("do-work", "implement"): "do-work/implement.md",
    ("do-work-item", "implement-item"): "do-work-item/implement-item.md",
    ("implementation-base", "implement"): "implementation-base/implement.md",
    ("implementation-item-base", "implement-item"): "implementation-item-base/implement-item.md",
}
COVERAGE_PERMIT_REQUIREMENTS = (
    "# Requirements\n\n"
    "- **AC-1:** the guard rejects a team-less item.\n"
    "- **AC-2:** after merge the alerts auto-close. The mayor checks this\n"
    "  post-merge; it is not a worker AC.\n"
)
COVERAGE_PERMIT_QUOTE = "The mayor checks this post-merge; it is not a worker AC."


def coverage_permit_plan(permit: str | None, *, status: str = "approved") -> str:
    permit_line = f"      permit: {json.dumps(permit)}\n" if permit is not None else ""
    sections = "\n\n".join(
        f"## {name}\n\n{name} content."
        for name in ("Current System", "Proposed Implementation", "Non-Goals", "Verification")
    )
    return (
        "---\n"
        "schema: gc.build.plan.v1\n"
        "workflow:\n  id: root\n  formula: build-from-plan\n"
        "methodology:\n  pack: gascity\n  name: build-from-plan\n"
        "producer:\n  formula: build-from-plan\n  stage: plan\n  attempt: 1\n"
        f"status: {status}\n"
        "trace:\n"
        "  upstream:\n"
        "    - path: requirements.md\n"
        "      hash: sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n"
        "      ids: [AC-1, AC-2]\n"
        "  coverage:\n"
        "    - id: AC-1\n      status: covered\n"
        "    - id: AC-2\n      status: deferred\n      rationale: Observable only after merge.\n"
        f"{permit_line}"
        "---\n\n"
        "## Summary\n\n| ID | Status |\n| --- | --- |\n| AC-1 | covered |\n| AC-2 | deferred |\n\n"
        f"{sections}\n"
    )

REQUIREMENTS_GATE = (
    "gc.build.requirements.v1",
    "gc.build.requirements_path,gc.var.requirements_path",
)
PLAN_GATE = ("gc.build.plan.v1", "gc.build.plan_path,gc.var.plan_path")
PLAN_REVIEW_GATE = (
    "gc.build.plan_review.v1",
    "gc.build.plan_review_path,gc.var.plan_review_path",
)
# gc-4yvjm7: build-basic and build-base record the plan review under the key
# their decompose step reads, so the gate looks there first.
FULL_BUILD_PLAN_REVIEW_GATE = (
    "gc.build.plan_review.v1",
    "gc.build.plan_review_report_path,gc.build.plan_review_path,gc.var.plan_review_path",
)
DECOMPOSITION_GATE = (
    "gc.build.decomposition.v1",
    "gc.build.decomposition_path,gc.var.decomposition_path",
)
REVIEW_REPORT_GATE = (
    "gc.build.review.v1",
    "gc.build.review_report_path,gc.var.report_path",
)
FIX_LOOP_REVIEW_GATE = ("gc.build.review.v1", "gc.build.review_report_path")
BUILD_REVIEW_GATE = ("gc.build.review.v1", "gc.build.review_report_path")
FINAL_REPORT_GATE = ("gc.build.final-report.v1", "gc.build.final_report_path")
ROOT_IMPLEMENTATION_SUMMARY_GATE = (
    "gc.build.implementation-summary.v1",
    "gc.build.implementation_summary_path",
)
ITEM_SUMMARY_GATE = (
    "gc.build.implementation-summary.v1",
    "gc.implementation.summary_path,gc.build.implementation_summary_path,gc.var.summary_path",
)
AGGREGATE_SUMMARY_GATE = (
    "gc.build.implementation-summary.v1",
    "gc.implementation.summary_path,gc.var.summary_path",
)

# Producer stages that must keep an explicit build-artifact validation gate.
# Losing a row, the check wiring, or the repair bound is a contract regression.
BUILD_ARTIFACT_VALIDATION_GATES = {
    ("build-base", "requirements"): REQUIREMENTS_GATE,
    ("build-base", "plan"): PLAN_GATE,
    ("build-base", "plan-review"): FULL_BUILD_PLAN_REVIEW_GATE,
    ("build-base", "decompose"): DECOMPOSITION_GATE,
    ("build-base", "summarize-implementation"): ROOT_IMPLEMENTATION_SUMMARY_GATE,
    ("build-base", "review"): BUILD_REVIEW_GATE,
    ("build-base", "finalize"): FINAL_REPORT_GATE,
    ("planning-base", "requirements"): REQUIREMENTS_GATE,
    ("planning-base", "plan"): PLAN_GATE,
    ("decomposition-base", "decompose"): DECOMPOSITION_GATE,
    ("code-review-base", "write-report"): REVIEW_REPORT_GATE,
    ("review", "write-report"): REVIEW_REPORT_GATE,
    ("fix-loop-base", "re-review"): FIX_LOOP_REVIEW_GATE,
    ("implementation-base", "implement"): ITEM_SUMMARY_GATE,
    ("do-work", "implement"): ITEM_SUMMARY_GATE,
    ("implementation-item-base", "implement-item"): ITEM_SUMMARY_GATE,
    ("do-work-item", "implement-item"): ITEM_SUMMARY_GATE,
    ("implement", "summarize"): AGGREGATE_SUMMARY_GATE,
    # Concrete and continuation overrides replace base steps wholesale
    # (mergeSteps replaces by ID), so every producer override must
    # re-declare its gate instead of assuming inheritance.
    ("build-basic", "requirements"): REQUIREMENTS_GATE,
    ("build-basic", "plan"): PLAN_GATE,
    ("build-basic", "plan-review"): FULL_BUILD_PLAN_REVIEW_GATE,
    ("build-basic", "decompose"): DECOMPOSITION_GATE,
    ("build-basic-review", "{target}"): BUILD_REVIEW_GATE,
    ("build-basic", "finalize"): FINAL_REPORT_GATE,
    ("build-from-requirements-base", "requirements"): REQUIREMENTS_GATE,
    ("build-from-plan-base", "plan"): PLAN_GATE,
    ("build-from-plan-base", "plan-review"): PLAN_REVIEW_GATE,
    ("build-from-decompose-base", "decompose"): DECOMPOSITION_GATE,
    ("build-from-review-base", "review"): BUILD_REVIEW_GATE,
    ("build-from-review-base", "finalize"): FINAL_REPORT_GATE,
}

THIRD_PARTY_BUILD_PACKS = {
    "compound-engineering": {
        "formula": "compound-build",
        "base_import_binding": "gc",
        "base_import_source": "../gascity",
        "vendor": "compound-engineering-plugin",
        "upstream": "https://github.com/EveryInc/compound-engineering-plugin",
        "commit": "b6250490bec4c0488d68ad66d72bd99f6edb95fd",
        "implementation_target": "compound-engineering.ce-work",
        "planning_formula": "compound-planning",
        "decomposition_formula": "compound-decomposition",
        "implementation_entry_formula": "compound-implementation",
        "implementation_formula": "compound-work",
        "implementation_item_formula": "compound-work-item",
        "code_review_entry_formula": "compound-review",
        "review_fix_formula": "compound-fix-loop",
        "skills": {
            "requirements": "ce-brainstorm",
            "plan": "ce-plan",
            "implement": "ce-work",
            "review": "ce-code-review",
            "finalize": "ce-compound",
        },
        "expansions": {
            "plan-review": "compound-plan-review",
            "review": "compound-code-review",
            "finalize": "compound-resolution",
        },
        "review_expansion": "compound-code-review",
        "gap_analysis_target": "compound-engineering.ce-coherence-reviewer",
        "review_fix_asset": "assets/workflows/compound-code-review/{target}.apply-review-findings.md",
        "persona_assets": {
            "ce-architecture-strategist.md",
            "ce-adversarial-reviewer.md",
            "ce-agent-native-reviewer.md",
            "ce-api-contract-reviewer.md",
            "ce-coherence-reviewer.md",
            "ce-correctness-reviewer.md",
            "ce-data-migration-reviewer.md",
            "ce-deployment-verification-agent.md",
            "ce-feasibility-reviewer.md",
            "ce-julik-frontend-races-reviewer.md",
            "ce-learnings-researcher.md",
            "ce-maintainability-reviewer.md",
            "ce-performance-reviewer.md",
            "ce-pr-comment-resolver.md",
            "ce-previous-comments-reviewer.md",
            "ce-project-standards-reviewer.md",
            "ce-reliability-reviewer.md",
            "ce-scope-guardian-reviewer.md",
            "ce-security-reviewer.md",
            "ce-swift-ios-reviewer.md",
            "ce-testing-reviewer.md",
        },
    },
    "superpowers": {
        "formula": "superpowers-build",
        "base_import_binding": "gc",
        "base_import_source": "../gascity",
        "vendor": "superpowers",
        "upstream": "https://github.com/obra/superpowers",
        "commit": "6fd4507659784c351abbd2bc264c7162cfd386dc",
        "implementation_target": "superpowers.implementer",
        "planning_formula": "superpowers-planning",
        "decomposition_formula": "superpowers-decomposition",
        "implementation_entry_formula": "superpowers-implementation",
        "implementation_formula": "superpowers-development",
        "implementation_item_formula": "superpowers-development-item",
        "code_review_entry_formula": "superpowers-review",
        "review_fix_formula": "superpowers-fix-loop",
        "skills": {
            "requirements": "brainstorming",
            "plan": "writing-plans",
            "implement": "executing-plans",
            "review": "requesting-code-review",
            "finalize": "finishing-a-development-branch",
        },
        "expansions": {
            "requirements": "superpowers-brainstorming",
            "plan-review": "superpowers-plan-review",
            "review": "superpowers-code-review",
        },
        "review_expansion": "superpowers-code-review",
        "code_review_entry_expand_vars": {
            "artifact_path_keys": "gc.build.code_review_report_path,gc.build.review_report_path,gc.var.report_path",
        },
        "gap_analysis_target": "superpowers.code-quality-reviewer",
        "review_fix_asset": "assets/workflows/superpowers-code-review/{target}.process-code-review.md",
        "prompt_assets": {
            "skills/brainstorming/spec-document-reviewer-prompt.md",
            "skills/brainstorming/visual-companion.md",
            "skills/subagent-driven-development/spec-reviewer-prompt.md",
            "skills/subagent-driven-development/implementer-prompt.md",
            "skills/subagent-driven-development/code-quality-reviewer-prompt.md",
            "skills/requesting-code-review/code-reviewer.md",
            "skills/writing-plans/plan-document-reviewer-prompt.md",
        },
    },
    "bmad": {
        "formula": "bmad-build",
        "base_import_binding": "gc",
        "base_import_source": "../gascity",
        "vendor": "bmad-method",
        "upstream": "https://github.com/bmad-code-org/BMAD-METHOD",
        "commit": "072d0a74587ef1ea744d51f2dd4436ee2895758d",
        "implementation_target": "bmad.story-implementer",
        "planning_formula": "bmad-planning",
        "decomposition_formula": "bmad-decomposition",
        "implementation_entry_formula": "bmad-implementation",
        "implementation_formula": "bmad-story-development",
        "implementation_item_formula": "bmad-story-development-item",
        "code_review_entry_formula": "bmad-review",
        "review_fix_formula": "bmad-fix-loop",
        "skills": {
            "requirements": "bmad-prd",
            "plan": "bmad-create-architecture",
            "plan-review": "bmad-create-architecture",
            "implementation-readiness": "bmad-check-implementation-readiness",
            "decompose": "bmad-create-epics-and-stories",
            "implement": "bmad-quick-dev",
            "review": "bmad-code-review",
        },
        "extra_steps": ["implementation-readiness"],
        "expansions": {
            "review": "bmad-code-review-flow",
        },
        "review_expansion": "bmad-code-review-flow",
        "gap_analysis_target": "bmad.story-self-checker",
        "review_fix_asset": "assets/workflows/bmad-code-review-flow/{target}.apply-bmad-review-findings.md",
    },
    "gstack": {
        "formula": "gstack-build",
        "base_import_binding": "gc",
        "base_import_source": "../gascity",
        "vendor": "gstack",
        "upstream": "https://github.com/garrytan/gstack",
        "commit": "1626d4857bfe30da2690dd6a3217961934aa3192",
        "implementation_target": "gstack.implementer",
        "planning_formula": "gstack-planning",
        "decomposition_formula": "gstack-decomposition",
        "implementation_entry_formula": "gstack-implementation",
        "implementation_formula": "gstack-work",
        "implementation_item_formula": "gstack-work-item",
        "code_review_entry_formula": "gstack-review",
        "review_fix_formula": "gstack-fix-loop",
        "skills": {
            "requirements": "office-hours",
            "plan": "autoplan",
            "plan-review": "plan-eng-review",
            "implement": "ship",
            "review": "review",
            "finalize": "land-and-deploy",
        },
        "extra_steps": ["qa", "release-readiness"],
        "expansions": {
            "plan-review": "gstack-plan-review",
            "review": "gstack-code-review",
            "qa": "gstack-qa-review",
            "release-readiness": "gstack-release-readiness",
        },
        "review_expansion": "gstack-code-review",
        "review_expand_vars": {
            "review_mode": "{{review_mode}}",
        },
        "gap_analysis_target": "gstack.staff-reviewer",
        "review_fix_asset": "assets/workflows/gstack-code-review/{target}.apply-review-findings.md",
        "prompt_assets": {
            "skills/plan-ceo-review/SKILL.md",
            "skills/plan-design-review/SKILL.md",
            "skills/plan-devex-review/SKILL.md",
            "skills/qa/SKILL.md",
            "skills/cso/SKILL.md",
            "skills/document-release/SKILL.md",
            "skills/investigate/SKILL.md",
            "skills/spec/SKILL.md",
        },
    },
}


def methodology_selector_defaults(expected: dict) -> dict[str, str]:
    return {
        "planning_formula": expected["planning_formula"],
        "decomposition_formula": expected["decomposition_formula"],
        "implementation_formula": expected["implementation_entry_formula"],
        "implementation_item_formula": expected["implementation_item_formula"],
        "code_review_formula": expected["code_review_entry_formula"],
        "review_fix_formula": expected["review_fix_formula"],
    }


def load_formula(root: pathlib.Path, name: str) -> dict:
    return tomllib.loads((root / "formulas" / f"{name}.formula.toml").read_text(encoding="utf-8"))


def load_formula_from_dirs(formula_dirs: list[pathlib.Path], name: str) -> dict:
    for formula_dir in reversed(formula_dirs):
        path = formula_dir / f"{name}.formula.toml"
        if path.exists():
            return tomllib.loads(path.read_text(encoding="utf-8"))
    raise AssertionError(f"formula {name!r} not found in layered dirs")


def merged_steps(parent_steps: list[dict], child_steps: list[dict]) -> list[dict]:
    result = list(parent_steps)
    positions = {step["id"]: idx for idx, step in enumerate(result)}
    for step in child_steps:
        idx = positions.get(step["id"])
        if idx is None:
            positions[step["id"]] = len(result)
            result.append(step)
        else:
            result[idx] = step
    return result


def resolve_formula(root: pathlib.Path, name: str, seen: tuple[str, ...] = ()) -> dict:
    if name in seen:
        raise AssertionError(f"circular formula extends: {' -> '.join((*seen, name))}")
    data = load_formula(root, name)
    parents = data.get("extends", [])
    if not parents:
        return data

    merged: dict = {
        "formula": data["formula"],
        "description": data.get("description", ""),
        "version": data.get("version", 1),
        "contract": data.get("contract", ""),
        "requires": data.get("requires", {}),
        "target_required": data.get("target_required"),
        "vars": {},
        "steps": [],
    }
    for parent in parents:
        parent_data = resolve_formula(root, parent, (*seen, name))
        if not merged["contract"]:
            merged["contract"] = parent_data.get("contract", "")
        if not merged["requires"]:
            merged["requires"] = parent_data.get("requires", {})
        if merged["target_required"] is None:
            merged["target_required"] = parent_data.get("target_required")
        merged["vars"].update(parent_data.get("vars", {}))
        merged["steps"].extend(parent_data.get("steps", []))

    merged["vars"].update(data.get("vars", {}))
    merged["steps"] = merged_steps(merged["steps"], data.get("steps", []))
    if data.get("description"):
        merged["description"] = data["description"]
    return merged


def resolve_formula_from_dirs(formula_dirs: list[pathlib.Path], name: str, seen: tuple[str, ...] = ()) -> dict:
    if name in seen:
        raise AssertionError(f"circular formula extends: {' -> '.join((*seen, name))}")
    data = load_formula_from_dirs(formula_dirs, name)
    parents = data.get("extends", [])
    if not parents:
        return data

    merged: dict = {
        "formula": data["formula"],
        "description": data.get("description", ""),
        "version": data.get("version", 1),
        "contract": data.get("contract", ""),
        "target_required": data.get("target_required"),
        "vars": {},
        "steps": [],
    }
    for parent in parents:
        parent_data = resolve_formula_from_dirs(formula_dirs, parent, (*seen, name))
        if not merged["contract"]:
            merged["contract"] = parent_data.get("contract", "")
        if merged["target_required"] is None:
            merged["target_required"] = parent_data.get("target_required")
        merged["vars"].update(parent_data.get("vars", {}))
        merged["steps"].extend(parent_data.get("steps", []))

    merged["vars"].update(data.get("vars", {}))
    merged["steps"] = merged_steps(merged["steps"], data.get("steps", []))
    if data.get("description"):
        merged["description"] = data["description"]
    return merged


def effective_formula_text(root: pathlib.Path, name: str) -> str:
    data = load_formula(root, name)
    chunks = []
    for parent in data.get("extends", []):
        chunks.append(effective_formula_text(root, parent))
    formula_path = root / "formulas" / f"{name}.formula.toml"
    chunks.append(formula_path.read_text(encoding="utf-8"))
    for node in formula_nodes(data):
        description_file = node.get("description_file")
        if description_file:
            chunks.append((formula_path.parent / description_file).resolve().read_text(encoding="utf-8"))
    return "\n".join(chunks)


def effective_formula_text_from_dirs(formula_dirs: list[pathlib.Path], name: str) -> str:
    data = load_formula_from_dirs(formula_dirs, name)
    chunks = []
    for parent in data.get("extends", []):
        chunks.append(effective_formula_text_from_dirs(formula_dirs, parent))

    formula_path = None
    for formula_dir in reversed(formula_dirs):
        candidate = formula_dir / f"{name}.formula.toml"
        if candidate.exists():
            formula_path = candidate
            break
    if formula_path is None:
        raise AssertionError(f"formula {name!r} not found in layered dirs")

    chunks.append(formula_path.read_text(encoding="utf-8"))
    for node in formula_nodes(data):
        description_file = node.get("description_file")
        if description_file:
            chunks.append((formula_path.parent / description_file).resolve().read_text(encoding="utf-8"))
    return "\n".join(chunks)


def formula_nodes(data: dict) -> list[dict]:
    nodes = list(data.get("steps", []))
    for step in data.get("steps", []):
        nodes.extend(step.get("children", []))
    nodes.extend(data.get("template", []))
    for template in data.get("template", []):
        nodes.extend(template.get("children", []))
    return nodes


def node_description(root: pathlib.Path, node: dict) -> str:
    description_file = node.get("description_file")
    if description_file:
        return (root / "formulas" / description_file).resolve().read_text(encoding="utf-8")
    return node["description"]


def rendered_step_text(root: pathlib.Path, formula: str, step_id: str) -> str:
    """Prose a step actually renders after extends/override resolution.

    Unlike effective_formula_text, overridden parent prose is excluded, so a
    fragment found here is one the worker really sees.
    """
    steps = {step["id"]: step for step in resolve_formula(root, formula)["steps"]}
    return node_description(root, steps[step_id])


def drained_formula_text(root: pathlib.Path, formula: str, step_id: str) -> str:
    """Rendered prose of the formula a drain step dispatches per work item."""
    steps = {step["id"]: step for step in resolve_formula(root, formula)["steps"]}
    drained = resolve_formula(root, steps[step_id]["drain"]["formula"])
    return "\n".join(node_description(root, step) for step in drained["steps"])


def drained_step_text(root: pathlib.Path, formula: str, step_id: str, drained_step_id: str) -> str:
    """Rendered prose of one step in the formula a drain step dispatches."""
    steps = {step["id"]: step for step in resolve_formula(root, formula)["steps"]}
    drained = resolve_formula(root, steps[step_id]["drain"]["formula"])
    return node_description(root, {step["id"]: step for step in drained["steps"]}[drained_step_id])


def expansion_node_text(root: pathlib.Path, formula: str, step_id: str, suffix: str) -> str:
    """Rendered prose of one node in the expansion a step expands into."""
    steps = {step["id"]: step for step in resolve_formula(root, formula)["steps"]}
    for node in formula_nodes(load_formula(root, steps[step_id]["expand"])):
        if node["id"].endswith(suffix):
            return node_description(root, node)
    raise AssertionError(f"{formula}.{step_id} expansion has no node ending {suffix!r}")


def repair_step_text(root: pathlib.Path, formula: str) -> str:
    """Prose of the step(s) that apply review findings for a build-* formula.

    build-from-* repair is two steps (gc-2n9i3): repair-review launches the
    loop, decide-repair reads its result. Rules about the outcome live in
    the second; both are returned so a fragment may sit in either."""
    if formula == "build-basic":
        return expansion_node_text(root, formula, "review", ".apply-review-findings")
    return "\n".join(
        rendered_step_text(root, formula, step_id) for step_id in ("repair-review", "decide-repair")
    )


def route_target_default(target: str, vars: dict) -> str:
    if target.startswith("{{") and target.endswith("}}"):
        var_name = target.removeprefix("{{").removesuffix("}}").strip()
        if var_name not in vars:
            raise AssertionError(f"templated route target {target!r} has no matching formula var")
        default = vars[var_name].get("default", "")
        if not default:
            raise AssertionError(f"templated route target {target!r} var has no default")
        return default
    if target.startswith("{") and target.endswith("}"):
        var_name = target.removeprefix("{").removesuffix("}").strip()
        if var_name not in vars:
            raise AssertionError(f"expansion route target {target!r} has no matching formula var")
        default = vars[var_name].get("default", "")
        if not default:
            raise AssertionError(f"expansion route target {target!r} var has no default")
        return default
    return target


def assert_role_route_target(test_case: unittest.TestCase, target: str, vars: dict) -> None:
    resolved = route_target_default(target, vars)
    test_case.assertTrue(resolved.startswith("gc."))
    test_case.assertIn(resolved.removeprefix("gc."), ROLE_AGENTS)
    test_case.assertNotIn("workflows.", resolved)


def assert_pack_or_role_route_target(
    test_case: unittest.TestCase,
    target: str,
    vars: dict,
    pack_root: pathlib.Path,
    pack_name: str,
) -> None:
    resolved = route_target_default(target, vars)
    if resolved.startswith("gc."):
        test_case.assertIn(resolved.removeprefix("gc."), ROLE_AGENTS)
        return

    prefix = f"{pack_name}."
    test_case.assertTrue(resolved.startswith(prefix), f"{resolved!r} must target {prefix}* or gc.*")
    local_agent = resolved.removeprefix(prefix)
    test_case.assertTrue((pack_root / "agents" / local_agent / "agent.toml").is_file())


def write_check_gc_stub(bin_dir: pathlib.Path, *, parent_show: bool = False) -> pathlib.Path:
    """Write a fake `gc` for the check-script tests, and return its path.

    The check gates enumerate molecule members with `gc ready` (one leg per
    --status) rather than a metadata-filtered `gc bd list`, because a collection
    query carries no bead id and is refused on a city that relocates the graph
    class. The stub answers every `ready` leg from BD_LIST_JSON, so the union
    the gate builds is the same member set the old single list call returned.

    `ready` without --metadata-field is rejected: unscoped, it would return the
    whole city and the gate could read a *different* molecule's verdict. Any
    other verb exits 2, so a gate that starts shelling out to something new
    fails here instead of silently reading an empty set.

    A member carrying an explicit "status" is served only by that status's leg;
    a member without one is served by every leg (the gate dedupes by id). That
    lets a test place a bead in exactly one leg and prove the gate unions all
    four — without disturbing the fixtures that don't model status at all.
    """
    show = (
        "    if [ \"${2:-}\" = \"root\" ]; then\n"
        "      cat \"$BD_PARENT_SHOW_JSON\"\n"
        "    else\n"
        "      cat \"$BD_SHOW_JSON\"\n"
        "    fi\n"
        if parent_show
        else "    cat \"$BD_SHOW_JSON\"\n"
    )
    fake_gc = bin_dir / "gc"
    fake_gc.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "if [ \"${1:-}\" = \"ready\" ]; then\n"
        "  case \" $* \" in\n"
        "    *\" --metadata-field \"*) : ;;\n"
        "    *) echo \"stub: gc ready without --metadata-field\" >&2; exit 2 ;;\n"
        "  esac\n"
        "  st=\"\"\n"
        "  while [ \"$#\" -gt 0 ]; do\n"
        "    if [ \"$1\" = \"--status\" ]; then st=\"${2:-}\"; break; fi\n"
        "    shift\n"
        "  done\n"
        "  if [ -z \"$st\" ]; then echo \"stub: gc ready without --status\" >&2; exit 2; fi\n"
        "  jq --arg st \"$st\" 'map(select((.status // $st) == $st))' \"$BD_LIST_JSON\"\n"
        "  exit 0\n"
        "fi\n"
        "while [ \"${1:-}\" != \"bd\" ]; do shift; done\n"
        "shift\n"
        "case \"$1\" in\n"
        "  version) exit 0 ;;\n"
        "  show)\n" + show + "    ;;\n"
        "  list) cat \"$BD_LIST_JSON\" ;;\n"
        "  *) exit 2 ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    fake_gc.chmod(0o755)
    return fake_gc


class FormulaAssetTests(unittest.TestCase):
    def test_expected_formula_set_is_convoy_first(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        paths = sorted((root / "formulas").glob("*.formula.toml"))

        self.assertEqual({path.name.removesuffix(".formula.toml") for path in paths}, FORMULAS)
        for path in paths:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
            name = path.name.removesuffix(".formula.toml")
            self.assertEqual(data["formula"], name)
            self.assertEqual(data["requires"]["formula_compiler"], ">=2.0.0")
            var_names = set(data.get("vars", {}))
            self.assertNotIn("issue", var_names)
            self.assertNotIn("bead_id", var_names)
            self.assertNotIn("convoy_id", var_names, f"{path.name} must not redeclare reserved convoy_id")

    def test_expected_role_agents_are_providerless(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        roles_pack = tomllib.loads((root / "roles" / "pack.toml").read_text(encoding="utf-8"))
        paths = sorted((root / "roles" / "agents").glob("*/agent.toml"))

        self.assertEqual(roles_pack["pack"]["name"], "gc-roles")
        self.assertEqual({path.parent.name for path in paths}, ROLE_AGENTS)
        for path in paths:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
            # implementation-worker is deliberately unscoped (city + rig
            # expansion contexts) so city-scope beads route to the same
            # worker role — one worker pattern, no separate city pool
            # (operator decision 2026-08-20). All other roles stay rig-scoped.
            if path.parent.name == "implementation-worker":
                self.assertNotIn("scope", data)
            else:
                self.assertEqual(data["scope"], "rig")
            self.assertTrue(data["fallback"])
            self.assertNotIn("provider", data, f"{path} must inherit the city/workspace provider by default")
            self.assertTrue((path.parent / "prompt.template.md").is_file())
        self.assertIn(root / "roles" / "agents" / "run-operator" / "agent.toml", paths)

    def test_role_agent_prompts_embed_shared_claim_protocol(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        fragment = root / "fragments" / "template-fragments" / "gc-role-worker.template.md"
        text = fragment.read_text(encoding="utf-8")
        include = '{{ template "gc-role-worker" . }}'

        for required in (
            "only work-discovery command",
            "already assigned work before dying",
            "gc hook --claim --drain-ack --json",
            "`gc bd mol current`",
            "CLAIMED_BEAD_ID",
            "CLAIMED_ROOT_BEAD_ID",
            "CLAIMED_CONTINUATION_GROUP",
            "gc runtime drain-ack",
            'an empty value never means "no more work"',
            "Never ask a human whether to proceed after a successful claim",
            "authoritative stop/go signal",
            "Set required metadata before closing same claimed bead",
            'gc bd update "$CLAIMED_BEAD_ID"',
            'gc bd close "$CLAIMED_BEAD_ID"',
            "Review findings, missing tests, or follow-up usually are output",
            "After close, claim again immediately",
            'Never claim "drained" without acknowledgement',
        ):
            with self.subTest(required=required):
                self.assertIn(required, text)
        self.assertNotIn("GC_CLAIM", text)

        for agent_name in ROLE_AGENTS:
            prompt = root / "roles" / "agents" / agent_name / "prompt.template.md"
            with self.subTest(agent=agent_name):
                self.assertEqual(prompt.read_text(encoding="utf-8"), f"{include}\n")

    def test_shared_claim_protocol_documents_failure_class_vocabulary(self) -> None:
        # gc-32cmg: only the literal values "hard" (or unset) and
        # "transient" are dispatcher-recognized (internal/dispatch/retry.go
        # classifyRetryAttempt); any other string a worker writes for a
        # structural, retry-proof blocker (e.g. "structural",
        # "blocked-prerequisite") falls through to the "malformed
        # contract" default and gets silently retried anyway, burning the
        # attempt budget re-deriving the same diagnosis (confirmed
        # incidents: formula-flow ff-m03/ff-vwis/ff-vw0p and ascent
        # gcas-unwt4b/gcas-lsbmw1/gcas-2j2m99). Workers must be told the
        # exact recognized vocabulary, not left to guess.
        root = pathlib.Path(__file__).resolve().parents[1]
        fragment = root / "fragments" / "template-fragments" / "gc-role-worker.template.md"
        text = fragment.read_text(encoding="utf-8")
        for required in (
            "dispatcher-recognized values",
            "`hard` (or leaving the field unset/empty)",
            "`transient` — retryable",
            # gc-bd4wz: the dispatcher re-spawns a transient failure at once, so
            # the worker waits out an unavailable local dependency (5 then 15
            # minutes, re-checking) before closing, and the budget stays at 3.
            "sleep 5 minutes\n  and re-check the exact condition",
            "sleep\n  15 minutes and re-check once more",
            "The\n  attempt budget stays at 3",
            "not recognized vocabulary",
            "the literal value must be `hard`",
        ):
            with self.subTest(required=required):
                self.assertIn(required, text)

    def test_city_claim_command_verifies_and_normalizes_claim(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        command = root / "commands" / "claim" / "run.sh"

        self.assertTrue(command.is_file())
        self.assertTrue(command.stat().st_mode & 0o111)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            fake_gc = bin_dir / "gc"
            fake_gc.write_text(
                "#!/bin/sh\n"
                "if [ \"$1\" = hook ] && [ \"$2\" = --claim ] && [ \"$3\" = --drain-ack ] && [ \"$4\" = --json ]; then\n"
                "  printf '%s\\n' '{\"action\":\"work\",\"bead_id\":\"bd-123\",\"assignee\":\"worker\",\"route\":\"gc.implementation-worker\"}'\n"
                "elif [ \"$1\" = bd ] && [ \"$2\" = show ] && [ \"$3\" = bd-123 ] && [ \"$4\" = --json ]; then\n"
                "  printf '%s\\n' '{\"id\":\"bd-123\",\"status\":\"in_progress\",\"assignee\":\"worker\",\"metadata\":{\"gc.routed_to\":\"gc.implementation-worker\",\"gc.root_bead_id\":\"root-1\",\"gc.continuation_group\":\"group-1\"}}'\n"
                "else\n"
                "  exit 2\n"
                "fi\n",
                encoding="utf-8",
            )
            fake_gc.chmod(0o755)
            env = {
                **os.environ,
                "BEADS_ACTOR": "worker",
                "GC_AGENT": "gc.implementation-worker",
                # commands/claim/run.sh reads `${GC_TEMPLATE:-${GC_AGENT:-}}`, so
                # a seat's exported GC_TEMPLATE outranks the GC_AGENT this test is
                # exercising and the claim is rejected on a route mismatch. Empty
                # falls through to GC_AGENT; the env dict cannot unset a name.
                "GC_TEMPLATE": "",
                "GC_PACK_DIR": str(root),
                "GC_PACK_NAME": "gc",
                "PATH": f"{bin_dir}:/usr/bin:/bin",
            }
            result = subprocess.run([str(command)], capture_output=True, env=env, text=True)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout),
            {
                "action": "work",
                "bead_id": "bd-123",
                "root_bead_id": "root-1",
                "continuation_group": "group-1",
                "bead": {
                    "id": "bd-123",
                    "status": "in_progress",
                    "assignee": "worker",
                    "metadata": {
                        "gc.routed_to": "gc.implementation-worker",
                        "gc.root_bead_id": "root-1",
                        "gc.continuation_group": "group-1",
                    },
                },
            },
        )

    def test_city_claim_command_returns_drain_without_bead_lookup(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        command = root / "commands" / "claim" / "run.sh"

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            fake_gc = bin_dir / "gc"
            fake_gc.write_text(
                "#!/bin/sh\n"
                "if [ \"$1\" = hook ] && [ \"$2\" = --claim ] && [ \"$3\" = --drain-ack ] && [ \"$4\" = --json ]; then\n"
                "  printf '%s\\n' '{\"action\":\"drain\"}'\n"
                "else\n"
                "  exit 2\n"
                "fi\n",
                encoding="utf-8",
            )
            fake_gc.chmod(0o755)
            env = {
                **os.environ,
                "BEADS_ACTOR": "worker",
                "GC_PACK_DIR": str(root),
                "GC_PACK_NAME": "gc",
                "PATH": f"{bin_dir}:/usr/bin:/bin",
            }
            result = subprocess.run([str(command)], capture_output=True, env=env, text=True)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"action": "drain"})

    def test_city_claim_command_declares_authoritative_convoy_source_on_explicit_run(
        self,
    ) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        command = root / "commands" / "claim" / "run.sh"

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            gc_calls = tmp_path / "gc-calls"
            observer_calls = tmp_path / "observer-calls"
            fake_gc = bin_dir / "gc"
            fake_gc.write_text(
                "#!/bin/sh\n"
                "printf '%s\\n' \"$*\" >>\"$GC_TEST_CALLS\"\n"
                "if [ \"$1\" = hook ]; then\n"
                "  printf '%s\\n' '{\"action\":\"work\",\"bead_id\":\"gcg-step\",\"assignee\":\"worker\",\"route\":\"gc.implementation-worker\"}'\n"
                "elif [ \"$1\" = bd ] && [ \"$2\" = show ] && [ \"$3\" = gcg-step ]; then\n"
                "  printf '%s\\n' '{\"id\":\"gcg-step\",\"status\":\"in_progress\",\"assignee\":\"worker\",\"metadata\":{\"gc.routed_to\":\"gc.implementation-worker\",\"gc.input_convoy_id\":\"gcg-input\"}}'\n"
                "elif [ \"$1\" = bd ] && [ \"$2\" = update ] && [ \"$3\" = session-1 ]; then\n"
                "  exit 0\n"
                "elif [ \"$1\" = convoy ] && [ \"$2\" = status ] && [ \"$3\" = gcg-input ]; then\n"
                "  printf '%s\\n' '{\"schema_version\":\"1\",\"convoy\":{\"id\":\"gcg-input\"},\"children\":[{\"id\":\"ga-source-anchor\"},{\"id\":\"ga-rig-anchor\"}]}'\n"
                "elif [ \"$1\" = bd ] && [ \"$2\" = show ] && [ \"$3\" = ga-source-anchor ]; then\n"
                "  printf '%s\\n' '{\"id\":\"ga-source-anchor\",\"metadata\":{\"gc.source_store_ref\":\"city:\",\"gc.source_bead_id\":\"mc-tawl\"}}'\n"
                "elif [ \"$1\" = bd ] && [ \"$2\" = show ] && [ \"$3\" = ga-rig-anchor ]; then\n"
                "  printf '%s\\n' '{\"id\":\"ga-rig-anchor\",\"metadata\":{\"gc.source_store_ref\":\"rig:gascity\",\"gc.source_bead_id\":\"ga-local\"}}'\n"
                "else\n"
                "  exit 2\n"
                "fi\n",
                encoding="utf-8",
            )
            fake_gc.chmod(0o755)
            fake_observer = bin_dir / "gasworks-observer"
            fake_observer.write_text(
                "#!/bin/sh\n"
                "printf '%s|%s\\n' \"${GASWORKS_RUN_ID:-}\" \"$*\" >>\"$OBSERVER_TEST_CALLS\"\n",
                encoding="utf-8",
            )
            fake_observer.chmod(0o755)
            env = {
                **os.environ,
                "BEADS_ACTOR": "worker",
                "GC_AGENT": "gc.implementation-worker",
                "GC_TEMPLATE": "",  # see the GC_TEMPLATE note above
                "GC_PACK_DIR": str(root),
                "GC_PACK_NAME": "gc",
                "GC_SESSION_ID": "session-1",
                "GC_BEADS_PROJECT_ID": "prj_343030dd09cda2fb",
                "GASWORKS_RUN_ID": "gwr_explicit",
                "GASWORKS_OBSERVER_BIN": str(fake_observer),
                "GC_TEST_CALLS": str(gc_calls),
                "OBSERVER_TEST_CALLS": str(observer_calls),
                "PATH": f"{bin_dir}:/usr/bin:/bin",
            }
            result = subprocess.run([str(command)], capture_output=True, env=env, text=True)
            call_lines = gc_calls.read_text(encoding="utf-8").splitlines()
            observer_lines = (
                observer_calls.read_text(encoding="utf-8").splitlines()
                if observer_calls.exists()
                else []
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["bead_id"], "gcg-step")
        self.assertIn(
            " ".join(
                (
                    "b" + "d",
                    "update",
                    "session-1",
                    "--set-metadata",
                    "gc.current_run_id=gwr_explicit",
                )
            ),
            call_lines,
        )
        self.assertIn("convoy status gcg-input --json", call_lines)
        self.assertIn(" ".join(("b" + "d", "show", "ga-source-anchor", "--json")), call_lines)
        self.assertIn(" ".join(("b" + "d", "show", "ga-rig-anchor", "--json")), call_lines)
        self.assertEqual(
            observer_lines,
            [
                "gwr_explicit|declare-work -beads-project "
                "prj_343030dd09cda2fb -work-item mc-tawl"
            ],
        )

    def test_city_claim_command_bounds_ambiguous_hook_failures_without_drain_ack(
        self,
    ) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        command = root / "commands" / "claim" / "run.sh"

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            calls = tmp_path / "calls"
            fake_gc = bin_dir / "gc"
            fake_gc.write_text(
                "#!/bin/sh\n"
                "printf '%s\\n' \"$*\" >>\"$GC_TEST_CALLS\"\n"
                "if [ \"$1\" = hook ]; then\n"
                "  printf '%s\\n' '{\"action\":\"drain\"}'\n"
                "  echo 'permanent hook failure' >&2\n"
                "  exit 7\n"
                "fi\n"
                "if [ \"$1\" = runtime ] && [ \"$2\" = drain-ack ]; then\n"
                "  exit 0\n"
                "fi\n"
                "exit 2\n",
                encoding="utf-8",
            )
            fake_gc.chmod(0o755)
            fake_sleep = bin_dir / "sleep"
            fake_sleep.write_text("#!/bin/sh\n/bin/sleep 0.05\n", encoding="utf-8")
            fake_sleep.chmod(0o755)
            env = {
                **os.environ,
                "BEADS_ACTOR": "worker",
                "GC_AGENT": "gc.implementation-worker",
                "GC_PACK_DIR": str(root),
                "GC_PACK_NAME": "gc",
                "GC_TEST_CALLS": str(calls),
                "PATH": f"{bin_dir}:/usr/bin:/bin",
            }
            result = subprocess.run(
                [str(command)], capture_output=True, env=env, text=True, timeout=10
            )
            call_lines = calls.read_text(encoding="utf-8").splitlines()

        self.assertEqual(result.returncode, 1)
        self.assertIn("permanent hook failure", result.stderr)
        self.assertIn("after 3 attempts", result.stderr)
        self.assertEqual(call_lines.count("hook --claim --drain-ack --json"), 3)
        self.assertNotIn("runtime drain-ack", call_lines)

    def test_city_claim_command_drain_acks_missing_assignee_configuration(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        command = root / "commands" / "claim" / "run.sh"

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            calls = tmp_path / "calls"
            fake_gc = bin_dir / "gc"
            fake_gc.write_text(
                "#!/bin/sh\n"
                "printf '%s\\n' \"$*\" >>\"$GC_TEST_CALLS\"\n"
                "if [ \"$1\" = runtime ] && [ \"$2\" = drain-ack ]; then exit 0; fi\n"
                "exit 2\n",
                encoding="utf-8",
            )
            fake_gc.chmod(0o755)
            env = {
                **os.environ,
                "GC_PACK_DIR": str(root),
                "GC_PACK_NAME": "gc",
                "GC_TEST_CALLS": str(calls),
                "PATH": f"{bin_dir}:/usr/bin:/bin",
            }
            for key in ("BEADS_ACTOR", "GC_SESSION_NAME", "GC_SESSION_ID", "GC_AGENT"):
                env.pop(key, None)
            result = subprocess.run([str(command)], capture_output=True, env=env, text=True)
            call_lines = calls.read_text(encoding="utf-8").splitlines()

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("CONFIG_REJECTED", result.stderr)
        self.assertEqual(call_lines, ["runtime drain-ack"])

    def test_city_claim_command_drain_acks_missing_python_configuration(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        command = root / "commands" / "claim" / "run.sh"

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            calls = tmp_path / "calls"
            fake_gc = bin_dir / "gc"
            fake_gc.write_text(
                "#!/bin/sh\n"
                "printf '%s\\n' \"$*\" >>\"$GC_TEST_CALLS\"\n"
                "if [ \"$1\" = runtime ] && [ \"$2\" = drain-ack ]; then exit 0; fi\n"
                "exit 2\n",
                encoding="utf-8",
            )
            fake_gc.chmod(0o755)
            env = {
                **os.environ,
                "BEADS_ACTOR": "worker",
                "GC_PACK_DIR": str(root),
                "GC_PACK_NAME": "gc",
                "GC_TEST_CALLS": str(calls),
                "PATH": str(bin_dir),
            }
            result = subprocess.run([str(command)], capture_output=True, env=env, text=True)
            call_lines = calls.read_text(encoding="utf-8").splitlines()

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("CONFIG_REJECTED", result.stderr)
        self.assertEqual(call_lines, ["runtime drain-ack"])

    def test_city_claim_command_reports_failed_drain_ack(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        command = root / "commands" / "claim" / "run.sh"

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            calls = tmp_path / "calls"
            fake_gc = bin_dir / "gc"
            fake_gc.write_text(
                "#!/bin/sh\n"
                "printf '%s\\n' \"$*\" >>\"$GC_TEST_CALLS\"\n"
                "if [ \"$1\" = runtime ] && [ \"$2\" = drain-ack ]; then exit 9; fi\n"
                "exit 2\n",
                encoding="utf-8",
            )
            fake_gc.chmod(0o755)
            env = {
                **os.environ,
                "GC_PACK_DIR": str(root),
                "GC_PACK_NAME": "gc",
                "GC_TEST_CALLS": str(calls),
                "PATH": f"{bin_dir}:/usr/bin:/bin",
            }
            for key in ("BEADS_ACTOR", "GC_SESSION_NAME", "GC_SESSION_ID", "GC_AGENT"):
                env.pop(key, None)
            result = subprocess.run([str(command)], capture_output=True, env=env, text=True)
            call_lines = calls.read_text(encoding="utf-8").splitlines()

        self.assertEqual(result.returncode, 1)
        self.assertIn("CONFIG_REJECTED", result.stderr)
        self.assertIn("DRAIN_ACK_FAILED", result.stderr)
        self.assertEqual(call_lines, ["runtime drain-ack"])

    def test_city_claim_command_termination_signal_stops_before_retry(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        command = root / "commands" / "claim" / "run.sh"

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            calls = tmp_path / "calls"
            fake_gc = bin_dir / "gc"
            fake_gc.write_text(
                "#!/bin/sh\n"
                "printf '%s\\n' \"$*\" >>\"$GC_TEST_CALLS\"\n"
                "if [ \"$1\" = hook ]; then\n"
                "  kill -TERM \"$PPID\"\n"
                "  exit 7\n"
                "fi\n"
                "exit 2\n",
                encoding="utf-8",
            )
            fake_gc.chmod(0o755)
            env = {
                **os.environ,
                "BEADS_ACTOR": "worker",
                "GC_AGENT": "gc.implementation-worker",
                "GC_PACK_DIR": str(root),
                "GC_PACK_NAME": "gc",
                "GC_TEST_CALLS": str(calls),
                "PATH": f"{bin_dir}:/usr/bin:/bin",
            }
            result = subprocess.run(
                [str(command)], capture_output=True, env=env, text=True, timeout=2
            )
            call_lines = calls.read_text(encoding="utf-8").splitlines()

        self.assertEqual(result.returncode, 143, result.stderr)
        self.assertEqual(call_lines, ["hook --claim --drain-ack --json"])

    def test_city_claim_command_preserves_owned_route_mismatch_for_recovery(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        command = root / "commands" / "claim" / "run.sh"

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            calls = tmp_path / "calls"
            fake_gc = bin_dir / "gc"
            fake_gc.write_text(
                "#!/bin/sh\n"
                "printf '%s\\n' \"$*\" >>\"$GC_TEST_CALLS\"\n"
                "if [ \"$1\" = hook ]; then\n"
                "  printf '%s\\n' '{\"action\":\"work\",\"bead_id\":\"bd-123\",\"assignee\":\"worker\",\"route\":\"gc.wrong-worker\"}'\n"
                "elif [ \"$1\" = bd ] && [ \"$2\" = show ]; then\n"
                "  printf '%s\\n' '{\"id\":\"bd-123\",\"status\":\"in_progress\",\"assignee\":\"worker\",\"metadata\":{\"gc.routed_to\":\"gc.wrong-worker\",\"gc.root_bead_id\":\"root-1\",\"gc.continuation_group\":\"group-1\"}}'\n"
                "elif [ \"$1\" = bd ] && [ \"$2\" = update ]; then\n"
                "  exit 0\n"
                "elif [ \"$1\" = runtime ] && [ \"$2\" = drain-ack ]; then\n"
                "  exit 0\n"
                "else\n"
                "  exit 2\n"
                "fi\n",
                encoding="utf-8",
            )
            fake_gc.chmod(0o755)
            fake_sleep = bin_dir / "sleep"
            fake_sleep.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_sleep.chmod(0o755)
            env = {
                **os.environ,
                "BEADS_ACTOR": "worker",
                "GC_AGENT": "gc.implementation-worker",
                "GC_PACK_DIR": str(root),
                "GC_PACK_NAME": "gc",
                "GC_TEST_CALLS": str(calls),
                "PATH": f"{bin_dir}:/usr/bin:/bin",
            }
            result = subprocess.run(
                [str(command)],
                capture_output=True,
                env=env,
                text=True,
            )
            call_lines = calls.read_text(encoding="utf-8").splitlines()

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(call_lines.count("hook --claim --drain-ack --json"), 1)
        self.assertEqual(
            call_lines.count(" ".join(("b" + "d", "show", "bd-123", "--json"))),
            1,
        )
        self.assertEqual(len(call_lines), 2)

    def test_city_claim_command_preserves_unreadable_claim_after_bounded_retries(
        self,
    ) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        command = root / "commands" / "claim" / "run.sh"

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            calls = tmp_path / "calls"
            fake_gc = bin_dir / "gc"
            fake_gc.write_text(
                "#!/bin/sh\n"
                "printf '%s\\n' \"$*\" >>\"$GC_TEST_CALLS\"\n"
                "if [ \"$1\" = hook ]; then\n"
                "  printf '%s\\n' '{\"action\":\"work\",\"bead_id\":\"bd-123\",\"assignee\":\"worker\",\"route\":\"gc.implementation-worker\"}'\n"
                "  exit 0\n"
                "elif [ \"$1\" = bd ] && [ \"$2\" = show ]; then\n"
                "  printf '%s\\n' '{}'\n"
                "  exit 0\n"
                "elif [ \"$1\" = bd ] && [ \"$2\" = update ]; then\n"
                "  exit 0\n"
                "elif [ \"$1\" = runtime ] && [ \"$2\" = drain-ack ]; then\n"
                "  exit 0\n"
                "fi\n"
                "exit 2\n",
                encoding="utf-8",
            )
            fake_gc.chmod(0o755)
            fake_sleep = bin_dir / "sleep"
            fake_sleep.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_sleep.chmod(0o755)
            env = {
                **os.environ,
                "BEADS_ACTOR": "worker",
                "GC_AGENT": "gc.implementation-worker",
                "GC_PACK_DIR": str(root),
                "GC_PACK_NAME": "gc",
                "GC_TEST_CALLS": str(calls),
                "PATH": f"{bin_dir}:/usr/bin:/bin",
            }
            result = subprocess.run(
                [str(command)], capture_output=True, env=env, text=True, timeout=2
            )
            call_lines = calls.read_text(encoding="utf-8").splitlines()

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("incomplete bead record", result.stderr)
        self.assertEqual(call_lines.count("hook --claim --drain-ack --json"), 1)
        show_call = " ".join(("b" + "d", "show", "bd-123", "--json"))
        self.assertEqual(call_lines.count(show_call), 3)
        self.assertEqual(len(call_lines), 4)


    def test_third_party_agents_include_work_claim_protocol(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[2]
        include = '{{ template "gc-role-worker" . }}'

        for pack_name in THIRD_PARTY_BUILD_PACKS:
            prompts = sorted((root / pack_name / "agents").glob("*/prompt.template.md"))
            self.assertGreater(len(prompts), 0, f"{pack_name} must define agent prompts")
            for prompt in prompts:
                with self.subTest(pack=pack_name, agent=prompt.parent.name):
                    text = prompt.read_text(encoding="utf-8")
                    self.assertIn(include, text)
                    self.assertEqual(text.count(include), 1)

    def test_formula_route_targets_are_backed_by_providerless_role_agents(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        for path in sorted((root / "formulas").glob("*.formula.toml")):
            name = path.name.removesuffix(".formula.toml")
            data = resolve_formula(root, name)
            for step in data.get("steps", []):
                target = step.get("metadata", {}).get("gc.run_target", "")
                if not target:
                    continue
                with self.subTest(formula=path.name, step=step["id"], target=target):
                    assert_role_route_target(self, target, data.get("vars", {}))

    def test_formula_catalog_metadata_marks_user_runnable_workflows(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        catalog_names: set[str] = set()
        for path in sorted((root / "formulas").glob("*.formula.toml")):
            data = tomllib.loads(path.read_text(encoding="utf-8"))
            name = path.name.removesuffix(".formula.toml")
            catalog = data.get("catalog")
            if catalog is None:
                continue
            with self.subTest(formula=name):
                self.assertEqual(catalog["name"], name)
                self.assertIsInstance(catalog.get("description"), str)
                self.assertGreater(len(catalog["description"].strip()), 0)
            catalog_names.add(name)

        self.assertEqual(catalog_names, CATALOG_FORMULAS)

    def test_base_formula_requirements_cover_formula_set(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        pack_ledger = (root / "REQUIREMENTS.md").read_text(encoding="utf-8")
        formula_ledger = (root / "formulas" / "REQUIREMENTS.md").read_text(encoding="utf-8")

        self.assertIn("gc.build-methodology-base.requirements.v1", pack_ledger)
        self.assertIn("gc.base-formulas.requirements.v1", formula_ledger)
        for name in sorted(FORMULAS):
            with self.subTest(formula=name):
                self.assertRegex(
                    formula_ledger,
                    rf"\|\s*GC-BF-\d{{3}}\s*\|\s*`{re.escape(name)}`\s*\|",
                )

        for name in ("build-base", "build-basic", "planning-base", "fix-loop-base"):
            with self.subTest(pack_ledger=name):
                self.assertIn(name, pack_ledger)

    def test_methodology_stage_contracts_are_virtual_and_shadowable(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        for name, expected in METHODOLOGY_STAGE_CONTRACTS.items():
            with self.subTest(formula=name):
                data = load_formula(root, name)
                self.assertEqual(data["formula"], name)
                self.assertEqual(data["requires"]["formula_compiler"], ">=2.0.0")
                self.assertTrue(data["internal"])
                self.assertNotIn("catalog", data)
                self.assertNotIn("extends", data)
                self.assertEqual(data["target_required"], expected["target_required"])
                self.assertEqual(set(data.get("vars", {})), expected["vars"])
                self.assertEqual([step["id"] for step in data["steps"]], expected["steps"])
                if "mode" in expected:
                    self.assertEqual(data["mode"], expected["mode"])

                text = effective_formula_text(root, name)
                self.assertIn("methodology contract", text)
                self.assertIn(name, text)
                for step in data["steps"]:
                    description = node_description(root, step)
                    with self.subTest(formula=name, step=step["id"]):
                        self.assertIn("override", description.lower())

    def test_core_formulas_extend_smaller_methodology_contracts(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        expected_extends = {
            "do-work": ["implementation-base"],
            "do-work-item": ["implementation-item-base"],
            "review": ["code-review-base"],
        }
        for name, parents in expected_extends.items():
            with self.subTest(formula=name):
                data = load_formula(root, name)
                resolved = resolve_formula(root, name)
                parent = load_formula(root, parents[0])
                self.assertEqual(data["extends"], parents)
                self.assertEqual([step["id"] for step in resolved["steps"]], [step["id"] for step in parent["steps"]])

    def test_entrypoint_adapters_expose_methodology_formula_vars(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        expected_by_formula = {
            "build-base": {
                **METHODOLOGY_FORMULA_VARS,
                "drain_policy": "separate",
                **MODE_VAR_DEFAULTS["build-base"],
            },
            "github-pr-review": {
                "code_review_formula": METHODOLOGY_FORMULA_VARS["code_review_formula"],
                **MODE_VAR_DEFAULTS["github-pr-review"],
            },
            "github-issue-fix-base": {
                **METHODOLOGY_FORMULA_VARS,
                "drain_policy": "separate",
                **MODE_VAR_DEFAULTS["github-issue-fix-base"],
            },
        }
        for name, expected_vars in expected_by_formula.items():
            data = load_formula(root, name)
            text = effective_formula_text(root, name)
            for var_name, default in expected_vars.items():
                with self.subTest(formula=name, var=var_name):
                    self.assertIn(var_name, data["vars"])
                    self.assertEqual(data["vars"][var_name]["default"], default)
                    self.assertIn(f"{{{{{var_name}}}}}", text)

        alias = load_formula(root, "github-issue-fix-base")["vars"]["mode"]
        self.assertEqual(alias["default"], "interactive")
        self.assertIn("alias", alias["description"])
        self.assertIn("gc.var.interaction_mode", alias["description"])

    def test_top_level_build_formulas_declare_methodology_metadata(self) -> None:
        gascity_root = pathlib.Path(__file__).resolve().parents[1]
        packs_root = gascity_root.parent
        for name, pack_dir in TOP_LEVEL_BUILD_FORMULA_PACKS.items():
            with self.subTest(formula=name):
                data = load_formula(packs_root / pack_dir, name)
                methodology = data.get("metadata", {}).get("gc", {}).get("methodology")
                self.assertIsNotNone(
                    methodology,
                    f"{name} must declare [metadata.gc.methodology]",
                )
                self.assertEqual(
                    set(methodology),
                    set(METHODOLOGY_METADATA_VOCABULARY),
                )
                self.assertEqual(methodology["implementation_strategy"], "drain")
                self.assertEqual(
                    methodology["allowed_drain_policies"],
                    ["separate", "same-session"],
                )
                self.assertEqual(
                    set(methodology["interaction_modes"]),
                    METHODOLOGY_METADATA_VOCABULARY["interaction_modes"],
                )
                self.assertEqual(
                    set(methodology["review_modes"]),
                    METHODOLOGY_METADATA_VOCABULARY["review_modes"],
                )

    def test_methodology_metadata_uses_only_allowed_vocabulary(self) -> None:
        gascity_root = pathlib.Path(__file__).resolve().parents[1]
        packs_root = gascity_root.parent
        pack_dirs = sorted(set(TOP_LEVEL_BUILD_FORMULA_PACKS.values()))
        declaring = []
        for pack_dir in pack_dirs:
            for path in sorted((packs_root / pack_dir / "formulas").glob("*.formula.toml")):
                data = tomllib.loads(path.read_text(encoding="utf-8"))
                methodology = data.get("metadata", {}).get("gc", {}).get("methodology")
                if methodology is None:
                    continue
                declaring.append((pack_dir, path.name))
                with self.subTest(pack=pack_dir, formula=path.name):
                    unknown_keys = set(methodology) - set(METHODOLOGY_METADATA_VOCABULARY)
                    self.assertFalse(
                        unknown_keys,
                        f"unknown methodology metadata keys: {sorted(unknown_keys)}",
                    )
                    strategy = methodology.get("implementation_strategy")
                    self.assertIn(
                        strategy,
                        METHODOLOGY_METADATA_VOCABULARY["implementation_strategy"],
                    )
                    drain_policies = methodology.get("allowed_drain_policies", [])
                    self.assertLessEqual(
                        set(drain_policies),
                        METHODOLOGY_METADATA_VOCABULARY["allowed_drain_policies"],
                    )
                    if strategy != "convoy-step":
                        self.assertTrue(
                            drain_policies,
                            "allowed_drain_policies may be empty only when "
                            'implementation_strategy = "convoy-step"',
                        )
                    interaction_modes = methodology.get("interaction_modes", [])
                    self.assertTrue(interaction_modes)
                    self.assertLessEqual(
                        set(interaction_modes),
                        METHODOLOGY_METADATA_VOCABULARY["interaction_modes"],
                    )
                    review_modes = methodology.get("review_modes", [])
                    self.assertTrue(review_modes)
                    self.assertLessEqual(
                        set(review_modes),
                        METHODOLOGY_METADATA_VOCABULARY["review_modes"],
                    )
        for name, pack_dir in TOP_LEVEL_BUILD_FORMULA_PACKS.items():
            self.assertIn((pack_dir, f"{name}.formula.toml"), declaring)

    def test_methodology_mode_vars_have_valid_defaults(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        for name, expected_defaults in MODE_VAR_DEFAULTS.items():
            resolved = resolve_formula(root, name)
            text = effective_formula_text(root, name)
            for var_name, default in expected_defaults.items():
                with self.subTest(formula=name, var=var_name):
                    self.assertIn(var_name, resolved["vars"])
                    self.assertEqual(resolved["vars"][var_name]["default"], default)
                    vocabulary = METHODOLOGY_METADATA_VOCABULARY[f"{var_name}s"]
                    if default == "":
                        # Only the issue-fix adapter alias normalization may
                        # leave interaction_mode empty at launch.
                        self.assertEqual(name, "github-issue-fix-base")
                        self.assertEqual(var_name, "interaction_mode")
                    else:
                        self.assertIn(default, vocabulary)
                    self.assertIn(f"{{{{{var_name}}}}}", text)

    def test_github_adapters_validate_methodology_compatibility(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        issue_snapshot = (
            root / "assets/workflows/github-issue-fix-base/snapshot.md"
        ).read_text(encoding="utf-8")
        for fragment in (
            "gc.var.interaction_mode",
            "gc formula show <formula-name> --json",
            "[metadata.gc.methodology]",
            "allowed_drain_policies",
            "interaction_modes",
            "review_modes",
            "convoy-step",
            "gc.github.methodology_compat=blocked",
            "gc.blocked_reason",
            "gc.failure_class=methodology_incompatible",
            "never ask questions",
        ):
            with self.subTest(asset="github-issue-fix-base/snapshot.md", fragment=fragment):
                self.assertIn(fragment, issue_snapshot)
        for selector in METHODOLOGY_FORMULA_VARS:
            with self.subTest(asset="github-issue-fix-base/snapshot.md", selector=selector):
                self.assertIn(f"{{{{{selector}}}}}", issue_snapshot)

        pr_snapshot = (
            root / "assets/workflows/github-pr-review/snapshot.md"
        ).read_text(encoding="utf-8")
        for fragment in (
            "gc formula show {{code_review_formula}} --json",
            "[metadata.gc.methodology]",
            "review_modes",
            "interaction_modes",
            "gc.github.methodology_compat=blocked",
            "gc.blocked_reason",
            "gc.failure_class=methodology_incompatible",
            "headless",
            "human_gate",
        ):
            with self.subTest(asset="github-pr-review/snapshot.md", fragment=fragment):
                self.assertIn(fragment, pr_snapshot)

        pr_run_review = (
            root / "assets/workflows/github-pr-review/run-review.md"
        ).read_text(encoding="utf-8")
        for fragment in (
            '--var interaction_mode="{{interaction_mode}}"',
            '--var review_mode="{{review_mode}}"',
        ):
            with self.subTest(asset="github-pr-review/run-review.md", fragment=fragment):
                self.assertIn(fragment, pr_run_review)

        issue_build = (
            root / "assets/workflows/github-issue-fix-base/build.md"
        ).read_text(encoding="utf-8")
        for fragment in ("gc.var.interaction_mode", "{{review_mode}}"):
            with self.subTest(asset="github-issue-fix-base/build.md", fragment=fragment):
                self.assertIn(fragment, issue_build)

        prepare = (root / "assets/workflows/build-base/prepare.md").read_text(encoding="utf-8")
        for fragment in (
            "[metadata.gc.methodology]",
            "gc.blocked_reason",
            "gc.failure_class=methodology_incompatible",
            "never ask questions",
            "derive the running formula from the claimed step bead's `gc.step_ref`",
            "gc formula show <running-formula> --json",
            "Do not inspect pack source directories",
            ".beads/config.yaml",
            "Close commands do not accept metadata flags",
            "gc bd update <claimed-step-id> --set-metadata 'gc.outcome=pass'",
            "gc bd close <claimed-step-id> --reason",
            "Do not pass `--set-metadata` or `--metadata` to `gc bd close`",
            "do not use\n`gc.outcome=success`",
        ):
            with self.subTest(asset="build-base/prepare.md", fragment=fragment):
                self.assertIn(fragment, prepare)

    def test_build_base_is_full_lifecycle_virtual_contract(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        data = load_formula(root, "build-base")

        self.assertTrue(data["internal"])
        self.assertTrue(data["target_required"])
        self.assertNotIn("catalog", data)
        self.assertEqual([step["id"] for step in data["steps"]], BUILD_BASE_STEPS)
        self.assertNotIn("compound", BUILD_BASE_STEPS)
        self.assertEqual(data["vars"]["implementation_target"]["default"], "gc.implementation-worker")
        for var_name, default in METHODOLOGY_FORMULA_VARS.items():
            self.assertEqual(data["vars"][var_name]["default"], default)

        route_by_step = {step["id"]: step["metadata"]["gc.run_target"] for step in data["steps"]}
        self.assertEqual(route_by_step["prepare"], "gc.run-operator")
        self.assertEqual(route_by_step["requirements"], "gc.requirements-planner")
        self.assertEqual(route_by_step["plan"], "gc.design-author")
        self.assertEqual(route_by_step["plan-review"], "gc.review-synthesizer")
        self.assertEqual(route_by_step["decompose"], "gc.task-decomposer")
        self.assertEqual(route_by_step["implement"], "{{implementation_target}}")
        self.assertEqual(route_by_step["implement-same-session"], "{{implementation_target}}")
        self.assertEqual(route_by_step["review"], "gc.implementation-reviewer")
        self.assertEqual(route_by_step["finalize"], "gc.run-operator")
        self.assertEqual(route_by_step["publish"], "gc.publisher")

        for step in data["steps"]:
            description = node_description(root, step)
            with self.subTest(step=step["id"]):
                self.assertIn("override", description.lower())
                self.assertIn("build-base", description)

        decompose = next(step for step in data["steps"] if step["id"] == "decompose")
        decompose_description = node_description(root, decompose)
        for fragment in (
            "gc.input_convoy_id",
            "implementation convoy",
            "workflow root bead",
            "before closing",
        ):
            with self.subTest(step="decompose", fragment=fragment):
                self.assertIn(fragment, decompose_description)

        prepare = next(step for step in data["steps"] if step["id"] == "prepare")
        prepare_description = node_description(root, prepare)
        for fragment in (
            "artifact_root: {{artifact_root}}",
            "context_path: {{context_path}}",
            "requirements_path: {{requirements_path}}",
            "plan_path: {{plan_path}}",
            "decomposition_path: {{decomposition_path}}",
            "drain_policy: {{drain_policy}}",
            "interaction_mode: {{interaction_mode}}",
            "review_mode: {{review_mode}}",
            "implementation_target: {{implementation_target}}",
            "planning_formula: {{planning_formula}}",
            "decomposition_formula: {{decomposition_formula}}",
            "implementation_formula: {{implementation_formula}}",
            "implementation_item_formula: {{implementation_item_formula}}",
            "code_review_formula: {{code_review_formula}}",
            "review_fix_formula: {{review_fix_formula}}",
            "max_iterations: {{max_iterations}}",
            "push: {{push}}",
            "open_pr: {{open_pr}}",
            "plain scalar strings",
            "--metadata",
            "--set-metadata 'key=value'",
            "Do not write",
            'values like `"false"` or `"10"`',
        ):
            with self.subTest(step="prepare", fragment=fragment):
                self.assertIn(fragment, prepare_description)

    def test_build_from_decompose_is_suffix_continuation_entrypoint(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        data = load_formula(root, "build-from-decompose")
        resolved = resolve_formula(root, "build-from-decompose")

        self.assertFalse(data["target_required"])
        self.assertEqual(data["extends"], ["build-from-decompose-base"])
        self.assertEqual(data["catalog"]["name"], "build-from-decompose")
        self.assertEqual({step["id"] for step in resolved["steps"]}, BUILD_FROM_DECOMPOSE_STEPS)
        self.assertNotIn("requirements", BUILD_FROM_DECOMPOSE_STEPS)
        self.assertNotIn("plan", BUILD_FROM_DECOMPOSE_STEPS)
        self.assertNotIn("plan-review", BUILD_FROM_DECOMPOSE_STEPS)

        required_vars = {
            "artifact_root",
            "requirements_path",
            "plan_path",
            "plan_review_path",
        }
        for var_name in required_vars:
            with self.subTest(var=var_name):
                self.assertTrue(resolved["vars"][var_name]["required"])

        expected_defaults = {
            "context_path": "",
            "decomposition_path": "",
            "drain_policy": "separate",
            "interaction_mode": "interactive",
            "review_mode": "agent",
            "implementation_target": "gc.implementation-worker",
            "decomposition_formula": "decomposition-base",
            "implementation_formula": "implement",
            "implementation_item_formula": "do-work-item",
            "code_review_formula": "review",
            "review_fix_formula": "fix-loop-base",
            "max_iterations": "10",
            "push": "false",
            "open_pr": "false",
        }
        for var_name, default in expected_defaults.items():
            with self.subTest(var=var_name):
                self.assertEqual(resolved["vars"][var_name]["default"], default)

        steps = {step["id"]: step for step in resolved["steps"]}
        self.assertEqual(steps["prepare-decompose"]["metadata"]["gc.run_target"], "gc.run-operator")
        self.assertEqual(steps["decompose"]["metadata"]["gc.run_target"], "gc.task-decomposer")
        self.assertEqual(steps["decompose"]["needs"], ["prepare-decompose"])
        self.assertEqual(steps["prepare-convoy"]["needs"], ["decompose"])
        self.assertEqual(steps["planning-body"]["needs"], ["prepare-convoy"])
        self.assertEqual(steps["implement"]["needs"], ["planning-body"])
        self.assertEqual(steps["implement"]["condition"], "{{drain_policy}} == separate")
        self.assertEqual(steps["implement"]["metadata"]["gc.run_target"], "{{implementation_target}}")
        self.assertEqual(steps["implement"]["drain"]["context"], "separate")
        self.assertEqual(steps["implement"]["drain"]["formula"], "do-work")
        self.assertEqual(steps["implement"]["drain"]["member_access"], "exclusive")
        self.assertEqual(steps["implement-same-session"]["needs"], ["planning-body"])
        self.assertEqual(steps["implement-same-session"]["condition"], "{{drain_policy}} == same-session")
        self.assertEqual(steps["implement-same-session"]["metadata"]["gc.run_target"], "{{implementation_target}}")
        self.assertEqual(steps["implement-same-session"]["drain"]["context"], "shared")
        self.assertEqual(steps["implement-same-session"]["drain"]["formula"], "do-work-item")
        self.assertEqual(steps["implement-same-session"]["drain"]["member_access"], "exclusive")
        self.assertEqual(steps["implement-same-session"]["drain"]["on_item_failure"], "skip_remaining")
        self.assertTrue(steps["implement-same-session"]["drain"]["item"]["single_lane"])
        self.assertEqual(steps["prepare-review"]["needs"], ["implement", "implement-same-session"])
        self.assertEqual(steps["review"]["needs"], ["prepare-review"])
        self.assertEqual(steps["repair-review"]["needs"], ["review"])
        self.assertEqual(steps["decide-repair"]["needs"], ["repair-review"])
        self.assertEqual(steps["review-body"]["needs"], ["decide-repair"])
        self.assertEqual(steps["finalize"]["needs"], ["review-body"])
        self.assertEqual(steps["publish"]["needs"], ["finalize"])

        text = effective_formula_text(root, "build-from-decompose")
        for fragment in (
            "continuation entrypoint",
            "requirements_path: {{requirements_path}}",
            "plan_path: {{plan_path}}",
            "plan_review_path: {{plan_review_path}}",
            "gc.input_convoy_id",
            "implementation convoy",
            "Do not rerun requirements, plan, or plan-review",
            "code_review_formula: {{code_review_formula}}",
            "review_fix_formula: {{review_fix_formula}}",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, text)

    def test_build_from_decompose_base_is_reusable_suffix_contract(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        data = load_formula(root, "build-from-decompose-base")
        resolved = resolve_formula(root, "build-from-decompose-base")

        self.assertTrue(data["internal"])
        self.assertFalse(data["target_required"])
        self.assertNotIn("catalog", data)
        self.assertEqual(data["extends"], ["build-from-convoy-base"])
        self.assertEqual({step["id"] for step in resolved["steps"]}, BUILD_FROM_DECOMPOSE_STEPS)

        for var_name in (
            "decomposition_formula",
            "implementation_formula",
            "implementation_item_formula",
            "code_review_formula",
            "review_fix_formula",
        ):
            with self.subTest(var=var_name):
                self.assertIn(var_name, resolved["vars"])

        text = effective_formula_text(root, "build-from-decompose-base")
        for fragment in (
            "continuation entrypoint",
            "concrete methodology packs extend this base",
            "Do not rerun requirements, plan, or plan-review",
            "gc.input_convoy_id",
            "implementation convoy",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, text)

    def test_build_continuation_bases_form_nested_suffix_chain(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        expected = {
            "build-from-review-base": {
                "extends": None,
                "steps": BUILD_FROM_REVIEW_STEPS,
            },
            "build-from-convoy-base": {
                "extends": ["build-from-review-base"],
                "steps": BUILD_FROM_CONVOY_STEPS,
            },
            "build-from-decompose-base": {
                "extends": ["build-from-convoy-base"],
                "steps": BUILD_FROM_DECOMPOSE_STEPS,
            },
            "build-from-plan-base": {
                "extends": ["build-from-decompose-base"],
                "steps": BUILD_FROM_PLAN_STEPS,
            },
            "build-from-requirements-base": {
                "extends": ["build-from-plan-base"],
                "steps": BUILD_FROM_REQUIREMENTS_STEPS,
            },
        }
        for formula, spec in expected.items():
            with self.subTest(formula=formula):
                data = load_formula(root, formula)
                resolved = resolve_formula(root, formula)
                self.assertTrue(data["internal"])
                self.assertFalse(data["target_required"])
                self.assertNotIn("catalog", data)
                if spec["extends"] is None:
                    self.assertNotIn("extends", data)
                else:
                    self.assertEqual(data["extends"], spec["extends"])
                self.assertEqual({step["id"] for step in resolved["steps"]}, spec["steps"])

        chain = resolve_formula(root, "build-from-requirements-base")
        steps = {step["id"]: step for step in chain["steps"]}
        self.assertEqual(steps["requirements"]["needs"], ["prepare-requirements"])
        self.assertEqual(steps["prepare-plan"]["needs"], ["requirements"])
        self.assertEqual(steps["plan"]["needs"], ["prepare-plan"])
        self.assertEqual(steps["plan-review"]["needs"], ["plan"])
        self.assertEqual(steps["prepare-decompose"]["needs"], ["plan-review"])
        self.assertEqual(steps["decompose"]["needs"], ["prepare-decompose"])
        self.assertEqual(steps["prepare-convoy"]["needs"], ["decompose"])
        self.assertEqual(steps["planning-body"]["needs"], ["prepare-convoy"])
        self.assertEqual(steps["implement"]["needs"], ["planning-body"])
        self.assertEqual(steps["implement-same-session"]["needs"], ["planning-body"])
        self.assertEqual(steps["prepare-review"]["needs"], ["implement", "implement-same-session"])
        self.assertEqual(steps["review"]["needs"], ["prepare-review"])
        self.assertEqual(steps["repair-review"]["needs"], ["review"])
        self.assertEqual(steps["decide-repair"]["needs"], ["repair-review"])
        self.assertEqual(steps["review-body"]["needs"], ["decide-repair"])
        self.assertEqual(steps["finalize"]["needs"], ["review-body"])
        self.assertEqual(steps["publish"]["needs"], ["finalize"])

    def test_build_from_review_blocked_results_are_healable_not_passed(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        resolved = resolve_formula(root, "build-from-review-base")
        steps = {step["id"]: step for step in resolved["steps"]}

        self.assertEqual(steps["repair-review"]["metadata"]["gc.run_target"], "gc.run-operator")
        self.assertEqual(steps["repair-review"]["description_file"], "../assets/workflows/build-from-review-base/repair-review.md")

        text = effective_formula_text(root, "build-from-review-base")
        for fragment in (
            "review_mode=report",
            "gc.build.repair_status",
            "gc.restart.entrypoint",
            "gc.restart.reason",
            "gc.outcome=fail",
            "Do not close the workflow root with `gc.outcome=pass`",
            "Publishing disabled or no-op status must never convert",
            # gc-0v22om: the engine derives the whole workflow's terminal
            # outcome from the graph SINK steps' outcomes (the build scope
            # body and publish, for this formula) -- not from the workflow
            # root's metadata. Root-only instructions let a worker record a
            # correct "blocked" root while still closing its own claimed
            # step (repair-review/publish) with gc.outcome=pass, because
            # "the step ran without an internal error" and "the reviewed
            # work was approved" are different things. Confirmed against two
            # real incidents (gcas-4iopbg, gcas-vezqmb) where exactly this
            # happened -- see gc-0v22om. Finalize is the exception
            # (gc-2ua7i): see test_finalize_records_a_blocked_build_once.
            "close THIS step's own claimed bead",
            "with the same outcome",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, text)
        for step_id in ("repair-review", "decide-repair", "publish"):
            with self.subTest(step=step_id):
                step_text = rendered_step_text(root, "build-from-review-base", step_id)
                self.assertIn("close THIS step's own claimed bead", step_text.replace("\n", " "))
                self.assertIn('--set-metadata "gc.outcome=fail"', step_text.replace("\n", " "))

    def test_build_from_family_stops_on_a_failed_step(self) -> None:
        # gc-2ua7i: a formula `needs` is satisfied when its predecessor
        # CLOSES, whatever its outcome. When plan review returned
        # changes_required, the prepare-decompose gate closed gc.outcome=fail
        # and every later step was still dispatched (decompose,
        # prepare-convoy, the implementation drain, prepare-review, review,
        # repair-review, finalize three times), and two builds went on to
        # implement the rejected plan and close pass. Scope membership is
        # what makes a failed step stop the build: the engine skips the
        # remaining members and closes the scope body with gc.outcome=fail.
        root = pathlib.Path(__file__).resolve().parents[1]
        for formula in BUILD_FROM_FAMILY:
            with self.subTest(formula=formula):
                steps = {step["id"]: step for step in resolve_formula(root, formula)["steps"]}
                has_planning = formula not in BUILD_FROM_REVIEW_ONLY
                self.assertEqual(BUILD_PLANNING_BODY in steps, has_planning)
                self.assertEqual(bool(BUILD_DRAIN_STEPS & set(steps)), has_planning)

                members: dict[str, set[str]] = {BUILD_PLANNING_BODY: set(), BUILD_REVIEW_BODY: set()}
                for step_id, step in steps.items():
                    scope = build_step_scope(step_id)
                    metadata = step["metadata"]
                    with self.subTest(step=step_id):
                        if scope is None:
                            if step_id in BUILD_SCOPE_BODIES:
                                self.assertEqual(metadata, BUILD_SCOPE_BODIES[step_id])
                                self.assertNotIn("check", step)
                                self.assertNotIn("drain", step)
                            else:
                                # Drains, finalize and publish cannot be
                                # skipped by a scope and cannot stop one.
                                for key in BUILD_SCOPE_KEYS:
                                    self.assertNotIn(key, metadata)
                            continue
                        members[scope].add(step_id)
                        self.assertEqual(metadata.get("gc.scope_ref"), scope)
                        self.assertEqual(metadata.get("gc.scope_role"), "member")
                        if step_id.startswith("prepare-"):
                            # Gates are fail-closed: a gate closed with no
                            # gc.outcome stops the build.
                            self.assertEqual(metadata.get("gc.on_fail"), "abort_scope")
                            if "check" in step:
                                # An input gate (gcas-6ut42h): one attempt,
                                # so no re-spawned attempt bead ever carries
                                # abort_scope.
                                self.assertIn(step_id, BUILD_INPUT_GATE_STEPS)
                                self.assertEqual(step["check"]["max_attempts"], BUILD_INPUT_GATE_MAX_ATTEMPTS)
                                self.assertIn("gc.build.artifact_schema", metadata)
                        else:
                            # Every other member stops the build only with an
                            # explicit gc.outcome=fail. For a checked step
                            # the engine copies step metadata onto each
                            # re-spawned attempt bead, so abort_scope would
                            # stop a build whose second attempt was closed
                            # with no gc.outcome and whose check then passed.
                            # For repair-review it would fail an approved
                            # build whose worker closed the bead bare.
                            self.assertNotIn("gc.on_fail", metadata)

                self.assertEqual(members[BUILD_REVIEW_BODY], BUILD_REVIEW_SCOPE_STEPS)
                for body_id, body_members in members.items():
                    if body_id not in steps:
                        self.assertEqual(body_members, set())
                        continue
                    with self.subTest(scope=body_id):
                        # A member waits only on members of its own scope, or
                        # (prepare-review) on the drains. It never waits on a
                        # scope body, finalize or publish.
                        for step_id in body_members:
                            allowed = body_members | (BUILD_DRAIN_STEPS if step_id == "prepare-review" else set())
                            self.assertLessEqual(set(steps[step_id].get("needs", [])), allowed)
                        # The body needs exactly the members no other member
                        # needs: the engine cannot close a body that is still
                        # blocked by a step it does not manage.
                        needed = {need for step_id in body_members for need in steps[step_id].get("needs", [])}
                        self.assertEqual(sorted(steps[body_id]["needs"]), sorted(body_members - needed))

                if has_planning:
                    self.assertEqual(steps[BUILD_PLANNING_BODY]["needs"], ["prepare-convoy"])
                self.assertEqual(steps[BUILD_REVIEW_BODY]["needs"], ["decide-repair"])
                # Finalize waits on the review body alone, so it runs once
                # whether the members passed or a scope was stopped.
                self.assertEqual(steps["finalize"]["needs"], [BUILD_REVIEW_BODY])
                self.assertEqual(steps["publish"]["needs"], ["finalize"])

    def test_a_failed_work_item_does_not_stop_the_build(self) -> None:
        # A drain closes gc.outcome=fail when one work item failed. In the
        # ascent store 16 of 36 build-from-plan builds whose drain closed
        # fail were repaired by review and closed pass (gcas-q43nx4,
        # gcas-l5qlkp). A drain inside a scope would stop all of them before
        # review, and a failed scope body fails the workflow root. So the
        # drains are outside both scopes: they wait on the planning body, so
        # a stopped planning scope makes the drain's own upstream check close
        # it without dispatching work, and prepare-review waits on the drain
        # itself and decides from the evidence.
        root = pathlib.Path(__file__).resolve().parents[1]
        for formula in BUILD_FROM_FAMILY:
            if formula in BUILD_FROM_REVIEW_ONLY:
                continue
            with self.subTest(formula=formula):
                steps = {step["id"]: step for step in resolve_formula(root, formula)["steps"]}
                for drain_id in sorted(BUILD_DRAIN_STEPS):
                    drain = steps[drain_id]
                    self.assertIn("drain", drain)
                    self.assertEqual(drain["needs"], [BUILD_PLANNING_BODY])
                    for key in BUILD_SCOPE_KEYS:
                        self.assertNotIn(key, drain["metadata"])
                self.assertEqual(steps["prepare-review"]["needs"], sorted(BUILD_DRAIN_STEPS))
                # No scope body waits on a drain, so a failed drain cannot
                # fail a body and through it the workflow root.
                for body_id in BUILD_SCOPE_BODIES:
                    self.assertFalse(set(steps[body_id]["needs"]) & BUILD_DRAIN_STEPS)

        text = rendered_step_text(root, "build-from-plan", "prepare-review")
        for fragment in (
            "**A drain that closed failed after running.**",
            "when any work item failed. That alone is not a reason to\nfail this gate",
            "pass when implementation evidence\nexists for the work that was done",
            # After a planning stop the drain never ran: prepare-review ends
            # the build without validating and without recording a symptom.
            "**The planning half stopped.** Check this before validating anything",
            "`gc.failure_reason=upstream_native_dependency_failed`: that drain never ran",
            "do not record anything on\nthe workflow root",
            '--reason "planning stopped; nothing to review"',
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, text)
        # Launched at review there is no planning half and no drain.
        self.assertNotIn(
            "The planning half stopped",
            rendered_step_text(root, "build-from-review", "prepare-review"),
        )

    def test_build_from_scope_metadata_survives_every_step_override(self) -> None:
        # A child formula's step replaces the parent's whole step, metadata
        # included. Each base that re-declares a parent step (prepare-review,
        # prepare-convoy, prepare-decompose, prepare-plan) must therefore
        # declare the scope membership itself. A formula in another pack that
        # extends a build-from-* base would fall outside this check, so none
        # may exist until it is brought under the documented contract.
        root = pathlib.Path(__file__).resolve().parents[1]
        declared = 0
        for formula in BUILD_FROM_FAMILY:
            for step in load_formula(root, formula).get("steps", []):
                scope = build_step_scope(step["id"])
                if scope is None:
                    continue
                declared += 1
                with self.subTest(formula=formula, step=step["id"]):
                    self.assertEqual(step["metadata"].get("gc.scope_ref"), scope)
                    self.assertEqual(step["metadata"].get("gc.scope_role"), "member")
        self.assertEqual(declared, 16)

        ledger = (root / "REQUIREMENTS.md").read_text(encoding="utf-8")
        for fragment in (
            "### Stopping On A Failed Step",
            "| `planning-body` | `build-from-convoy-base` |",
            "| `review-body` | `build-from-review-base` |",
            "A formula that extends a continuation base and overrides or adds a step must\ngive it the metadata in the tables",
            "a scope body must only need members of its own scope",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, ledger)
        packs_root = root.parent
        offenders = []
        for path in sorted(packs_root.glob("*/formulas/*.toml")):
            if path.parent.parent.name == "gascity":
                continue
            data = tomllib.loads(path.read_text(encoding="utf-8"))
            for parent in data.get("extends", []):
                if parent.startswith("build-from-"):
                    offenders.append(f"{path.relative_to(packs_root)} extends {parent}")
        self.assertEqual(offenders, [])

    def test_build_gates_record_restart_metadata_when_they_stop_the_build(self) -> None:
        # gc-2ua7i: the gate that stopped the build said nothing on the
        # workflow root, so the root ended with the last symptom
        # (missing implementation evidence, restart at build-from-review)
        # instead of the cause (plan review not approved, restart at
        # build-from-plan).
        root = pathlib.Path(__file__).resolve().parents[1]
        tails = {
            "planning": "the implementation\ndrain closes without dispatching any work. `prepare-review` then ends the\nbuild without a review, and `finalize` runs once",
            "review": "The engine skips `review`, `repair-review`, and `decide-repair` and runs\n`finalize` once",
        }
        for (formula, step_id), (scope, rows) in BUILD_GATE_RESTART_ROWS.items():
            with self.subTest(formula=formula, step=step_id):
                text = rendered_step_text(root, formula, step_id)
                for fragment in (
                    "## Closing this gate",
                    f"This step is a gate in the build's {scope} scope and carries\n`gc.on_fail=abort_scope`",
                    "counts as a failure and\nstops the build",
                    '--set-metadata "gc.outcome=pass"',
                    '--set-metadata "gc.outcome=fail"',
                    "Record the stop on the workflow root first",
                    '--set-metadata "gc.build.status=blocked"',
                    f'--set-metadata "gc.build.blocked_step={step_id}"',
                    '--set-metadata "gc.failure_class=<class from the table>"',
                    '--set-metadata "gc.restart.entrypoint=<entrypoint from the table>"',
                    '--set-metadata "gc.restart.reason=',
                    tails[scope],
                ):
                    self.assertIn(fragment, text)
                for failure_class, entrypoint in rows:
                    self.assertIn(f"| `{failure_class}` | `{entrypoint}` |", text)

        # A convoy whose work items are all closed was implemented already:
        # decomposing again would duplicate the work.
        for formula in ("build-from-plan", "build-from-convoy"):
            with self.subTest(formula=formula, case="already complete"):
                text = rendered_step_text(root, formula, "prepare-convoy")
                self.assertIn(
                    "| Every work item in the convoy is already closed, so nothing is left to implement "
                    "| `implementation_already_complete` | `build-from-review` |",
                    text,
                )
                self.assertIn("decomposing again would create duplicate work", text)

    def test_every_build_gate_in_the_family_carries_the_close_contract(self) -> None:
        # gc.on_fail=abort_scope is fail-closed: a gate closed with no
        # gc.outcome stops the build. Every prepare-* step of every
        # build-from-* formula must therefore tell the worker how to close.
        root = pathlib.Path(__file__).resolve().parents[1]
        gates = 0
        for formula in BUILD_FROM_FAMILY:
            for step in resolve_formula(root, formula)["steps"]:
                if not step["id"].startswith("prepare-"):
                    continue
                gates += 1
                with self.subTest(formula=formula, step=step["id"]):
                    text = rendered_step_text(root, formula, step["id"])
                    self.assertIn("## Closing this gate", text)
                    self.assertIn("carries\n`gc.on_fail=abort_scope`", text)
                    self.assertIn('--set-metadata "gc.outcome=pass"', text)
                    self.assertIn('--set-metadata "gc.outcome=fail"', text)
                    self.assertIn(f"gc.build.blocked_step={step['id']}", text)
        self.assertEqual(gates, 30)

    def test_a_rejected_plan_restarts_at_build_from_plan(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        for formula in ("build-from-requirements", "build-from-plan", "build-from-decompose"):
            with self.subTest(formula=formula):
                text = rendered_step_text(root, formula, "prepare-decompose")
                self.assertIn(
                    "| The plan-review verdict is `changes_required`, `blocked`, or `questions` "
                    "| `plan_review_not_approved` | `build-from-plan` |",
                    text,
                )
                self.assertIn("never a later entrypoint", text)
        review = rendered_step_text(root, "build-from-plan", "plan-review")
        for fragment in (
            "Always set `gc.outcome` on this step's own claimed bead before closing it",
            "A review that reached a verdict closes with `gc.outcome=pass`",
            "`prepare-decompose`, reads it and stops the build when it is not approved",
            "gc.build.blocked_step=plan-review",
            "gc.failure_class=plan_review_failed",
            "gc.restart.entrypoint=build-from-plan",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, review)

    def test_later_steps_keep_the_restart_record_of_the_step_that_stopped_the_build(self) -> None:
        # Both ends: every step that stops the build records it under the
        # same keys (repair-review included), and finalize keeps any recorded
        # gc.failure_class / gc.restart.entrypoint and derives one only when
        # neither is there.
        root = pathlib.Path(__file__).resolve().parents[1]
        expectations = {
            "repair-review": (
                "Read the workflow root first",
                "already carries a `gc.failure_class` or a `gc.restart.entrypoint`",
                "Keep that `gc.failure_class`,\n`gc.restart.entrypoint`, and `gc.restart.reason` exactly as recorded",
                "record only `gc.build.repair_status=blocked`",
                "Otherwise record `gc.build.repair_status=blocked`, `gc.build.status=blocked`,\n`gc.build.blocked_step=repair-review`",
                "gc.failure_class=review_repair_blocked",
                "- `gc.build.status=blocked`\n- `gc.build.blocked_step=repair-review`\n- `gc.failure_class=review_changes_required`",
                "Every stop this step records on the workflow root (report-mode `repairable`\nor `blocked`) also records `gc.build.status=blocked` and\n`gc.build.blocked_step=repair-review`",
            ),
            # gc-2n9i3: the approve/exhausted/blocked decision moved to the
            # step that runs after the fix loop closes.
            "decide-repair": (
                "Read the workflow root\nfirst",
                "already carries a `gc.failure_class` or a\n`gc.restart.entrypoint`",
                "exactly\nas recorded (gc-2ua7i); record only `gc.build.repair_status=blocked`",
                "`gc.build.repair_status=blocked`, `gc.build.status=blocked`,\n`gc.build.blocked_step=decide-repair`",
                "gc.failure_class=review_repair_blocked",
                "gc.failure_class=review_repair_exhausted",
                "Every stop this step records on the workflow root (`exhausted` or `blocked`)\nalso records `gc.build.status=blocked` and\n`gc.build.blocked_step=decide-repair`",
            ),
            "finalize": (
                "Read the workflow root before writing anything",
                "If it already carries a\n`gc.failure_class` or a `gc.restart.entrypoint`, a step recorded the stop",
                "`prepare-*` gate, `plan-review`, `repair-review`, or `decide-repair`",
                "exactly as recorded, and add `gc.build.status=blocked` when\nit is missing",
                "Never replace them with a later symptom",
                "the first stop is the cause",
                "Only when the root carries neither value did no step record the stop",
                "| plan artifact | `plan_artifact_invalid` | `build-from-plan` |",
                "| plan review (missing or not approved) | `plan_review_not_approved` | `build-from-plan` |",
                "| decomposition artifact or implementation convoy | `decomposition_artifact_invalid` | `build-from-decompose` |",
                "| implementation evidence | `implementation_evidence_missing` | `build-from-convoy` |",
                "| review report | `review_artifact_invalid` | `build-from-review` |",
                "| requirements artifact | `requirements_artifact_invalid` | `build-from-requirements` |",
            ),
        }
        for formula in ("build-from-plan", "build-from-review"):
            for step_id, fragments in expectations.items():
                text = rendered_step_text(root, formula, step_id)
                for fragment in fragments:
                    with self.subTest(formula=formula, step=step_id, fragment=fragment):
                        self.assertIn(fragment, text)

    def test_repair_review_bare_close_does_not_fail_an_approved_build(self) -> None:
        # decide-repair is the last member of the review scope (repair-review
        # before gc-2n9i3). With gc.on_fail=abort_scope a worker that closed
        # it with no gc.outcome after an approved review failed the scope
        # body, and through it the workflow root, while publish still ran and
        # published. Without it, a bare close leaves the outcome to finalize
        # and publish, which read the workflow root.
        root = pathlib.Path(__file__).resolve().parents[1]
        pass_rules = {
            "repair-review": "- `gc.build.repair_status` is `not_needed`, or `running` with\n  `decide-repair` blocked on the loop root (step 4):\n  `gc bd update \"<claimed-step-id>\" --set-metadata \"gc.outcome=pass\"`",
            "decide-repair": "- `gc.build.repair_status` is `not_needed` or `approved`:\n  `gc bd update \"<claimed-step-id>\" --set-metadata \"gc.outcome=pass\"`",
        }
        for formula in ("build-from-plan", "build-from-review"):
            steps = {step["id"]: step for step in resolve_formula(root, formula)["steps"]}
            for step_id, pass_rule in pass_rules.items():
                with self.subTest(formula=formula, step=step_id):
                    metadata = steps[step_id]["metadata"]
                    self.assertEqual(metadata.get("gc.scope_ref"), BUILD_REVIEW_BODY)
                    self.assertNotIn("gc.on_fail", metadata)
                    text = rendered_step_text(root, formula, step_id)
                    for fragment in (
                        "## Closing this step",
                        "Always set `gc.outcome` on this step's own claimed bead before closing it",
                        pass_rule,
                        "- Any other `gc.build.repair_status`:\n  `gc bd update \"<claimed-step-id>\" --set-metadata \"gc.outcome=fail\"`",
                        "A bead closed with no `gc.outcome` does not fail the build by itself",
                    ):
                        self.assertIn(fragment, text)

    def test_repair_is_a_launch_step_and_a_decision_step_blocked_on_the_loop(self) -> None:
        # gc-2n9i3: "Repair or block" held a run-operator slot for the whole
        # fix loop (4.5 h, 59 waiting records on 2026-10-10) polling a loop
        # that ran in another workflow. The formula cannot name a bead that
        # exists only at runtime in `needs`, so repair-review adds the bd
        # `blocks` edge itself -- the same edge the compiler wires for every
        # `needs` -- and closes; decide-repair is ready when the loop closes.
        root = pathlib.Path(__file__).resolve().parents[1]
        for formula in ("build-from-plan", "build-from-decompose", "build-from-convoy", "build-from-review"):
            steps = {step["id"]: step for step in resolve_formula(root, formula)["steps"]}
            with self.subTest(formula=formula):
                self.assertEqual(steps["decide-repair"]["needs"], ["repair-review"])
                self.assertEqual(steps["decide-repair"]["metadata"]["gc.run_target"], "gc.run-operator")
                self.assertEqual(steps["review-body"]["needs"], ["decide-repair"])
                launch = rendered_step_text(root, formula, "repair-review")
                for fragment in (
                    "It never waits for a loop itself",
                    'gc bd dep list "<claimed-step-id>" --direction=up --json',
                    # The compiler inserts a scope-check bead after every
                    # scope member, so decide-repair is two hops away.
                    'gc bd dep list "<scope-check-id>" --direction=up --json',
                    "ending in `repair-review-scope-check`",
                    'gc bd dep add "<decide-repair-bead-id>" "<loop-root-id>"',
                    "Add the edge BEFORE closing this step",
                    "`gc.build.repair_status=running`",
                    "Do not poll the loop, do not wait for it, and do not read its re-review",
                    "not to\n   the `decide-repair` bead",
                ):
                    self.assertIn(fragment, launch)
                for stale in (
                    "Keep this step open and claimed while that loop is open",
                    "gc.failure_class=review_repair_exhausted",
                ):
                    self.assertNotIn(stale, launch)
                decide = rendered_step_text(root, formula, "decide-repair")
                # gc-2n9i3, replacement loops (2026-10-11, gcas-cfi13w): the
                # edge pointed at the closed first loop only, so the engine
                # re-claimed decide-repair minutes after it launched attempt
                # 2 and the new claim could only park (four waiting records
                # in one night). The step now adds the same edge to the new
                # root and releases its claim: not closed (the scope check,
                # review-body and workflow-finalize are blocked on this one
                # bead, and a closed bead is never readied again) and not
                # parked (a wait-hold session keeps its pool slot).
                edge = 'gc bd dep add "<claimed-step-id>" --blocked-by "<new-loop-root-id>"'
                release = 'gc bd --rig "<rig>" unclaim "<claimed-step-id>" --if-assignee "<assignee>"'
                for fragment in (
                    "Confirm with `gc bd show \"<loop-root-id>\"` that it is closed",
                    "Do not poll it",
                    "MOST RECENT re-review artifact's own verdict",
                    "**The next attempt.**",
                    "fewer than max_iterations",
                    "gc.failure_class=review_repair_exhausted",
                    '--var "push={{push}}" \\\n  --var "open_pr={{open_pr}}"',
                    "BEFORE anything else, block this\nstep bead on it",
                    edge,
                    "## Handing this step back",
                    "a closed bead is never readied again",
                    release,
                    "Do not close this step, do not park it with `gc session wait`",
                    "Never\nrelease without the edge",
                    "never close this step while a\nloop it launched is still open",
                ):
                    self.assertIn(fragment, decide)
                # The edge lands before the release: a released step whose
                # blockers are all closed is claimed again immediately.
                handback = decide[decide.index("## Handing this step back"):]
                self.assertLess(decide.index(edge), decide.index("## Handing this step back"))
                self.assertIn(release, handback)
                for stale in (
                    'gc session wait "$SESSION_TARGET"',
                    "--on-beads",
                    "WAIT_NOTE",
                    "Keep this step claimed",
                    "park this session on the new loop root",
                ):
                    self.assertNotIn(stale, decide)
                self.assertNotIn("gc hook", decide)

    def test_fix_loop_launch_probes_the_environment_blocker_before_relaunching(self) -> None:
        # gc-vth8v4 (2026-10-18 Docker outage): decide-repair kept launching
        # fix loops while every Docker probe timed out, burning worker claims
        # and attempt budgets. Both launch points probe the blocker the
        # previous loop named, and a failing probe defers instead of launching.
        root = pathlib.Path(__file__).resolve().parents[1]
        for formula in ("build-from-plan", "build-from-decompose", "build-from-convoy", "build-from-review"):
            for step in ("repair-review", "decide-repair"):
                text = rendered_step_text(root, formula, step)
                flat = " ".join(text.split())
                with self.subTest(formula=formula, step=step):
                    for fragment in (
                        "Probe the environment before launching (gc-vth8v4)",
                        "timeout 20 docker info",
                        "df -Pk",
                        "nc -z -w 5",
                        "do NOT launch and do not count an attempt",
                        "gc.build.repair_deferred=repair deferred: <blocker> still present at <UTC time",
                        "once per 6 hours",
                        "gc.build.repair_deferred_mailed_at",
                        "DEFER_UNTIL=$(date -u -v+30M +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -d '+30 minutes' +%Y-%m-%dT%H:%M:%SZ)",
                        '--defer "$DEFER_UNTIL" --status in_progress',
                        "bd reads `m` in a relative `--defer` as MONTHS",
                        "gc bd show \"<claimed-step-id>\" --json | jq -r '.[0].defer_until'",
                        "match `$DEFER_UNTIL` to the minute",
                        "never leave a wrong deferral on the step",
                        "`--status in_progress` is required",
                        "Cap the deferral at 24 hours",
                        "gc.build.repair_deferred_first_at",
                        "gc.build.repair_status=blocked",
                        "gc.failure_class=review_repair_blocked",
                        "gc.restart.reason=environment",
                        "deferring since",
                        "names no environment blocker needs no probe: launch at once",
                        'gc bd --rig "<rig>" unclaim "<claimed-step-id>" --if-assignee "<assignee>"',
                        "Do not close the step, do not park it with `gc session wait`",
                    ):
                        self.assertIn(fragment, flat)
                    # The probe precedes the actual launch command line, not
                    # the probe block's own "Before the gc sling below" text.
                    probe = flat.index("Probe the environment before launching")
                    launch_cmd = flat.index('gc sling "<routed-to>" ')
                    self.assertLess(probe, launch_cmd)
                    # Deferral records the reason before it releases the claim.
                    defer = flat.index('--defer "$DEFER_UNTIL" --status in_progress')
                    self.assertLess(flat.index("gc.build.repair_deferred=repair deferred"), defer)
                    # The timestamp is computed before the update, and the
                    # read-back follows it, before the release.
                    self.assertLess(flat.index("DEFER_UNTIL=$(date -u"), defer)
                    readback = flat.index(".[0].defer_until", defer)
                    self.assertLess(readback, flat.index("unclaim", defer))
                    # bd parses a relative "+30m" as 30 months (gc-g8s5z2): the
                    # relative form may be named only as the thing not to use.
                    self.assertNotIn("--defer +30m --", flat)
                    self.assertEqual(flat.count("--defer +30m"), 1)
                    # No per-loop dev-server probe: nothing listens once the
                    # loop that served it has closed.
                    self.assertNotIn("dev server or service port unreachable", flat)
                    self.assertIn("Never probe a per-loop dev server", flat)

    def test_finalize_records_a_blocked_build_once(self) -> None:
        # gc-2ua7i: finalize was told to close its own bead gc.outcome=fail
        # when the build was blocked. The check loop counts a failed attempt
        # bead as a failed check without running the check script, so the
        # engine dispatched finalize three times to write the same blocked
        # report (root gcas-77oc4l: finalize.iteration.1..3, all fail).
        root = pathlib.Path(__file__).resolve().parents[1]
        for formula in ("build-from-plan", "build-from-review"):
            with self.subTest(formula=formula):
                steps = {step["id"]: step for step in resolve_formula(root, formula)["steps"]}
                text = rendered_step_text(root, formula, "finalize")
                for fragment in (
                    "close this bead with `gc.outcome=pass`",
                    "That holds for a\n`status: blocked` report as well",
                    "Do not close this bead with `gc.outcome=fail`\nbecause the build is blocked",
                    "up to three times",
                    "The workflow root closes `fail` from the failed scope",
                    "only when you could not write a valid final report at all",
                    "Do not run or repair\nthe skipped stages",
                    "list under `trace.upstream` only the artifacts\nthat exist",
                ):
                    self.assertIn(fragment, text)
                self.assertNotIn("then also close THIS step's own claimed", text)
                self.assertNotIn("with the same outcome", text)
                # A finalize whose report is invalid still fails: the artifact
                # check stays on the step with its bounded attempts.
                finalize = steps["finalize"]
                self.assertEqual(finalize["check"]["max_attempts"], BUILD_ARTIFACT_GATE_MAX_ATTEMPTS)
                self.assertEqual(finalize["check"]["check"]["path"], BUILD_ARTIFACT_CHECK_SCRIPT)
                self.assertEqual(
                    (
                        finalize["metadata"]["gc.build.artifact_schema"],
                        finalize["metadata"]["gc.build.artifact_path_keys"],
                    ),
                    FINAL_REPORT_GATE,
                )
                publish = rendered_step_text(root, formula, "publish")
                self.assertIn("Read that state from the workflow root", publish)
                self.assertIn("not from the finalize step's bead", publish)

        # What the new instruction relies on: the check reads the report, not
        # the bead outcome. A valid blocked report of a stopped build passes
        # on the first attempt, and a broken one still fails.
        valid = self._run_final_report_check(self._blocked_final_report())
        self.assertEqual(valid.returncode, 0, valid.stdout + valid.stderr)
        self.assertIn("build artifact valid", valid.stdout)
        broken = self._run_final_report_check(
            self._blocked_final_report(sections=("Summary", "Outcome", "Artifacts"))
        )
        self.assertNotEqual(broken.returncode, 0, broken.stdout + broken.stderr)
        self.assertIn("failed validation", broken.stderr)
        self.assertIn("Remaining Risks", broken.stderr)

    def test_repair_review_terminal_state_follows_final_verdict(self) -> None:
        # gc-jxl5x: workflow root gcas-gigyfp closed gc.outcome=fail /
        # gc.failure_class=review_repair_blocked even though its own final
        # re-review artifact read verdict=approved with 0 unresolved
        # findings (the work had already merged as PR #2412). The repair
        # loop must derive its terminal state from the LAST re-review
        # artifact's own verdict, not from whether the attempt counter
        # reached max_iterations, and finalize must independently re-check
        # that artifact before trusting a failing repair_status.
        root = pathlib.Path(__file__).resolve().parents[1]
        text = effective_formula_text(root, "build-from-review-base")
        for fragment in (
            "determined by re-reading",
            "MOST RECENT re-review artifact's own verdict",
            "attempt counter reached max_iterations",
            "also refresh `gc.build.review_verdict`",
            "gc.failure_class=review_repair_exhausted",
            "`review_repair_blocked` means a prerequisite\nwas missing, nothing else",
            "independently re-open the",
            "gc.failure_class=repair_status_contradicts_review",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, text)

    def test_publish_resolves_approved_commit_from_latest_review_only(self) -> None:
        # gc-ajt3i: continuation root gcas-p0g3rr's publish step closed with
        # "branch was already pushed at approved commit 00c89571d" -- the
        # PREVIOUS blocked run's pre-repair head -- while the real approved
        # commit from the final re-review (88bc1992f, three repair commits
        # later) was never pushed. PR #2462 opened on unreviewed-stale code.
        # The review/repair-review stages must record a single canonical
        # `gc.build.review_subject_commit` fresh at approval time, finalize
        # must not disturb it, and publish must resolve the approved commit
        # from it alone, checked against the actual remote ref -- never from
        # carried-over publish/implementation-summary metadata.
        root = pathlib.Path(__file__).resolve().parents[1]
        text = effective_formula_text(root, "build-from-review-base")
        for fragment in (
            "record `gc.build.review_subject_commit`",
            "resolved fresh right now from the actual reviewed\nworktree's `git rev-parse HEAD`",
            "never copied from `implementation_summary_path`",
            "also refresh `gc.build.review_verdict`,\n`gc.build.review_report_path`, and `gc.build.review_subject_commit`",
            "Do not blank, reset, or\notherwise touch `gc.build.review_subject_commit`",
            "Read `gc.build.review_subject_commit` on the workflow root. This is the\n   ONLY source of truth for the approved commit",
            "git ls-remote origin",
            "fast-forward push `gc.build.review_subject_commit` to",
            "gc.build.publish_pushed_commit",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, text)

    def test_implementation_steps_open_no_pr_and_make_one_skip_ci_checkpoint_push(self) -> None:
        # gc-5gm0d: a shared-drain implementation worker opened a ready
        # fernanja/ascent_app#2459 while build-from-plan's own
        # implement/review/repair-review/publish steps were all still open;
        # an automated merge sweep could have squash-merged it the moment CI
        # went green. gc-68exu then opened a DRAFT before review so CI could
        # run first. gc-gef2p8 (reviewer-first) reverses the order: on
        # 2026-10-17 four pushes cost about 50 machine-minutes of CI and an
        # hour of waiting, and the defects were found by the reviewer's own
        # local runs. The implementation step now ends with a local commit, a
        # recorded hand-off and one `[skip ci]` checkpoint push; it opens no
        # pull request, so nothing can be merged before the publish step.
        root = pathlib.Path(__file__).resolve().parents[1]
        for formula in ("implementation-base", "do-work", "implementation-item-base", "do-work-item"):
            with self.subTest(formula=formula):
                text = " ".join(effective_formula_text(root, formula).split())
                for fragment in (
                    "Hand off by local commit (reviewer-first, gc-gef2p8).",
                    "CI does not run before review",
                    "CI runs once, on the commit the reviewer approved, in the publish step",
                    "this step ends with a commit, a recorded hand-off and one checkpoint push",
                    "It does not open a pull request and it does not wait for CI",
                    "carries the tag `[skip ci]`",
                    "the branch's required checks stay pending, so nothing can merge it before the publish step",
                    '`gc bd update "<workflow-root-id>" --set-metadata "gc.build.handoff_commit=$(git rev-parse HEAD)" '
                    '--set-metadata "gc.build.handoff_branch=<work-branch>"`',
                    "Make exactly one checkpoint push",
                    "Do not run `gh pr create`: no pull request exists until the publish step opens one.",
                    "`make preflight-fast` (or the rig's documented fast gate)",
                    "A failing test is fixed; it is never skipped, quarantined or re-baselined away.",
                    "Do not run the full browser suite or the real-server suites here",
                    "When push or open_pr is not `true`, make no checkpoint push and open no pull request",
                ):
                    self.assertIn(fragment, text)
                # The step never opens, readies or waits on a pull request.
                self.assertNotIn("gh pr create --draft", text)
                self.assertNotIn("gh pr ready", text)
                self.assertNotIn("gh pr checks", text)
                self.assertNotIn("--watch", text)
                self.assertNotIn("Hand off with " "green CI", text)  # the CI-first section is gone
                self.assertNotIn("draft or otherwise", text)

    def test_handoff_steps_are_gated_on_a_recorded_local_commit(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]

        for (formula_name, step_id), (script, doc) in CI_GREEN_HANDOFF_STEPS.items():
            with self.subTest(formula=formula_name, step=step_id):
                formula = load_formula(root, formula_name)
                step = {node["id"]: node for node in formula["steps"]}[step_id]
                self.assertEqual(step["check"]["max_attempts"], 3)
                self.assertEqual(
                    step["check"]["check"],
                    {"mode": "exec", "path": f"../assets/scripts/checks/{script}", "timeout": CI_GATE_CHECK_TIMEOUT},
                )
                for var_name in ("push", "open_pr"):
                    self.assertEqual(formula["vars"][var_name]["default"], "false")
                self.assertIn("gc-gef2p8", formula["vars"]["push"]["description"])
                # Compare on one line: these paragraphs are re-wrapped per doc.
                text = " ".join((root / "assets" / "workflows" / doc).read_text(encoding="utf-8").split())
                fix_loop = formula_name == "fix-loop-base"
                for fragment in (
                    "gc-gef2p8",
                    "push {{push}} and open_pr {{open_pr}}",
                    # Reviewer-first: a local commit, a recorded hand-off, one
                    # skip-ci checkpoint push, no pull request, no CI wait.
                    "CI runs once, on the",
                    "in the publish step",
                    "`[skip ci]`",
                    "gc.build.handoff_commit=$(git rev-parse HEAD)",
                    "gc.build.handoff_branch=<",
                    "git push origin",
                    "fast-forward only",
                    "never bypass them",
                    "skipped: no publishing intent",
                    # The worker fixes what it broke, and never by weakening a
                    # test.
                    "A failing test is fixed; it is never skipped, quarantined or re-baselined away.",
                    # The honest exit when the local pass cannot be made green.
                    "do not weaken, skip or re-baseline a test",
                    HARD_FAILURE_CLOSE_COMMAND,
                    "`gc.failure_class=hard` ends the step at once",
                    "is not an attempt",
                    "`INFRA` rather than `FAIL`",
                ):
                    self.assertIn(fragment, text, f"{doc} lost: {fragment}")
                # fix-loop-base states the retry rule per attempt (gc-80xjc5):
                # its scope makes an explicit fail terminal from attempt 2 on.
                self.assertIn(
                    "the check gate then drives a new attempt, up to three in all"
                    if fix_loop
                    else "a failed outcome without it is handed back as a new attempt, up to three times",
                    text,
                    f"{doc} lost: its retry rule",
                )
                if fix_loop:
                    self.assertIn(MANUAL_HANDOFF_ANCESTOR_COMMAND, text)
                    self.assertIn("../assets/scripts/checks/handoff-commit-ancestor.sh", text)
                    self.assertIn("is an ancestor of the branch head", text)
                else:
                    self.assertIn(MANUAL_PR_CI_GREEN_COMMAND, text)
                    self.assertIn("../assets/scripts/checks/pr-ci-green.sh", text)
                    self.assertIn("`reviewer-first: CI deferred to publish`", text)
                # No CI wait of any kind before review: it moved to publish.
                self.assertNotIn(BOUNDED_CI_WAIT_COMMAND, text)
                self.assertNotIn(BOUNDED_RUN_WAIT_COMMAND, text)
                self.assertNotIn("gh pr checks", text)
                self.assertNotIn("gh run watch", text)
                self.assertNotIn("gh pr create --draft", text)
                self.assertNotIn("gh pr ready", text)
                self.assertNotIn("pr-ci-green.sh` (CI, above)", text)

        # The wrapper really chains both gates, artifact first.
        wrapper = (root / "assets" / "scripts" / "checks" / "implementation-handoff-valid.sh").read_text(
            encoding="utf-8"
        )
        # Exit codes pass through (75 is "no verdict", not a failed attempt).
        self.assertLess(
            wrapper.index('"$SCRIPT_DIR/build-artifact-valid.sh" || exit $?'),
            wrapper.index('"$SCRIPT_DIR/handoff-commit-ancestor.sh" || exit $?'),
        )
        self.assertLess(
            wrapper.index('"$SCRIPT_DIR/handoff-commit-ancestor.sh" || exit $?'),
            wrapper.index('exec "$SCRIPT_DIR/pr-ci-green.sh"'),
        )
        self.assertNotIn("|| exit 1", wrapper.split("SCRIPT_DIR=", 1)[1].split("done", 1)[1])

    def test_implement_steps_record_the_handoff_keys_in_the_close_checklist(self) -> None:
        # gc-jhuzd0: two of the first four reviewer-first items closed with a
        # correct checkpoint on origin and no hand-off keys. The instruction is
        # a numbered checklist item right before the item that closes the step,
        # and the gate that enforces it is named in all four variants.
        root = pathlib.Path(__file__).resolve().parents[1]
        for doc in (
            "do-work/implement.md",
            "do-work-item/implement-item.md",
            "implementation-base/implement.md",
            "implementation-item-base/implement-item.md",
        ):
            with self.subTest(doc=doc):
                text = (root / "assets" / "workflows" / doc).read_text(encoding="utf-8")
                flat = " ".join(text.split())
                record = text.index("\n4. Record the hand-off keys on this workflow's root")
                gate = text.index("\n5. Before closing, run the gate yourself")
                close = text.index("\n6. Close the step only after the keys read back.")
                self.assertLess(record, gate)
                self.assertLess(gate, close)
                # The record item is no longer a paragraph above the list.
                self.assertEqual(text.count("--set-metadata \"gc.build.handoff_commit=$(git rev-parse HEAD)\""), 1)
                for fragment in (
                    "Both keys, on the root, every time",
                    "A `FAIL` names the two `gc bd update` calls",
                    "`handoff-commit-ancestor: PASS`",
                    "`../assets/scripts/checks/handoff-commit-ancestor.sh` (the keys), then `../assets/scripts/checks/pr-ci-green.sh`",
                    "or no `gc.build.handoff_branch` recorded on the root",
                    "assets/scripts/checks/handoff-commit-ancestor.sh",
                ):
                    self.assertIn(fragment, flat, f"{doc} lost: {fragment}")

    def test_summarize_derives_missing_item_handoff_keys_before_bridging(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        text = " ".join(
            (root / "assets" / "workflows" / "build-base" / "summarize-implementation.md").read_text(encoding="utf-8").split()
        )
        for fragment in (
            "Before you record the bridge above, check every item root",
            "(`gc.var.push` and `gc.var.open_pr` both `true` on the workflow root), derive them",
            "Read that item's close reason and its implementation summary for the branch and the commit sha",
            "`git cat-file -e <sha>^{commit}`",
            "`git merge-base --is-ancestor <sha> origin/<branch>`",
            "carries a `[skip ci]` tag",
            "the branch is not the default branch",
            "Record the derived pair on the item root AND on the workflow root",
            "which items you derived, from which text, and which checks passed",
            "Fail only when nothing can be derived",
            "`gc.failure_class=hard`",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, text)
        self.assertLess(text.index("Before you record the bridge above"), text.index("When no item recorded a hand-off and the workflow does not publish"))

    def test_the_documented_wait_wrapper_bounds_the_wait_and_never_reports_a_killed_wait_as_success(self) -> None:
        if shutil.which("perl") is None:
            self.skipTest("perl is not installed")

        def wrapped(seconds: str, *command: str) -> int:
            return subprocess.run(
                ["perl", "-e", BOUNDED_CI_WAIT_PERL, seconds, *command], capture_output=True, timeout=30, check=False
            ).returncode

        self.assertEqual(wrapped("10", "true"), 0)
        self.assertEqual(wrapped("10", "sh", "-c", "exit 1"), 1)  # gh pr checks: a check failed
        self.assertEqual(wrapped("10", "sh", "-c", "exit 8"), 8)  # gh pr checks: still pending
        self.assertEqual(wrapped("1", "sleep", "20"), 124)  # the bound
        # A wait that was killed did not finish: `$? >> 8` alone reported 0.
        self.assertEqual(wrapped("10", "sh", "-c", "kill -KILL $$"), 137)
        self.assertEqual(wrapped("10", "sh", "-c", "kill -TERM $$"), 143)

    def test_ci_gate_checks_time_out_sooner_than_the_other_artifact_gates(self) -> None:
        # An infrastructure error holds the gate until the check timeout, and
        # the rig's dispatcher runs one check at a time.
        root = pathlib.Path(__file__).resolve().parents[1]
        self.assertEqual(CI_GATE_CHECK_TIMEOUT, "2m")
        for (formula_name, step_id), (script, _doc) in CI_GREEN_HANDOFF_STEPS.items():
            with self.subTest(formula=formula_name, step=step_id):
                step = {node["id"]: node for node in load_formula(root, formula_name)["steps"]}[step_id]
                self.assertEqual(step["check"]["check"]["timeout"], "2m")
        # A wrapper never turns "no verdict" (75) into a failed attempt (1).
        for wrapper in ("implementation-handoff-valid.sh", "preflight-evidence-valid.sh"):
            text = (root / "assets" / "scripts" / "checks" / wrapper).read_text(encoding="utf-8")
            with self.subTest(wrapper=wrapper):
                self.assertIn('"$SCRIPT_DIR/build-artifact-valid.sh" || exit $?', text)
                self.assertNotIn('build-artifact-valid.sh" || exit 1', text)

    def test_review_family_reaches_every_review_through_a_gated_handoff(self) -> None:
        # build-from-plan / -decompose / -convoy: the first review follows the
        # implement drain, whose items run do-work (separate sessions) or
        # do-work-item (one shared session); every later review is the fix
        # loop's re-review, which follows apply-fixes.
        root = pathlib.Path(__file__).resolve().parents[1]
        for formula_name in ("build-from-plan", "build-from-decompose", "build-from-convoy"):
            with self.subTest(formula=formula_name):
                formula = resolve_formula(root, formula_name)
                steps = {step["id"]: step for step in formula["steps"]}
                self.assertEqual(steps["implement"]["drain"]["formula"], "do-work")
                self.assertEqual(steps["implement-same-session"]["drain"]["formula"], "do-work-item")
                self.assertEqual(steps["prepare-review"]["needs"], ["implement", "implement-same-session"])
                self.assertEqual(steps["review"]["needs"], ["prepare-review"])
                self.assertEqual(formula["vars"]["review_fix_formula"]["default"], "fix-loop-base")
                for var_name in ("push", "open_pr"):
                    self.assertIn(var_name, formula["vars"])

        fix_loop = load_formula(root, "fix-loop-base")
        steps = {step["id"]: step for step in fix_loop["steps"]}
        self.assertEqual(steps["re-review"]["needs"], ["apply-fixes"])
        self.assertEqual(
            pathlib.PurePosixPath(steps["apply-fixes"]["check"]["check"]["path"]).name, "handoff-commit-ancestor.sh"
        )

        apply_fixes = (root / "assets/workflows/fix-loop-base/apply-fixes.md").read_text(encoding="utf-8")
        for fragment in (
            "It opens no pull request and waits for no CI",
            '--set-metadata "gc.build.handoff_commit=$(git rev-parse HEAD)" --set-metadata "gc.build.handoff_branch=<branch>"',
            "opening it, waiting for its checks and marking it ready belong\n   exclusively to the publish step.",
            "the re-review does not start",
            "run `git checkout --detach` in your own directory",
            # A worktree with someone else's uncommitted work ends the step in
            # one attempt; a plain failed outcome would be re-dispatched three
            # times into the same worktree.
            "Do not touch it. Close this step as a hard failure and name the path:",
            '--set-metadata gc.failure_class=hard --set-metadata "gc.failure_reason=uncommitted work on <branch> in <path>"',
            "Without `gc.failure_class=hard` the\n  step is handed back as a new attempt, up to three times",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, apply_fixes)
        self.assertNotIn("Close this step with a failed outcome", apply_fixes)

        # The build passes its publishing intent into the loop it launches.
        for formula_name in ("build-from-plan", "build-from-review"):
            repair = rendered_step_text(root, formula_name, "repair-review")
            with self.subTest(formula=formula_name, step="repair-review"):
                self.assertIn('--var "push={{push}}" \\\n     --var "open_pr={{open_pr}}"', repair)

        # Reviewer-first (gc-gef2p8): reviewers review the local hand-off
        # commit, not a pull request, and run what CI does not.
        for doc in ("build-from-review-base/review.md", "fix-loop-base/re-review.md"):
            text = " ".join((root / "assets" / "workflows" / doc).read_text(encoding="utf-8").split())
            with self.subTest(doc=doc):
                self.assertIn("Review the local hand-off commit (reviewer-first, gc-gef2p8).", text)
                self.assertIn("`gc.build.handoff_commit`", text)
                self.assertIn("Do not consult the pull request list or `gh pr checks`", text)
                self.assertIn("its check list is not evidence at this stage", text)
                # gc-65qlw7 (commit 8ad3dfc5): the breadth follows review_verification_scope;
                # the full browser suite is the `full` setting, not the default.
                self.assertIn("`review_verification_scope` = `{{review_verification_scope}}`", text)
                self.assertIn("never the full browser suite", text)
                self.assertIn("complete browser suite on every configured device profile", text)
                self.assertIn("real-server suites", text)
                self.assertIn("a second run only after a failed first one", text)
                self.assertNotIn("Start with the automated checks, before reading any code.", text)
                self.assertNotIn("a gate that recorded `skipped` proves nothing", text)
                self.assertNotIn("Review the commit at the pull request head.", text)

    def test_review_fixes_bridge_terminate_conflict_and_fast_forward(self) -> None:
        # gc-pe5m23: the five prose fixes from the independent review of the
        # reviewer-first branch. Each fragment is the sentence a worker obeys.
        root = pathlib.Path(__file__).resolve().parents[1]

        def flat(doc: str) -> str:
            return " ".join((root / "assets" / "workflows" / doc).read_text(encoding="utf-8").split())

        # BEHAVIOR-1: the summarize step carries the item hand-off to the build root.
        for doc in ("build-base/summarize-implementation.md",):
            text = flat(doc)
            for fragment in (
                "Bridge the hand-off from the items to the build root (reviewer-first, gc-gef2p8).",
                "`gc.build.handoff_commit` and `gc.build.handoff_branch` on its own item root",
                "in the drain order",
                "Record the values of the LAST item",
                "`gc.build.handoff_items`, the ordered item root ids",
                '--set-metadata "gc.build.handoff_items=<item-root-1>,<item-root-2>"',
            ):
                with self.subTest(doc=doc, fragment=fragment):
                    self.assertIn(fragment, text)
        review = flat("build-from-review-base/review.md")
        for fragment in (
            "the `summarize-implementation` step writes these there",
            "`gc.build.handoff_items`",
            "taking the last item's",
        ):
            with self.subTest(doc="review.md", fragment=fragment):
                self.assertIn(fragment, review)
        self.assertLess(review.index("on this workflow's root. For a build with"), review.index("when the root carries none"))

        # BEHAVIOR-2 and BEHAVIOR-4: publish hands back once and never loops CI.
        for formula_name in ("build-from-plan", "build-from-decompose", "build-from-review"):
            text = " ".join(rendered_step_text(root, formula_name, "publish").split())
            for fragment in (
                "**Hand back to the fix loop ONCE.**",
                "If it is already `ci_red`, this is the second red result: do not launch a second loop.",
                "Fail this step with reason `ci_red_unresolved` and the failing check names",
                "never a reason to launch a second loop",
                "`gh pr view <number> --json mergeable,mergeStateStatus`",
                "On `mergeStateStatus` `DIRTY` or `mergeable` `CONFLICTING`",
                "Do not enter it.",
                '--set-metadata "gc.build.publish_status=conflicting"',
                "the fix pass merges the default branch into the work branch",
                "`gc.build.publish_reason=conflicting_unresolved`",
            ):
                with self.subTest(formula=formula_name, fragment=fragment):
                    self.assertIn(fragment, text)
            self.assertLess(text.index("A pull request that conflicts with its base never enters the wait"), text.index(BOUNDED_CI_WAIT_COMMAND))
            self.assertLess(text.index("If it is already `ci_red`"), text.index("hand the build back to the fix loop for one more LOCAL round"))

        # BEHAVIOR-5: the first git step of a fix pass is a fast-forward.
        apply_fixes = flat("fix-loop-base/apply-fixes.md")
        for fragment in (
            "Your first git step, before any edit or commit, is to fast-forward to origin:",
            "`git fetch origin <branch> && git merge --ff-only origin/<branch>`",
            "empty `chore: run CI` commit",
            "that is a finding, not something to force",
            "never `git push --force`",
        ):
            with self.subTest(doc="apply-fixes.md", fragment=fragment):
                self.assertIn(fragment, apply_fixes)
        self.assertLess(apply_fixes.index("Your first git step"), apply_fixes.index("Hand the fix to re-review by local commit"))

    def test_do_work_implement_steps_get_plan_path_and_read_the_plan_first(self) -> None:
        """gc-5vxekl: the item implement steps declare plan_path and open the plan before the first edit."""
        pack_root = pathlib.Path(__file__).resolve().parents[1]
        for formula, step in (("do-work", "do-work/implement.md"), ("do-work-item", "do-work-item/implement-item.md")):
            with self.subTest(formula=formula):
                declared = tomllib.loads((pack_root / "formulas" / f"{formula}.formula.toml").read_text(encoding="utf-8"))
                self.assertEqual(declared["vars"]["plan_path"]["default"], "")
                text = (pack_root / "assets/workflows" / step).read_text(encoding="utf-8")
                self.assertIn("Read the plan before the first edit", text)
                self.assertIn("{{plan_path}}", text)
                self.assertIn("every file\nunder `decompose/`", text)

    def test_p2_plan_and_decompose_prompts_carry_the_kaizen_rules(self) -> None:
        """gc-rj3y7l, gc-pan2mo, gc-4ej42j, gc-lznew2, gc-7ecy9q: each rule is in the prompts that own it."""
        w = pathlib.Path(__file__).resolve().parents[1] / "assets/workflows"

        def read(name: str) -> str:
            return " ".join((w / name).read_text(encoding="utf-8").split())

        for plan in ("build-from-plan-base/plan.md", "build-basic/plan.md"):
            for fragment in ("found by run", "[unrun]", "REMOVED and ADDED"):
                with self.subTest(doc=plan, fragment=fragment):
                    self.assertIn(fragment, read(plan))
        for review in ("build-from-plan-base/plan-review.md", "build-basic/plan-review.md"):
            for fragment in ("Reject an unmarked command", "must name every gate that enforces that rule"):
                with self.subTest(doc=review, fragment=fragment):
                    self.assertIn(fragment, read(review))
        self.assertIn("gc.failure_class=hard", read("build-from-plan-base/plan.md"))
        self.assertIn("plan_questions_open", read("build-from-plan-base/prepare-decompose.md"))
        for decompose in ("build-from-decompose-base/decompose.md", "build-basic/decompose.md"):
            with self.subTest(doc=decompose):
                self.assertIn("names every gate that enforces that rule", read(decompose))

    def test_test_evidence_lane_mutates_only_in_a_scratch_worktree(self) -> None:
        """gc-pajj1b: mutation checks and pre-fix reproductions never run in the shared implementation worktree."""
        lane = pathlib.Path(__file__).resolve().parents[1] / "assets/workflows/build-basic-review/{target}.test-evidence-review.md"
        text = " ".join(lane.read_text(encoding="utf-8").split())
        for fragment in (
            "Mutate only in a scratch worktree",
            'git worktree add --detach "$WT" <subject sha>',
            'git worktree remove --force "$WT"',
            "must print the same thing",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, text)
        self.assertLess(text.index("Mutate only in a scratch worktree"), text.index("Accept a fix for an intermittent"))

    def test_review_finalize_stamps_a_docs_only_fix_pass_and_apply_narrows_wording_only(self) -> None:
        """gc-14ie59: a docs-only tail after the approved subject is stamped; any other delta re-enters review."""
        w = pathlib.Path(__file__).resolve().parents[1] / "assets/workflows/build-basic-review"

        def read(name: str) -> str:
            return " ".join((w / name).read_text(encoding="utf-8").split())

        apply_text = read("{target}.apply-review-findings.md")
        for fragment in ("`Subject: <git rev-parse HEAD> on <branch>`", "Delta since the approved subject:", "set `iterate` instead"):
            with self.subTest(doc="apply", fragment=fragment):
                self.assertIn(fragment, apply_text)
        finalize = read("{target}.md")
        for fragment in (
            "subject advanced by a wording-only fix pass",
            "lists only documentation files",
            "write `status: changes_required`",
        ):
            with self.subTest(doc="finalize", fragment=fragment):
                self.assertIn(fragment, finalize)

    def test_checkpoint_push_steps_check_the_skip_ci_tag_with_the_gate_pattern(self) -> None:
        """gc-5y2kzi: the tag is checked before the push job, with the pattern handoff-commit-ancestor.sh uses."""
        pack_root = pathlib.Path(__file__).resolve().parents[1]
        script = (pack_root / "assets/scripts/checks/handoff-commit-ancestor.sh").read_text(encoding="utf-8")
        pattern = r"\[(skip ci|ci skip|no ci|skip actions|actions skip)\]|^skip-checks: true[[:space:]]*$"
        self.assertIn(pattern, script)
        for relative in (
            "do-work/implement.md",
            "implementation-base/implement.md",
            "implementation-item-base/implement-item.md",
            "do-work-item/implement-item.md",
            "fix-loop-base/apply-fixes.md",
        ):
            with self.subTest(step=relative):
                text = (pack_root / "assets/workflows" / relative).read_text(encoding="utf-8")
                self.assertIn(f"git log -1 --format=%B | grep -Eq '{pattern}'", text)
                self.assertLess(text.index("check the tag on the head commit"), text.index("Make exactly one checkpoint push"))

    def test_publish_runs_ci_once_and_marks_the_draft_ready_on_green(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        for formula_name in ("build-from-plan", "build-from-decompose", "build-from-review"):
            raw = rendered_step_text(root, formula_name, "publish")
            text = " ".join(raw.split())
            for fragment in (
                # Every safety rule the publish step already had.
                "Read `gc.build.review_subject_commit` on the workflow root. This is the ONLY source of truth for the approved commit",
                "git ls-remote origin",
                "fast-forward push `gc.build.review_subject_commit` to",
                "do NOT open a PR, do NOT report `not_published`/`noop`",
                "gc.build.publish_pushed_commit",
                "never skip or bypass a hook to get the push through",
                # BEHAVIOR-4: the one push that runs CI.
                "**without a skip-CI tag** (reviewer-first, gc-gef2p8",
                "`[skip ci]`, `[ci skip]`, `[no ci]`, `[skip actions]`, `[actions skip]`",
                'put an empty commit on top of it first, in the scratch worktree below: `git commit --allow-empty -m "chore: run CI (<source-bead-id>)"`',
                "`git diff --quiet <approved> <tip>`",
                "**This step runs CI, once (reviewer-first, gc-gef2p8).**",
                "`gh pr list --head <branch> --state open --json number,isDraft,headRefOid,url`",
                "`gh pr create --draft --base <default-branch> --head <branch>",
                '--title "<what changed> (<source-bead-id>)"',
                "Never open it ready",
                "One open pull request (a second publish, after a red check): do not open a second.",
                "More than one: fail closed and name them",
                "leave an existing draft exactly as it is: do not mark it ready and do not close it",
                # The bounded wait and the pinned judge.
                BOUNDED_CI_WAIT_COMMAND,
                "a check that sat `queued` or `waiting` through a whole wait is stuck",
                "assets/scripts/checks/pr-ci-green.sh",
                "--repo <owner>/<repo> --pr <number> --commit <gc.build.publish_pushed_commit>",
                "mark the pull request ready, `gh pr ready <number>`",
                # A red required check: names recorded, one more local round.
                "never retry CI blind",
                "gc.build.publish_ci_failures=<name>: <url>",
                "gc.build.publish_status=ci_red",
                "hand the build back to the fix loop for one more LOCAL round",
                "`gc bd dep add \"<claimed-step-id>\" \"<loop-root-id>\"`",
                "unclaim \"<claimed-step-id>\" --if-assignee",
                "ci_red_unresolved",
            ):
                with self.subTest(formula=formula_name, fragment=fragment):
                    self.assertIn(fragment, text)
            self.assertLess(
                text.index("Only after the remote branch tip is confirmed to be"),
                text.index("**This step runs CI, once (reviewer-first, gc-gef2p8).**"),
            )
            # Push first, then the pull request, then the wait, then ready.
            self.assertLess(text.index("`gh pr create --draft"), text.index(BOUNDED_CI_WAIT_COMMAND))
            self.assertLess(text.index(BOUNDED_CI_WAIT_COMMAND), text.index("mark the pull request ready, `gh pr ready <number>`"))
        for doc in ("implement/publish.md", "build-basic/publish.md", "build-base/publish.md"):
            text = " ".join((root / "assets" / "workflows" / doc).read_text(encoding="utf-8").split())
            with self.subTest(doc=doc):
                self.assertIn("gc-gef2p8", text)
                no_skip_tag, no_blind_retry = {
                    "implement/publish.md": ("WITHOUT the skip tag", "A red required check is reported, not retried"),
                    "build-basic/publish.md": ("WITHOUT the skip tag", "never retry CI blind"),
                    "build-base/publish.md": ("WITHOUT a skip-CI tag", "never retries CI blind"),
                }[doc]
                self.assertIn(no_skip_tag, text)
                self.assertIn("gc.build.publish_ci_failures", text)
                self.assertIn(no_blind_retry, text)
                if doc != "build-base/publish.md":
                    self.assertIn("`gh pr ready <number>`", text)
        # The publish helper formula carries the same contract.
        for doc, fragment in (
            ("publish/preflight.md", "it is the only place CI runs"),
            ("publish/push.md", "WITHOUT a `[skip ci]`"),
            ("publish/open-pr.md", "open the PR as a draft"),
        ):
            with self.subTest(doc=doc):
                text = " ".join((root / "assets" / "workflows" / doc).read_text(encoding="utf-8").split())
                self.assertIn("Reviewer-first (gc-gef2p8)", text)
                self.assertIn(fragment, text)
        helper = " ".join((root / "assets" / "workflows" / "publish" / "open-pr.md").read_text(encoding="utf-8").split())
        self.assertIn("`gc.build.publish_ci_failures`", helper)
        self.assertIn("reason `ci_red`", helper)
        # build-base declares the contract on the formula itself.
        build_base = (root / "formulas" / "build-base.formula.toml").read_text(encoding="utf-8")
        for fragment in (
            "Reviewer-first publishing (gc-gef2p8)",
            "`publish` runs only after `review`",
            "approved and `finalize` passed",
            "without `[skip ci]`",
            "`gc.build.publish_ci_failures`",
            "never retries CI blind",
        ):
            with self.subTest(build_base=fragment):
                self.assertIn(" ".join(fragment.split()), " ".join(build_base.split()))
        publish_step = {step["id"]: step for step in load_formula(root, "build-base")["steps"]}["publish"]
        self.assertEqual(publish_step["needs"], ["finalize"])

    def test_publish_no_push_branch_still_runs_ci_and_gates_ready_on_runs(self) -> None:
        # gc-zb2a13: fernanja/ascent_app#2786 was opened and marked ready at a
        # `[skip ci]` head the remote already held (fix loop approved with no new
        # commit). The no-push branch skipped the run-CI commit and the checks
        # wait, so the PR had zero check runs and stayed BLOCKED forever.
        root = pathlib.Path(__file__).resolve().parents[1]
        for formula_name in ("build-from-plan", "build-from-decompose", "build-from-review"):
            text = " ".join(rendered_step_text(root, formula_name, "publish").split())
            for fragment in (
                # No-change hand-off: matching remote is not enough on its own.
                "this is the no-change hand-off case",
                '"already equals review_subject_commit" alone is never enough',
                "`git log -1 --format=%B <sha>` (subject AND body)",
                "`gh run list --commit <sha> --json databaseId,event,status,conclusion --limit 10`",
                "When the tag is present or the head has zero runs, a push is still needed",
                # Zero-runs case: the untagged head the remote holds.
                "The same empty commit is the remedy when step 3 found zero workflow runs",
                "Put at most ONE such commit on the branch per publish",
                # Ready gate: PASS for the current head, never "no failures".
                "**Ready gate (gc-zb2a13).**",
                "`gh pr view <number> --json headRefOid`",
                "a pull request with zero check runs is never ready",
                "`gh pr ready <number> --undo`",
                # Hazard 1: the squash uses the PR title and body.
                "carry none of the skip tags",
                "chore: run CI (<source-bead-id>)",
            ):
                with self.subTest(formula=formula_name, fragment=fragment):
                    self.assertIn(fragment, text)
            self.assertLess(text.index("this is the no-change hand-off case"), text.index("4. Otherwise fast-forward push"))
            self.assertLess(text.index("**Ready gate (gc-zb2a13).**"), text.index("On a red required check, never retry CI blind"))
            # The run-list check (and the judge it feeds) comes before the ready gate.
            self.assertLess(text.index("`gh run list --commit"), text.index("**Ready gate (gc-zb2a13).**"))
        for doc, fragment in (
            ("build-base/publish.md", "No-change hand-off (gc-zb2a13)"),
            ("build-basic/publish.md", "no-change hand-off"),
            ("implement/publish.md", "has zero workflow runs"),
            ("publish/open-pr.md", "Ready gate (gc-zb2a13)"),
            ("publish/push.md", "zero workflow runs"),
        ):
            with self.subTest(doc=doc):
                text = " ".join((root / "assets" / "workflows" / doc).read_text(encoding="utf-8").split())
                self.assertIn("gc-zb2a13", text)
                self.assertIn(fragment, text)

    def test_publish_pushes_survive_session_restarts(self) -> None:
        # gc-20q5b1: gcas-3v4jtrk's publish lost five session-bound pushes to
        # publisher restarts mid pre-push hook while the approved head was
        # already remote and only the run-CI commit was missing.
        root = pathlib.Path(__file__).resolve().parents[1]
        for formula_name in ("build-from-plan", "build-from-decompose", "build-from-review"):
            text = " ".join(rendered_step_text(root, formula_name, "publish").split())
            for fragment in (
                "a detached `git push` otherwise (gc-20q5b1).**",
                'gh api repos/<owner>/<repo>/git/commits -f message="chore: run CI (<source-bead-id>)" -f tree="$TREE" -f "parents[]=$HEAD"',
                'gh api -X PATCH repos/<owner>/<repo>/git/refs/heads/<branch> -f sha="$NEW"',
                "never write a skip-CI tag anywhere in it",
                "Never add `force=true` to the PATCH",
                "nohup bash -c \'trap \"\" HUP; git push origin HEAD:refs/heads/<branch>",
                "& disown",
                'export LOG="$GC_CITY/.gc/worktrees/$GC_RIG-scratch/publish-<claimed-step-id>.log"',
                "After ANY session restart, never retry blind",
                # gc-vdv5xs: the push is a job where the rig has a job runner.
                'jobctl submit --kind push --branch <branch> --bead "<claimed-step-id>"',
                "Exit 75 from `jobctl` (the runner does not answer), or a rig with no job runner",
            ):
                with self.subTest(formula=formula_name, fragment=fragment):
                    self.assertIn(fragment, text)
            # Decide the push path before building the scratch worktree.
            self.assertLess(text.index("(gc-20q5b1).**"), text.index("Where to push from (gc-mpaqx)"))
        helper = " ".join((root / "assets" / "workflows" / "publish" / "push.md").read_text(encoding="utf-8").split())
        self.assertIn("gc-20q5b1", helper)
        self.assertIn("`nohup`", helper)

    def test_github_issue_fix_publish_pr_gates_ready_on_ci_runs(self) -> None:
        # gc-0b5dqe: same hazard as gc-zb2a13 / fernanja/ascent_app#2786. With
        # pr_mode=ready the publish-pr step must not open the PR ready on a
        # `[skip ci]` head: draft first, a run must exist, PASS before ready.
        root = pathlib.Path(__file__).resolve().parents[1]
        for formula_name in ("github-issue-fix-base", "github-issue-fix"):
            steps = {step["id"]: step for step in resolve_formula(root, formula_name)["steps"]}
            text = " ".join(node_description(root, steps["publish-pr"]).split())
            for fragment in (
                "**Ready gate (gc-0b5dqe, same hazard as gc-zb2a13).**",
                'never means "open the pull request ready"',
                "as a **draft** first",
                "`git log -1 --format=%B <sha>` (subject AND body)",
                "`gh run list --commit <sha> --json databaseId,event,status,conclusion --limit 10`",
                'git commit --allow-empty -m "chore: run CI (<workflow-root-id>)"',
                "Never more than one such commit per publish",
                "assets/scripts/checks/pr-ci-green.sh --repo <owner>/<repo> --pr <number> --commit <sha>",
                "Only when it printed `PASS` for the pull request's current head",
                "`gh pr ready <number> --undo`",
            ):
                with self.subTest(formula=formula_name, fragment=fragment):
                    self.assertIn(fragment, text)
            self.assertLess(text.index("as a **draft** first"), text.index("Only when it printed `PASS`"))
            self.assertLess(text.index("**Ready gate (gc-0b5dqe"), text.index("When `foreign_pr_exists` applies"))

    # gc-50j4j (R13 retro): build-from-plan and build-basic have no shared
    # plan/plan-review/decompose/repair file (each overrides its own), so the
    # same prose lives in each rendered copy; implementation prose is shared
    # through the do-work / do-work-item drain formulas.
    R13_BUILD_FORMULAS = ("build-from-plan", "build-basic", "build-from-decompose")

    def test_plan_traces_consumer_call_paths(self) -> None:
        # R13 Part 1 added FilterBar `wrap` and tested FilterBar alone; the
        # Reports page reached it through ListTemplate.Filters, which never
        # forwarded `wrap`. The plan must trace the consumer call path and
        # test at the consumer-facing layer.
        root = pathlib.Path(__file__).resolve().parents[1]
        for formula in ("build-from-plan", "build-basic", "build-from-requirements"):
            text = rendered_step_text(root, formula, "plan")
            for fragment in (
                "Trace consumer call paths",
                "reference -> page/consumer -> wrapper -> primitive",
                "at the consumer-facing layer, not only on the primitive",
                "list each dependency on an earlier part's\ndeliverable with its concrete call path",
            ):
                with self.subTest(formula=formula, fragment=fragment):
                    self.assertIn(fragment, text)

    def test_plan_review_blocks_scope_conflicts_and_carries_notes(self) -> None:
        # R13 Part 2 banned packages/ui edits, making an AC unreachable;
        # plan-review approved and review found it hours later. Accurate
        # plan-review notes were ignored because nothing carried them forward.
        root = pathlib.Path(__file__).resolve().parents[1]
        for formula in ("build-from-plan", "build-basic", "build-from-requirements"):
            text = rendered_step_text(root, formula, "plan-review")
            for fragment in (
                "Check scope reachability",
                "If a scope ban makes a criterion\nunreachable, record a blocking finding",
                "Never approve around the conflict.",
                "`advisory` or `must-address`",
                "`## Must-Address Notes`",
            ):
                with self.subTest(formula=formula, step="plan-review", fragment=fragment):
                    self.assertIn(fragment, text)
        for formula in self.R13_BUILD_FORMULAS:
            text = rendered_step_text(root, formula, "decompose")
            for fragment in (
                "Carry plan-review must-address notes forward",
                "`## Must-Address Notes`",
                "unchecked checklist",
            ):
                with self.subTest(formula=formula, step="decompose", fragment=fragment):
                    self.assertIn(fragment, text)
        mayor = (root / "skills" / "mayor" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("do not write a flat ban", mayor)
        self.assertIn("sanctioned exception", mayor)

    def test_plan_names_how_each_criterion_is_observed(self) -> None:
        # R13 Part 1 lost 2 review rounds: headless Chromium never draws
        # classic scrollbars, so a scrollbar-gutter AC could only be
        # modelled, and headed Vitest was broken. The plan must name an
        # observation method the environment can really use (or the real
        # alternative), and plan-review must block when it does not.
        root = pathlib.Path(__file__).resolve().parents[1]
        for formula in ("build-from-plan", "build-basic", "build-from-requirements"):
            plan = rendered_step_text(root, formula, "plan")
            for fragment in (
                "Name how each acceptance criterion is observed",
                "confirm the test environment can actually\nobserve it",
                "headless Chromium never draws classic scrollbars",
                "a documented manual check with evidence",
                "Never fall back silently to\nmodelling, and never skip verification.",
            ):
                with self.subTest(formula=formula, step="plan", fragment=fragment):
                    self.assertIn(fragment, plan)
            review = rendered_step_text(root, formula, "plan-review")
            for fragment in (
                "acceptance criterion with no observation method",
                "cannot observe with no stated alternative verification, as a\nblocking finding",
            ):
                with self.subTest(formula=formula, step="plan-review", fragment=fragment):
                    self.assertIn(fragment, review)

    def test_implementation_and_repair_run_self_check_before_review(self) -> None:
        # R13: 11 of 15 repair loops were implementation errors a self-check
        # catches (unreachable cited SHAs, metadata/text mismatches, skeleton
        # baselines, unrun gates). The check fails closed in the step itself.
        root = pathlib.Path(__file__).resolve().parents[1]
        for formula in self.R13_BUILD_FORMULAS:
            for step in ("implement", "implement-same-session"):
                text = drained_formula_text(root, formula, step)
                for fragment in (
                    "`### Self-Check`",
                    "It fails closed",
                    "It must never be left for review to find.",
                    "`git merge-base --is-ancestor <sha> HEAD`; re-cite after any rebase",
                    "Summary metadata (coverage numbers, file counts, verdicts) matches",
                    "Regenerated visual baselines/snapshots were opened and checked",
                    "Every required gate the plan names",
                    "must-address checklist item",
                ):
                    with self.subTest(formula=formula, step=step, fragment=fragment):
                        self.assertIn(fragment, text)
            text = repair_step_text(root, formula)
            for fragment in (
                "implementation self-check",
                "It fails closed",
                "`git merge-base --is-ancestor <sha> HEAD`",
                "regenerated baselines/snapshots were opened and show the intended",
                "required gates (e.g. preflight) were run with exit codes recorded",
            ):
                with self.subTest(formula=formula, step="repair", fragment=fragment):
                    self.assertIn(fragment, text)

    def test_wording_only_findings_fixed_inside_current_loop(self) -> None:
        # reports-test-hardening: 3 of 6 fix loops only reworded a doc; R13
        # Part 2 stale reply drafts took extra rounds. Prose-only findings are
        # fixed and self-validated in the repair pass, never at the cost of
        # skipping a real re-review for code/test changes.
        root = pathlib.Path(__file__).resolve().parents[1]
        for formula in self.R13_BUILD_FORMULAS:
            text = repair_step_text(root, formula)
            for fragment in (
                "Wording-only findings touch only prose",
                "change no code or test behaviour",
                "Fix them in the same",
                "instead of starting another",
                "re-read each result against its finding",
                "this rule never skips",
            ):
                with self.subTest(formula=formula, fragment=fragment):
                    self.assertIn(fragment, text)
        # build-from-review-base: the in-loop wording commit must still end
        # up as the approved, pushed commit (gc-ajt3i) and be read as the
        # latest review verdict (gc-jxl5x).
        for formula in ("build-from-plan", "build-from-decompose"):
            text = repair_step_text(root, formula)
            for fragment in (
                "wording-fix validation artifact\nwith `status: approved`",
                "is wording-only. It counts as the most recent\nre-review artifact",
                "`gc.build.review_subject_commit`, so publish\npushes the final HEAD",
                "A diff that changes code or test behaviour always gets\na real re-review",
            ):
                with self.subTest(formula=formula, fragment=fragment):
                    self.assertIn(fragment, text)
        basic = repair_step_text(root, "build-basic")
        self.assertIn("or under the\nwording-only rule above", basic)
        self.assertIn("always sets `iterate`", basic)

    # gc-o2ocz (flake retro, gcas-9bowgu): a follow-up bundled a bead fixed
    # 5h earlier; the decomposer noted it as a non-blocking ambiguity and six
    # fix loops chased a flake nobody could reproduce. Fragments are matched
    # on whitespace-flattened prose so re-wrapping a line does not fail them.
    @staticmethod
    def _flat(text: str) -> str:
        return " ".join(text.split())

    def test_requirements_recheck_bundled_sources(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        for formula in ("build-basic", "build-from-requirements"):
            text = self._flat(rendered_step_text(root, formula, "requirements"))
            for fragment in (
                "Re-check bundled sources first.",
                "run `gc bd show <id>` (status, close reason)",
                "read the cited lines on the current base branch",
                "is not a live requirement: drop it citing that evidence",
            ):
                with self.subTest(formula=formula, fragment=fragment):
                    self.assertIn(fragment, text)

    def test_stale_bundled_items_block_plan_and_decompose(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        fragments = (
            "Stale bundled items are blocking.",
            "`gc bd show <id>`, and the cited lines on the current base branch",
            "is a blocking finding, never a non-blocking note",
            "drop it citing that evidence, or set `status: blocked` and stop for a decision",
            'Never relabel an earlier fix "partial" without evidence that it failed.',
        )
        cases = [(f, "plan") for f in ("build-from-plan", "build-basic", "build-from-requirements")]
        cases += [(f, "decompose") for f in (*self.R13_BUILD_FORMULAS, "build-from-requirements")]
        for formula, step in cases:
            text = self._flat(rendered_step_text(root, formula, step))
            for fragment in fragments:
                with self.subTest(formula=formula, step=step, fragment=fragment):
                    self.assertIn(fragment, text)

    def test_timing_fixes_need_reproduction_evidence(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        rule = "the pre-fix code fails and the post-fix code passes under the same reproduction method"
        reviews = {
            "build-from-plan": rendered_step_text(root, "build-from-plan", "review"),
            "build-from-decompose": rendered_step_text(root, "build-from-decompose", "review"),
            "build-basic": expansion_node_text(root, "build-basic", "review", ".test-evidence-review"),
        }
        for formula, raw in reviews.items():
            text = self._flat(raw)
            for fragment in (rule, "the repo's AGENTS.md names it", "`cannot_reproduce`",
                             "Never demand evidence the repo cannot produce."):
                with self.subTest(formula=formula, step="review", fragment=fragment):
                    self.assertIn(fragment, text)
        facts = "Verify load-bearing facts before any wording concern: the SHAs, what actually failed, and the failing code's content at the failure SHA"
        for formula, raw in (
            ("build-from-plan", reviews["build-from-plan"]),
            ("build-from-decompose", reviews["build-from-decompose"]),
            ("build-basic", expansion_node_text(root, "build-basic", "review", ".synthesize-review")),
        ):
            with self.subTest(formula=formula, fragment="load-bearing facts"):
                self.assertIn(facts, self._flat(raw))
        for formula in ("build-from-plan", "build-from-decompose"):
            text = self._flat(reviews[formula])
            self.assertIn("the verdict is `blocked` with reason `cannot_reproduce`", text)
            self.assertIn("never `approved`, never a skip", text)
        for formula in self.R13_BUILD_FORMULAS:
            text = self._flat(repair_step_text(root, formula))
            for fragment in ("under the same reproduction method", "do not guess-fix", "`cannot_reproduce`"):
                with self.subTest(formula=formula, step="repair", fragment=fragment):
                    self.assertIn(fragment, text)
            # cannot_reproduce is a reason, never a new failure_class.
            self.assertNotIn("gc.failure_class=cannot_reproduce", text)
        for formula in ("build-from-plan", "build-from-decompose"):
            text = self._flat(repair_step_text(root, formula))
            for fragment in (
                "`gc.build.repair_status=blocked`",
                "`gc.failure_class=review_repair_blocked`",
                "`gc.restart.reason=cannot_reproduce`",
            ):
                with self.subTest(formula=formula, step="repair", fragment=fragment):
                    self.assertIn(fragment, text)
        basic = self._flat(repair_step_text(root, "build-basic"))
        for fragment in (
            "`gc.failure_class=hard`",
            "`gc.failure_reason=cannot_reproduce`",
            "Except for the `cannot_reproduce` stop above, always close with `gc.outcome=pass`",
        ):
            with self.subTest(formula="build-basic", step="repair", fragment=fragment):
                self.assertIn(fragment, basic)

    def test_preflight_review_instruction_stays_synchronized(self) -> None:
        # build-base and build-from-review-base are separate root formulas
        # (see GC-METH-016 / GC-METH-001) that each carry their own copy of
        # this instruction in their own review.md, because formula step
        # description_file content only supports flat {varname} substitution
        # (internal/formula: substituteVars/substituteExpandedDescription) --
        # there is no {{define}}/{{template}} include mechanism for step
        # markdown the way gc-role-worker.template.md has for role prompts.
        # Real DRY (one file, included twice) isn't available without a
        # framework change; this test is the enforced substitute -- it fails
        # loudly the moment one copy is edited without the other, instead of
        # silently drifting the way it did before 2026-08-23.
        root = pathlib.Path(__file__).resolve().parents[1]
        preflight_instruction_core = (
            "As part of this review, actually run the rig's full local-CI-equivalent gate\n"
            "yourself in your own review worktree (not the launcher checkout) — `make\n"
            "preflight-fast` if the worktree's Makefile defines that target, otherwise\n"
            "`make preflight` — and record the exact command and its outcome. Do not\n"
            "accept or forward a prose claim about preflight from the implementation stage\n"
            "as a substitute for running it here: that was tried and verified live to be\n"
            "attention-dependent, not guaranteed (one re-review caught a missing run, an\n"
            "identical re-review of a different item did not)."
        )
        for formula in ("build-base", "build-from-review-base"):
            with self.subTest(formula=formula):
                text = effective_formula_text(root, formula)
                self.assertIn(preflight_instruction_core, text)

    def test_fast_review_and_fix_rule_is_in_every_review_and_fix_prompt(self) -> None:
        # gc-7rxern (owner, 2026-12-29): a recorded pass is the run, a finding
        # is fixed with its own test, the re-review reads the delta, and the
        # pull request opens ready where a draft is tested less. Until this
        # change the rule lived in a per-build ruling file that overrode these
        # prompts. Step markdown has no include mechanism (see the preflight
        # test above), so each copy is pinned: one prompt drifting back to
        # "run every gate again" costs a fix round of hours, not minutes.
        workflows = pathlib.Path(__file__).resolve().parents[1] / "assets" / "workflows"
        recorded = "A recorded pass is the run"
        own_test = "fails without the fix and passes with it"
        no_gate = "no fast gate and no browser gate"
        draft_less = "A rig whose CI tests a draft less"
        pins = {
            "build-from-review-base/review.md": (recorded, "Required findings are defects of this change"),
            "build-base/review.md": (recorded,),
            "review/write-report.md": (recorded,),
            "build-basic-review/{target}.preflight-review.md": (recorded, "run no gate for it either"),
            "build-basic-review/{target}.synthesize-review.md": ("A required fix is a defect of this change",),
            "build-basic-review/{target}.apply-review-findings.md": (
                own_test,
                "Do not run the whole suite, the fast gate or a browser gate again for a fix commit",
                "git push --no-verify origin <branch>",
            ),
            "fix-loop-base/plan-fixes.md": (own_test, no_gate),
            "fix-loop-base/apply-fixes.md": (
                own_test,
                "Do not run the whole suite, the fast gate or a browser gate again for a fix commit",
                "git push --no-verify origin <branch>",
                "At `full`, let the repo's pre-push hooks run; never bypass them.",
            ),
            "fix-loop-base/re-review.md": (recorded, "re-review the delta only", no_gate),
            "build-from-review-base/publish.md": (
                draft_less,
                "open it with the same command without `--draft`",
                "When either condition fails, the draft rules above apply unchanged.",
            ),
            "build-basic/publish.md": (draft_less,),
            "build-base/publish.md": (draft_less,),
            "implement/publish.md": (draft_less,),
        }
        for rel, fragments in pins.items():
            text = " ".join((workflows / rel).read_text().split())
            for fragment in fragments:
                with self.subTest(file=rel, fragment=fragment):
                    self.assertIn(fragment, text)

    # gc-aecuvz: five fix loops on one build were triggered by the required
    # live suite surfacing failures in modules the branch never touched (a
    # pre-existing 500, a pre-existing locator defect, a host network loss).
    # The classification block lives in each review prose file (step markdown
    # has no include mechanism, see the preflight test above); this keeps the
    # copies identical and checks the rules that matter.
    LIVE_SUITE_START = "**Live-suite failures that are not findings (gc-aecuvz).**"
    LIVE_SUITE_END = "for a timeout or connection error against the rig's own server."

    def test_live_suite_failure_classification_stays_synchronized(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        canonical = (root / "assets/workflows/build-from-review-base/review.md").read_text(encoding="utf-8")
        start = canonical.index(self.LIVE_SUITE_START)
        end = canonical.index(self.LIVE_SUITE_END, start) + len(self.LIVE_SUITE_END)
        block = self._flat(canonical[start:end])
        for fragment in (
            "git diff --name-only $(git merge-base origin/<base-branch> HEAD) HEAD",
            "A changed spec blocks, as before: a required finding.",
            "`<base-branch>` is the PR's `baseRefName` when a PR exists",
            "`git symbolic-ref --short refs/remotes/origin/HEAD`",
            "merge-base against that base branch, not against the parent branch",
            "the failing test's own spec file is in",
            "or the build added it",
            "the failing test's spec file is NOT in that diff and the build did not add it",
            "even when a fixture, helper, page object, config file, generated client or imported module the spec uses is",
            "is a THIRD-PARTY origin: not `localhost`",
            "When no URL or origin was recorded, the failure is NOT class 2",
            "`make review-worktree SHA=<base sha> DIR=<path>`",
            "built and served FROM that base worktree",
            "never the branch's dev server",
            "Run the identical command 2 times on the head under review and 2 times on a detached worktree",
            "Branch-caused means it fails 2/2 on the branch AND passes 2/2 on the base: a required finding.",
            "Any other outcome (it fails on the base too, passes on the branch, or the runs disagree) is not a finding against this branch.",
            "One passing base run does not prove the branch is at fault.",
            "or add the runs to the bead that already tracks that test",
            "the error text of each failing run",
            "Run each selected suite to completion in one pass, so that every failure surfaces in one round",
            "never pass `--max-failures`, `-x`, `--bail` or any equivalent stop-at-first-failure flag in a review run",
            "net::ERR_INTERNET_DISCONNECTED",
            "`ERR_NAME_NOT_RESOLVED`",
            "`ERR_CONNECTION_*`",
            "`ERR_NETWORK_CHANGED`",
            "a timeout fetching that third-party origin",
            "cdnjs.cloudflare.com",
            "one immediate retry of that test passes",
            "`Permitted/environment` heading",
            "It is not a finding and does not change the verdict.",
            "detached worktree of `origin/<base-branch>`",
            "File one bead for it, or add the runs",
            "`Pre-existing or flaky` heading",
            "The flake-log rule for a changed spec is unchanged",
            "Never use class 2 or class 3 for a changed spec, for a first failure you did not retry",
            "for a timeout or connection error against the rig's own server",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, block)
        first_sentence = self._flat(self.LIVE_SUITE_START)
        last_sentence = self._flat(self.LIVE_SUITE_END)
        for formula in ("build-base", "build-from-review-base", "fix-loop-base", "review"):
            with self.subTest(formula=formula):
                text = self._flat(effective_formula_text(root, formula))
                self.assertIn(block, text)
                self.assertIn(first_sentence, text)
                self.assertIn(last_sentence, text)
        # A reflow inside one copy must be caught on the raw file text too:
        # compare each step file's block verbatim, not whitespace-normalized.
        raw = canonical[start:end]
        for rel in (
            "assets/workflows/build-base/review.md",
            "assets/workflows/fix-loop-base/re-review.md",
            "assets/workflows/review/write-report.md",
        ):
            with self.subTest(file=rel):
                self.assertIn(raw, (root / rel).read_text(encoding="utf-8"))
        # The old rules are gone from every copy: a transitive-import touch no
        # longer blocks by itself, and one passing base run no longer proves
        # the branch is at fault.
        for rel in (
            "assets/workflows/build-base/review.md",
            "assets/workflows/build-from-review-base/review.md",
            "assets/workflows/fix-loop-base/re-review.md",
            "assets/workflows/review/write-report.md",
        ):
            flat = self._flat((root / rel).read_text(encoding="utf-8"))
            for stale in (
                "directly or transitively",
                "the module is TOUCHED",
                "A touched module blocks",
                "the SAME test fails on the base with the SAME assertion",
                "When it passes on the base branch, or fails there differently, the branch causes it",
                "`Pre-existing` heading",
            ):
                with self.subTest(file=rel, stale=stale):
                    self.assertNotIn(stale, flat)

    # gc-65qlw7 (recurred 2026-12-06, gc-w9uum9): the starter review lanes had no
    # breadth rule, and an acceptance reviewer ran the whole component browser
    # matrix (362 files on 4 devices, 143 min). Every review prompt that tells a
    # reviewer to run tests carries the `review_verification_scope` rule; the
    # three starter lanes carry one identical block.
    BREADTH_START = "**Verification breadth (gc-65qlw7).**"
    BREADTH_END = "finding and close."
    BREADTH_COPIES = (
        "assets/workflows/build-base/review.md",
        "assets/workflows/build-from-review-base/review.md",
        "assets/workflows/fix-loop-base/re-review.md",
        "assets/workflows/review/write-report.md",
    )
    STARTER_LANES = tuple(
        f"assets/workflows/build-basic-review/{{target}}.{name}.md"
        for name in ("acceptance-review", "test-evidence-review", "preflight-review")
    )

    def test_review_breadth_rule_reaches_every_review_lane(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        canonical = (root / self.STARTER_LANES[0]).read_text(encoding="utf-8")
        start = canonical.index(self.BREADTH_START)
        end = canonical.index(self.BREADTH_END, start) + len(self.BREADTH_END)
        raw = canonical[start:end]
        block = self._flat(raw)
        for fragment in (
            "`review_verification_scope` = `{{review_verification_scope}}`",
            "`scoped` (the default)",
            "the browser specs only for the files the branch changed",
            "Never run the whole browser suite or the whole device matrix locally",
            "never the whole real-server collection",
            "the pull request's CI and the rig's weekly full-matrix run are the backstop",
            "`full` is set by the owner for a release",
            "A lane whose verdict is already `iterate` runs no further suite",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, block)
        # The three starter lanes carry the block byte for byte.
        for rel in self.STARTER_LANES:
            with self.subTest(lane=rel):
                self.assertIn(raw, (root / rel).read_text(encoding="utf-8"))
        # Every review prompt, starter or not, keys its breadth on the variable.
        for rel in (*self.BREADTH_COPIES, *self.STARTER_LANES):
            flat = self._flat((root / rel).read_text(encoding="utf-8"))
            with self.subTest(file=rel):
                self.assertIn("{{review_verification_scope}}", flat)
                self.assertIn("`scoped`", flat)
                self.assertIn("`full`", flat)
                self.assertRegex(flat, r"(?i)(never|not) (run )?(the )?(whole|full) browser suite")
        # The variable reaches the lanes: declared on the expansion with the
        # same default, and passed by build-basic from its own (build-base) value.
        review = load_formula(root, "build-basic-review")
        self.assertEqual(review["vars"]["review_verification_scope"]["default"], "scoped")
        build_basic = load_formula(root, "build-basic")
        review_step = next(step for step in build_basic["steps"] if step["id"] == "review")
        self.assertEqual(
            review_step["expand_vars"]["review_verification_scope"],
            "{{review_verification_scope}}",
        )
        self.assertEqual(load_formula(root, "build-base")["vars"]["review_verification_scope"]["default"], "scoped")

    # gc-5vf5vp (2026-12-06): a publisher ended its turn after starting a CI wait
    # as a detached shell loop and sat 35 minutes on a green pull request; an
    # implementation worker lost a test run the same way. Nothing re-invokes a
    # Claude session when a process it left behind ends, only a harness-tracked
    # background task does.
    def test_workers_wait_with_tracked_tasks_and_never_a_detached_loop(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        fragment = self._flat(
            (root / "fragments/template-fragments/gc-role-worker.template.md").read_text(encoding="utf-8")
        )
        shell = fragment[fragment.index("## Shell commands"):fragment.index("## Where the rig is")]
        for text in (
            "To wait for CI or for any long command, make the wait itself a harness-tracked background task",
            "(the command as it is, no `&` after it)",
            "or poll in foreground calls of under 60 seconds each",
            "Never start a loop or a test run with `&`, or as a nested `( ... ) &`, inside one shell call and then end your turn",
            "nothing wakes the session when that process ends",
            "When your role's prompt names a job runner or a bounded wait command, use that.",
        ):
            with self.subTest(fragment=text):
                self.assertIn(text, shell)
        # The direct-implement publish step names the same bounded wait command as
        # build-base/publish.md (gc-v6a1t4), and says how to run it.
        for doc in ("implement/publish.md", "build-base/publish.md"):
            flat = self._flat((root / "assets" / "workflows" / doc).read_text(encoding="utf-8"))
            with self.subTest(doc=doc):
                self.assertIn(BOUNDED_CI_WAIT_COMMAND, flat)
        publish = self._flat((root / "assets/workflows/implement/publish.md").read_text(encoding="utf-8"))
        self.assertIn("Run that command itself as a harness-tracked background task", publish)
        self.assertIn("never start it with `&` or inside a nested `( ... ) &` and then end the turn", publish)
        self.assertLess(publish.index(BOUNDED_CI_WAIT_COMMAND), publish.index("pr-ci-green.sh --repo"))
        self.assertLess(publish.index("pr-ci-green.sh --repo"), publish.index("`gh pr ready <number>`"))

    def test_repair_decision_and_fix_plan_skip_unblocking_live_suite_items(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        decide = self._flat(
            (root / "assets/workflows/build-from-review-base/decide-repair.md").read_text(encoding="utf-8")
        )
        for fragment in (
            "Environment, pre-existing and flaky items are not findings (gc-aecuvz).",
            "`Permitted/environment` or `Pre-existing or flaky` headings",
            "they do not make it `changes_required` and do not earn another loop",
            "the identical command run 2 times on the head under review and 2 times on the base",
            "served from a base worktree, not the branch's dev server",
            "or that failed 2/2 on the branch and passed 2/2 on the base, is an unresolved finding: treat the verdict as `changes_required`.",
            "A failure in a spec the branch changed or added is never reclassified here.",
        ):
            with self.subTest(step="decide-repair", fragment=fragment):
                self.assertIn(fragment, decide)
        plan = self._flat((root / "assets/workflows/fix-loop-base/plan-fixes.md").read_text(encoding="utf-8"))
        self.assertIn("Do not plan a fix for an item the review lists under `Permitted/environment` or `Pre-existing or flaky`", plan)

    # Fix-loop rules (gc-v38udp, fix-loop deep dive 2026-10-22, Jon options
    # 1-3): the reviewer's own passing run supersedes a stale worker record, a
    # fix plan never bounds a gate below the gate's own timeout, plan review
    # rejects happy-path-only checks, plans list consumers with the search that
    # found them, and an implementation does not start against requirements
    # amended after the plan.
    def _prose(self, rel: str) -> str:
        root = pathlib.Path(__file__).resolve().parents[1]
        return self._flat((root / "assets" / "workflows" / rel).read_text(encoding="utf-8"))

    def test_review_evidence_supersedes_stale_worker_record(self) -> None:
        review = self._prose("build-from-review-base/review.md")
        for fragment in (
            "A requirement the implementation summary marks deferred, not run, skipped",
            "Your own evidence supersedes a stale worker record.",
            "on the exact head under review and recorded a passing exit code in Verification, the requirement is satisfied",
            "is a note, not a finding, and it earns no fix loop",
            "name the Verification line that supersedes it",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, review)

    def test_fix_plan_bounds_and_instance_lists(self) -> None:
        plan = self._prose("fix-loop-base/plan-fixes.md")
        for fragment in (
            "must be at least that gate's own configured timeout",
            "the plan cites where that timeout is defined",
            "A bound shorter than the gate fails a correct run and earns another loop",
            "gcas-h90y68w, gcas-qe32i81 and gcas-3msxtwu",
            "lists every other instance of that class with the search that found them (the command and its hit count)",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, plan)

    def test_build_basic_review_hands_the_approved_subject_to_publish(self) -> None:
        # gc-185gyl: a starter-review fix advanced the branch while the root kept the pre-fix commit.
        review = "build-basic-review/{target}"
        expected = {
            f"{review}.apply-review-findings.md": (
                "gc.build.handoff_commit=$(git rev-parse HEAD)",
                "gc.build.handoff_branch",
                "`[skip ci]`",
                "make exactly one checkpoint push",
                "A no-op pass records nothing here.",
            ),
            f"{review}.md": (
                "gc.build.review_subject_commit=<sha>",
                "gc.build.review_subject_branch=<branch>",
                "git -C <worktree> rev-parse HEAD",
                "never copied from the setup step's value",
                "equals the sha on the synthesis's `Subject:` line",
                "subject_commit: <sha>",
            ),
            f"{review}.synthesize-review.md": ("`Subject: <sha> on <branch>`",),
            "build-from-review-base/publish.md": (
                "`subject_commit` key in its front matter",
                "fail closed and never pick one",
                "review subject mismatch: root review_subject_commit <sha> vs report subject_commit <sha>",
                "naming both shas",
            ),
            "build-basic/publish.md": (
                "compare its front matter `subject_commit` with the root's",
                "fail closed",
                "a reason naming both shas; never pick one",
            ),
        }
        for rel, fragments in expected.items():
            text = self._prose(rel)
            for fragment in fragments:
                with self.subTest(file=rel, fragment=fragment):
                    self.assertIn(fragment, text)

    WORK_DIR_FALLBACK = (
        "When the root carries no `gc.work_dir`, the launcher rig root is the rig named by "
        "`gc.var.rig_name` on the root (`gc rig list --json` path), which is your session's "
        "`git rev-parse --show-toplevel`; use that and do not derive it from `--git-common-dir`."
    )

    def test_every_reader_of_the_root_work_dir_has_the_same_fallback(self) -> None:
        # gc-lyafss: the root carries no gc.work_dir, and an agent derived the rig root from --git-common-dir.
        readers = (
            "artifact-validation.md",
            "build-base/finalize.md",
            "build-base/summarize-implementation.md",
            "implement/summarize.md",
            "build-basic/finalize.md",
            "build-from-review-base/finalize.md",
            "build-from-review-base/decide-repair.md",
            "build-from-review-base/repair-review.md",
            "fix-loop-base/apply-fixes.md",
            "do-work/implement.md",
            "do-work-item/implement-item.md",
            "implementation-base/implement.md",
            "implementation-item-base/implement-item.md",
            "do-work/close-source-anchor.md",
            *(f"build-basic-review/{{target}}.{name}.md" for name in (
                "acceptance-review",
                "simplicity-review",
                "test-evidence-review",
                "preflight-review",
                "apply-review-findings",
                "synthesize-review",
                "setup-build-basic-review",
            )),
        )
        for rel in readers:
            with self.subTest(file=rel):
                self.assertIn(self.WORK_DIR_FALLBACK, self._prose(rel))
        for rel in readers[14:-1]:
            with self.subTest(contract=rel):
                self.assertIn("Contract: `gc.work_dir` is the launcher rig root, not the implementation worktree.", self._prose(rel))

    def test_live_browser_proofs_on_one_stack_run_as_one_invocation(self) -> None:
        # gcas-nebyde6: three specs run one at a time took 75 minutes in one pass.
        plan = self._prose("fix-loop-base/plan-fixes.md")
        for fragment in (
            "prescribe ONE invocation naming all the specs",
            "never N serial invocations",
            "Results are recorded per spec from the single report",
            "host-wide test slot (gcas-9bh5wjk)",
        ):
            with self.subTest(file="plan-fixes.md", fragment=fragment):
                self.assertIn(fragment, plan)
        apply_fixes = self._prose("fix-loop-base/apply-fixes.md")
        for fragment in ("as the plan batched them", "merge them into one invocation and say so in the repair summary"):
            with self.subTest(file="apply-fixes.md", fragment=fragment):
                self.assertIn(fragment, apply_fixes)

    def test_plan_review_rejects_happy_path_only_checks(self) -> None:
        for rel in ("build-from-plan-base/plan-review.md", "build-basic/plan-review.md"):
            review = self._prose(rel)
            for fragment in (
                "A check, test or probe in the plan that cannot fail when the mechanism it verifies is wrong is `must-address`, never `advisory`.",
                "It cannot fail when it exercises only the path the mechanism itself implements",
                "Name the counter-case to add in the note",
                "Re-run the plan's consumer searches.",
                "Re-run at least one of those searches yourself",
                "is a `must-address` note that names the search and both counts",
            ):
                with self.subTest(file=rel, fragment=fragment):
                    self.assertIn(fragment, review)

    def test_plan_reviews_check_the_rig_product_invariants(self) -> None:
        # gc-4asa1t: R19 shipped a hierarchy violation that a design prompt
        # stated and no plan review checked against the rig's invariants.
        for rel in (
            "build-from-plan-base/plan-review.md",
            "build-basic/plan-review.md",
            "build-base/plan-review.md",
            "planning-base/plan-review.md",
        ):
            flat = " ".join(self._prose(rel).split())
            for fragment in (
                'read the section titled "Product Invariants" in the rig root `CLAUDE.md`',
                "When the file or the section is absent, say so in the review.",
                "A requirement or plan step that contradicts an invariant is a `must-address` note naming the invariant and the conflicting text",
                "the invariant wins over requirements text, design prompts and boards",
                "the verdict is `changes_required` and you mail the mayor at once with both texts",
            ):
                with self.subTest(file=rel, fragment=fragment):
                    self.assertIn(fragment, flat)

    def test_plans_read_the_rig_product_invariants_and_record_conflicts(self) -> None:
        for rel in ("build-from-plan-base/plan.md", "build-basic/plan.md"):
            flat = " ".join(self._prose(rel).split())
            for fragment in (
                'Read the section titled "Product Invariants" in the rig root `CLAUDE.md`',
                "plan to the invariant and record the conflict under a `## Invariant conflicts` heading in the plan",
            ):
                with self.subTest(file=rel, fragment=fragment):
                    self.assertIn(fragment, flat)

    def test_publish_scratch_worktree_installs_dependencies_before_any_push(self) -> None:
        # gc-ogmkzd: three pushes died with `eslint: command not found` in a
        # fresh scratch worktree and each cost a ~10-minute pre-push gate run.
        for rel in ("build-from-review-base/publish.md", "github-issue-fix-base/publish-pr.md"):
            flat = " ".join(self._prose(rel).split())
            for fragment in (
                "gc-ogmkzd",
                "`make worktree-deps`",
                "one retry after 30 seconds",
                "`gc.failure_class=hard`",
                "`eslint: command not found`",
            ):
                with self.subTest(file=rel, fragment=fragment):
                    self.assertIn(fragment, flat)
        flat = " ".join(self._prose("build-from-review-base/publish.md").split())
        self.assertIn("make review-worktree SHA=<sha> DIR=<path>", flat)
        self.assertIn("Before any push, provision the publish worktree", flat)

    def test_plans_list_consumers_with_the_search_that_found_them(self) -> None:
        for rel in ("build-from-plan-base/plan.md", "build-basic/plan.md"):
            plan = self._prose(rel)
            for fragment in (
                "List the consumers of every change.",
                "For every changed interface, test id, selector, helper, CLI flag, file path or config key",
                "states the exact search command that found them and its hit count",
                "Plan review re-runs at least one of these searches, and a mismatch is a `must-address` note.",
            ):
                with self.subTest(file=rel, fragment=fragment):
                    self.assertIn(fragment, plan)

    def test_implementation_stops_when_requirements_changed_after_plan(self) -> None:
        for rel in (
            "do-work/implement.md",
            "do-work-item/implement-item.md",
            "implementation-base/implement.md",
            "implementation-item-base/implement-item.md",
            "fix-loop-base/apply-fixes.md",
        ):
            prose = self._prose(rel)
            for fragment in (
                "Requirements amended after planning (requirements_changed_after_plan).",
                "(`shasum -a 256 <requirements path>` against a `sha256:<digest>` entry)",
                "compare the file's `updated_at` with the one the plan recorded",
                "do not implement against the stale plan",
                "Mail the mayor with both values",
                "`gc.failure_class=requirements_changed_after_plan`",
                "close this step as blocked and not retryable",
                "only a recorded mismatch stops the step",
            ):
                with self.subTest(file=rel, fragment=fragment):
                    self.assertIn(fragment, prose)

    # gc-mpaqx: review runs after the work-item bead has closed, and the
    # engine's reapClosedBeadWorktrees removes a closed bead's worktree under
    # .gc/worktrees/<rig>/ once it is clean and no process holds it -- the
    # state between two reviewer commands. Two reviews lost their checkout
    # mid-run (gcas-ircgke). The reaper only considers paths under
    # .gc/worktrees/<rig>/, so a reviewer's own worktree under
    # .gc/worktrees/<rig>-scratch/ is out of its reach.
    REVIEW_WORKTREE_CANONICAL_DOC = "build-from-review-base/review.md"
    REVIEW_WORKTREE_POINTER_DOCS = {
        "build-base/review.md": "review-<claimed-step-id>",
        "fix-loop-base/re-review.md": "re-review-<claimed-step-id>",
    }

    def test_reviews_run_in_the_reviewers_own_worktree(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        workflows = root / "assets" / "workflows"
        docs = {self.REVIEW_WORKTREE_CANONICAL_DOC: "review-<claimed-step-id>", **self.REVIEW_WORKTREE_POINTER_DOCS}
        for doc, name in docs.items():
            text = (workflows / doc).read_text(encoding="utf-8")
            flat = " ".join(text.split())
            with self.subTest(doc=doc):
                # No instruction to run anything in the implementation worktree.
                self.assertNotIn("yourself in the implementation worktree", flat)
                self.assertIn("yourself in your own review worktree", flat)
                # The own-worktree rule, and where that worktree lives.
                self.assertIn("Where to work (gc-mpaqx)", flat)
                self.assertIn("never in the implementation worktree", flat)
                self.assertIn("ever depend on it existing", flat)
                self.assertIn(f"$GC_CITY/.gc/worktrees/$GC_RIG-scratch/{name}", flat)
                # Every mention of the implementation worktree is the warning.
                self.assertEqual(
                    flat.count("implementation worktree"),
                    flat.count("never in the implementation worktree")
                    + flat.count("The implementation worktree belongs to"),
                )
        # The reviewer actually sees it: the rendered review steps carry it.
        for formula in ("build-from-plan", "build-from-decompose", "build-from-convoy", "build-from-review"):
            with self.subTest(formula=formula):
                rendered = " ".join(rendered_step_text(root, formula, "review").split())
                self.assertIn("never in the implementation worktree", rendered)
        re_review = {step["id"]: step for step in load_formula(root, "fix-loop-base")["steps"]}["re-review"]
        self.assertIn("never in the implementation worktree", " ".join(node_description(root, re_review).split()))
        # The rules each review already had are still there.
        for doc in (self.REVIEW_WORKTREE_CANONICAL_DOC, "fix-loop-base/re-review.md"):
            flat = " ".join((workflows / doc).read_text(encoding="utf-8").split())
            with self.subTest(doc=doc, kept="existing rules"):
                self.assertIn("Review the local hand-off commit (reviewer-first, gc-gef2p8).", flat)
                self.assertIn("record the exact command, the tally and the exit code in the report", flat)
                self.assertIn("After a merge of the default branch into the work branch, run them again", flat)

    def test_review_worktree_commands_live_in_one_place(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        workflows = root / "assets" / "workflows"
        canonical = (workflows / self.REVIEW_WORKTREE_CANONICAL_DOC).read_text(encoding="utf-8")
        for fragment in (
            # Why: what the engine does to a closed bead's worktree.
            "the engine removes a closed bead's worktree under\n`$GC_CITY/.gc/worktrees/$GC_RIG/`",
            # The commands.
            # The hand-off commit is in the shared repository: no fetch.
            'WT="$GC_CITY/.gc/worktrees/$GC_RIG-scratch/review-<claimed-step-id>"\n'
            'git worktree add --detach "$WT" <handoff-commit>\n'
            'git -C "$WT" rev-parse HEAD\n',
            "The last command must print the hand-off commit.",
            "which every worktree shares, so no fetch is needed",
            # Re-resolving the head there when the subject moves.
            '`git -C "$WT" checkout --detach\n<new-handoff-commit>`) and resolve the head there again',
            # A fresh worktree without dependencies is not a finding; the rig's
            # worktree-deps target provisions them first (gc-dcnjjm).
            "if the rig defines a `worktree-deps` target\n(`make -n worktree-deps` succeeds in `$WT`), run `make worktree-deps` in `$WT`",
            "install it the way the repo documents (its own install target",
            "A tool missing from a fresh worktree is\nnot a defect in the change and is not a finding.",
            # Removed when the step closes; nothing else cleans the directory.
            'with `git worktree remove --force "$WT"`; nothing\nelse cleans that directory',
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, canonical)
        self.assertEqual(canonical.count("git worktree add"), 1)
        self.assertNotIn("git fetch origin", canonical)
        for doc in (*self.REVIEW_WORKTREE_POINTER_DOCS, "build-from-review-base/publish.md"):
            text = (workflows / doc).read_text(encoding="utf-8")
            flat = " ".join(text.split())
            with self.subTest(doc=doc):
                # Pointers name the one place and do not repeat its commands.
                self.assertIn('"Where to work" in', flat)
                self.assertIn("review.md", flat)
                self.assertNotIn("git worktree add", text)
                self.assertIn("remove it before closing this step", flat)
        for doc in self.REVIEW_WORKTREE_POINTER_DOCS:
            flat = " ".join((workflows / doc).read_text(encoding="utf-8").split())
            with self.subTest(doc=doc, pointer="canonical path"):
                self.assertIn(f"`assets/workflows/{self.REVIEW_WORKTREE_CANONICAL_DOC}`", flat)
                self.assertIn("re-resolve the head there", flat)

    def test_fix_loop_scope_stops_the_loop_when_a_step_fails(self) -> None:
        # gc-80xjc5: engine readiness is status-only, so a formula `needs` is
        # satisfied when apply-fixes CLOSES, whatever its gc.outcome. Loop
        # gcas-w491q5w ran and passed its re-review after apply-fixes closed
        # gc.failure_class=hard three times, and the loop root closed pass.
        # Scope membership is what stops the loop: the engine skips the
        # members that have not run and closes the body with gc.outcome=fail.
        root = pathlib.Path(__file__).resolve().parents[1]
        scope = "fix-body"
        steps = {step["id"]: step for step in load_formula(root, "fix-loop-base")["steps"]}
        self.assertEqual(
            steps[scope]["metadata"],
            {"gc.kind": "scope", "gc.scope_name": "fix-loop", "gc.scope_role": "body"},
        )
        self.assertNotIn("check", steps[scope])
        members = {step_id for step_id, step in steps.items() if step["metadata"].get("gc.scope_ref") == scope}
        self.assertEqual(members, {"plan-fixes", "apply-fixes", "re-review"})
        for step_id in members:
            with self.subTest(step=step_id):
                metadata = steps[step_id]["metadata"]
                self.assertEqual(metadata["gc.scope_role"], "member")
                # Checked steps: the engine copies step metadata onto each
                # re-spawned attempt bead, so abort_scope would stop a healthy
                # loop whose second attempt closed with no gc.outcome.
                self.assertNotIn("gc.on_fail", metadata)
                # A member waits only on members of its own scope.
                self.assertLessEqual(set(steps[step_id].get("needs", [])), members)
        self.assertEqual(steps["re-review"]["needs"], ["apply-fixes"])
        # The body needs exactly the members no other member needs.
        needed = {need for step_id in members for need in steps[step_id].get("needs", [])}
        self.assertEqual(steps[scope]["needs"], sorted(members - needed))

        # Overriding a step replaces its metadata, scope included: the derived
        # loops must extend the base without redefining a scoped step.
        for pack, derived in (
            ("gstack", "gstack-fix-loop"),
            ("bmad", "bmad-fix-loop"),
            ("superpowers", "superpowers-fix-loop"),
            ("compound-engineering", "compound-fix-loop"),
        ):
            with self.subTest(derived=derived):
                data = load_formula(root.parent / pack, derived)
                self.assertEqual(data["extends"], ["fix-loop-base"])
                self.assertFalse({step["id"] for step in data.get("steps", [])} & (members | {scope}))

        body = " ".join((root / "assets/workflows/fix-loop-base/fix-body.md").read_text(encoding="utf-8").split())
        for fragment in (
            "never claim, update, or close this bead",
            "`gc.on_fail=abort_scope`",
            "closes this latch with `gc.outcome=fail`",
            "the loop root closes `gc.outcome=fail`",
            "stay on the step that failed",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, body)

        # The prose promises only what the scope does: the re-review is
        # skipped and the root fails; class and reason stay on the step.
        apply_fixes = " ".join((root / "assets/workflows/fix-loop-base/apply-fixes.md").read_text(encoding="utf-8").split())
        for fragment in (
            "`gc.failure_class=hard` ends the step at once and the re-review does not start",
            "members of the loop's `fix-body` scope",
            "closes the loop root `gc.outcome=fail`",
            "The root does not copy `gc.failure_class` or `gc.failure_reason`",
            "An explicit `gc.outcome=fail` is terminal from attempt 2 on",
            "close the step WITHOUT `gc.outcome`",
            "unless the failure reason names an environment blocker",
            "`decide-repair`'s probe block governs",
        ):
            with self.subTest(doc="apply-fixes", fragment=fragment):
                self.assertIn(fragment, apply_fixes)
        decide = " ".join(
            (root / "assets/workflows/build-from-review-base/decide-repair.md").read_text(encoding="utf-8").split()
        )
        for fragment in (
            "A loop root closed `gc.outcome=fail`",
            "`fix-body` scope",
            "read its `gc.failure_class` and `gc.failure_reason`",
            "do not launch another loop for it",
            "--metadata-field gc.kind=ralph",
            "the class may sit on the iteration beads rather than on the control",
            "unless the failure reason names an environment blocker",
            "the probe block below governs",
        ):
            with self.subTest(doc="decide-repair", fragment=fragment):
                self.assertIn(fragment, decide)
        requirements = " ".join((root / "REQUIREMENTS.md").read_text(encoding="utf-8").split())
        self.assertIn("Stopping The Fix Loop On A Failed Step (gc-80xjc5)", requirements)
        for fragment in (
            "An explicit `gc.outcome=fail` is therefore terminal from attempt 2 on",
            "a retry is signalled by closing WITHOUT `gc.outcome`",
        ):
            with self.subTest(doc="REQUIREMENTS", fragment=fragment):
                self.assertIn(fragment, requirements)

    def test_fix_loop_apply_step_writes_the_repair_summary_that_decide_repair_reads(self) -> None:
        # gc-0d4124: apply-fixes asked for a "fix summary" and named no file,
        # schema or metadata key, while decide-repair required "the repair
        # self-check record" before approving. After an APPROVED re-review
        # (gcas-cfi13w: commit 8117d8a15, CI green) decide-repair launched a
        # second, evidence-only loop (gcas-oopady) only to produce the record.
        # The producer names the artifact, the key on the loop root and the
        # validator line; the consumer reads that key and, when it is absent,
        # reconstructs the record from the apply step's close reason instead
        # of launching a loop.
        root = pathlib.Path(__file__).resolve().parents[1]
        schema_text = (root / "schemas" / "build" / "repair-summary.v1.yaml").read_text(encoding="utf-8")
        self.assertIn("schema_id: gc.build.repair-summary.v1", schema_text)
        sections = re.findall(r"^  - (.+)$", schema_text.split("required_sections:")[1], re.MULTILINE)
        self.assertEqual(sections, ["Repair", "Findings Addressed", "Coverage", "Self-Check", "Changed Files"])

        apply_fixes = (root / "assets/workflows/fix-loop-base/apply-fixes.md").read_text(encoding="utf-8")
        for fragment in (
            "`repair-summary-<claimed-step-id>.md` in the build's artifact root",
            "the directory of `{{findings_path}}`",
            "A close reason is\nnot the record; this file is.",
            "schema: gc.build.repair-summary.v1",
            "  id: <loop-root-id>\n  formula: fix-loop-base",
            "repair:\n  commit: <git rev-parse HEAD after the last push, the value of gc.build.handoff_commit;",
            "| id | status |\n| --- | --- |\n| F1 | covered |",
            "| id | command | exit | result |",
            f"{self.VALIDATOR_RESOLVER} --schema gc.build.repair-summary.v1 --path <absolute path of repair-summary-<claimed-step-id>.md>",
            'gc bd update "<loop-root-id>" --set-metadata "gc.build.repair_summary_path=<absolute path of repair-summary-<claimed-step-id>.md>"',
            ".metadata[\"gc.build.repair_summary_path\"]'`\nmust print the path.",
            "Artifact validation: the controller gates this step with `../assets/scripts/checks/handoff-commit-ancestor.sh`",
        ):
            with self.subTest(asset="apply-fixes.md", fragment=fragment):
                self.assertIn(fragment, apply_fixes)
        # Every mention of the summary names the artifact; "fix summary" named nothing.
        self.assertNotIn("in the fix summary", apply_fixes)
        # The template's headings are the schema's required sections, in order.
        positions = [apply_fixes.index(f"## {section}\n") for section in sections]
        self.assertEqual(positions, sorted(positions))

        for formula in ("build-from-plan", "build-from-review"):
            decide = rendered_step_text(root, formula, "decide-repair")
            with self.subTest(formula=formula, step="decide-repair"):
                for fragment in (
                    "records on the LOOP root (not this\nworkflow root) as `gc.build.repair_summary_path`",
                    ".metadata[\"gc.build.repair_summary_path\"]'`",
                    f"{self.VALIDATOR_RESOLVER} --schema gc.build.repair-summary.v1 --path <that path>",
                    "**When `gc.build.repair_summary_path` is absent on the loop root**",
                    "reconstruct the record yourself and approve",
                    '`gc bd dep list "<loop-root-id>" --direction=up --json`',
                    "Its `close_reason` is where the\n   proofs went",
                    "/repair-summary-<apply-step-id>.md` as a\n   `gc.build.repair-summary.v1` artifact",
                    '`gc bd update "<loop-root-id>" --set-metadata "gc.build.repair_summary_path=<absolute path>"`',
                    "never gets another loop only to produce this record",
                    "never invent a command or an exit code no\n   source states",
                ):
                    self.assertIn(fragment, decide)
                self.assertNotIn("A re-review that approved a pass without that record is missing evidence", decide)
                self.assertNotIn("repair artifact", decide)

    def test_repair_review_and_publish_do_not_depend_on_a_reaped_worktree(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        for formula in ("build-from-plan", "build-from-review"):
            repair = " ".join(rendered_step_text(root, formula, "decide-repair").split())
            with self.subTest(formula=formula, step="decide-repair"):
                # The approved commit is no longer read out of a worktree
                # that a closed bead owns or that the re-reviewer removed.
                self.assertNotIn("in the worktree that the MOST RECENT approving re-review actually reviewed", repair)
                self.assertIn(
                    "must be the commit that the MOST RECENT approving re-review actually reviewed, "
                    "resolved fresh at the moment you record it",
                    repair,
                )
                self.assertIn("the commit that re-review's report names", repair)
                self.assertIn("the loop root's `gc.build.handoff_commit`", repair)
                self.assertNotIn("gh pr view", repair)
                self.assertIn("Do not look for it with `git rev-parse HEAD` in a worktree", repair)
                self.assertIn("both may be gone by now (gc-mpaqx)", repair)
                self.assertIn("Never carry it forward from an earlier attempt or an unrelated continuation", repair)
            publish = " ".join(rendered_step_text(root, formula, "publish").split())
            with self.subTest(formula=formula, step="publish"):
                self.assertIn("Where to push from (gc-mpaqx): never the implementation worktree.", publish)
                self.assertIn("the approved commit is still in the repository", publish)
                self.assertIn("$GC_CITY/.gc/worktrees/$GC_RIG-scratch/publish-<claimed-step-id>", publish)
                self.assertIn("push from there so the pre-push hooks test that commit", publish)
        # The re-review report is where repair-review reads the commit from.
        re_review = (root / "assets/workflows/fix-loop-base/re-review.md").read_text(encoding="utf-8")
        self.assertIn("Name the commit you reviewed (`git rev-parse HEAD` there) in the report.", " ".join(re_review.split()))
        # Fix workers were already kept in their own directory (38e1ab26) and
        # never told to use the implementation worktree; that stays as it is.
        apply_fixes = (root / "assets/workflows/fix-loop-base/apply-fixes.md").read_text(encoding="utf-8")
        self.assertIn("Work only in your own session's working directory.", apply_fixes)
        self.assertNotIn("implementation worktree", apply_fixes)

    def test_default_continuation_entrypoints_extend_suffix_bases(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        expected = {
            "build-from-requirements": "build-from-requirements-base",
            "build-from-plan": "build-from-plan-base",
            "build-from-decompose": "build-from-decompose-base",
            "build-from-convoy": "build-from-convoy-base",
            "build-from-review": "build-from-review-base",
        }
        for formula, base in expected.items():
            with self.subTest(formula=formula):
                data = load_formula(root, formula)
                self.assertEqual(data["extends"], [base])
                self.assertFalse(data["target_required"])
                self.assertEqual(data["catalog"]["name"], formula)
                self.assertNotIn("internal", data)

    def test_build_basic_extends_full_lifecycle_base(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        data = load_formula(root, "build-basic")
        resolved = resolve_formula(root, "build-basic")

        self.assertEqual(data["extends"], ["build-base"])
        self.assertEqual([step["id"] for step in resolved["steps"]], BUILD_BASE_STEPS)
        self.assertEqual(data["catalog"]["name"], "build-basic")
        review_step = next(step for step in data["steps"] if step["id"] == "review")
        self.assertEqual(review_step["expand"], "build-basic-review")
        self.assertEqual(
            review_step["expand_vars"],
            {
                "implementation_target": "{{implementation_target}}",
                "review_verification_scope": "{{review_verification_scope}}",
            },
        )
        self.assertEqual(review_step["needs"], ["summarize-implementation"])
        self.assertNotIn("check", review_step)

        summary_step = next(step for step in resolved["steps"] if step["id"] == "summarize-implementation")
        self.assertEqual(summary_step["metadata"]["gc.run_target"], "gc.run-operator")
        self.assertEqual(
            summary_step["metadata"]["gc.build.artifact_schema"],
            "gc.build.implementation-summary.v1",
        )
        self.assertEqual(
            summary_step["metadata"]["gc.build.artifact_path_keys"],
            "gc.build.implementation_summary_path",
        )
        self.assertEqual(summary_step["needs"], ["implement", "implement-same-session"])
        text = effective_formula_text(root, "build-basic")
        for fragment in (
            "generate-requirements",
            "implementation-plan",
            "design-review",
            "create-beads",
            "implementation summary path",
            "guided starter factory",
            "factory-run.md",
            "summarize-implementation",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, text)
        self.assertNotIn('id = "compound"', text)

        decompose = next(step for step in data["steps"] if step["id"] == "decompose")
        decompose_description = node_description(root, decompose)
        for fragment in (
            "gc.input_convoy_id",
            "implementation convoy",
            "workflow root bead",
            "before closing",
            "gc convoy create <name> <work-item-id...> --json",
            "Do not create an empty convoy",
            "Do not call `gc convoy add` for newly-created beads",
            "Do not call `gc bd show <implementation-convoy-id>`",
            "Do not use `gc bd create --root-bead`",
        ):
            with self.subTest(step="decompose", fragment=fragment):
                self.assertIn(fragment, decompose_description)

    def test_build_basic_v2_uses_approachable_factory_techniques(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        review = load_formula(root, "build-basic-review")
        self.assertEqual(review["type"], "expansion")
        self.assertEqual(review["requires"]["formula_compiler"], ">=2.0.0")
        self.assertEqual(
            review["vars"]["implementation_target"]["default"],
            "gc.implementation-worker",
        )

        templates = {template["id"]: template for template in review["template"]}
        loop = templates["{target}.build-basic-review-loop"]
        self.assertEqual(
            [child["id"] for child in loop["children"]],
            [
                "{target}.acceptance-review",
                "{target}.test-evidence-review",
                "{target}.simplicity-review",
                "{target}.preflight-review",
                "{target}.synthesize-review",
                "{target}.apply-review-findings",
            ],
        )
        for target in (
            "gc.implementation-reviewer",
            "gc.gap-analyst",
            "gc.design-implementation-reviewer",
        ):
            with self.subTest(target=target):
                self.assertIn(
                    target,
                    [
                        child["metadata"]["gc.run_target"]
                        for child in loop["children"]
                        if child.get("metadata", {}).get("gc.run_target")
                    ],
                )
        self.assertEqual(
            loop["children"][-1]["metadata"]["gc.continuation_group"],
            "build-basic-review-fixes",
        )

        asset_text = "\n".join(
            path.read_text(encoding="utf-8")
            for path in sorted((root / "assets" / "workflows" / "build-basic-review").glob("*.md"))
        )
        for fragment in (
            "starter factory",
            "three review lanes",
            "code_review.verdict=done|iterate",
            "code_review.acceptance_verdict=approve",
            "code_review.test_evidence_verdict=approve",
            "code_review.simplicity_verdict=approve",
            "gc bd update \"$CLAIMED_BEAD_ID\"",
            "source anchor/worktree",
            "launcher rig root may remain unchanged",
            "not to the launcher rig root",
            "normalized `gc.build.review.v1` artifact with `status: approved`",
            "Do not invoke provider-native subagents",
            "Implementation Worktrees",
            "`gc.work_dir` is the launcher rig root, not the implementation worktree",
            "Do not inspect or edit the launcher checkout",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, asset_text)

        requirements_text = (root / "assets/workflows/build-basic/requirements.md").read_text(
            encoding="utf-8"
        )
        for fragment in ("goal", "constraints", "acceptance criteria", "non-goals", "open questions"):
            with self.subTest(asset="requirements", fragment=fragment):
                self.assertIn(fragment, requirements_text)

        plan_review_text = (root / "assets/workflows/build-basic/plan-review.md").read_text(
            encoding="utf-8"
        )
        for fragment in (
            "implementation readiness",
            "requirements traceability",
            "task boundaries",
            "test commands",
            "risk",
            "gc.build.plan_review_report_path",
            "Do not write or overwrite\n`gc.build.review_report_path`",
        ):
            with self.subTest(asset="plan-review", fragment=fragment):
                self.assertIn(fragment, plan_review_text)

        for relative_path in (
            "assets/workflows/do-work/implement.md",
            "assets/workflows/do-work-item/implement-item.md",
        ):
            text = (root / relative_path).read_text(encoding="utf-8")
            for fragment in (
                "`## Summary`",
                "`## Intended Behavior`",
                "`## Changed Files`",
                "`## Verification`",
                "`## Remaining Risks`",
                "first verification command",
                "final proof command",
                "observed pass/fail result",
            ):
                with self.subTest(asset=relative_path, fragment=fragment):
                    self.assertIn(fragment, text)

        finalize_text = (root / "assets/workflows/build-basic/finalize.md").read_text(encoding="utf-8")
        publish_text = (root / "assets/workflows/build-basic/publish.md").read_text(encoding="utf-8")
        summary_text = (root / "assets/workflows/build-base/summarize-implementation.md").read_text(encoding="utf-8")
        for fragment in (
            "factory-run.md",
            "methodology",
            "review lanes",
            "next human action",
            "canonical implementation summary",
            "`gc.build.implementation_summary_path`",
            "`implementation-summary.md`",
            "`gc.build.implementation-summary.v1`",
            "source anchor/worktree",
            "not a partial build",
            "Use `status: approved`",
        ):
            with self.subTest(asset="finalize", fragment=fragment):
                self.assertIn(fragment, finalize_text)
        for fragment in (
            "approved source anchor/worktree",
            "Do not mark publish failed or downgrade the workflow",
            "preserving the approved build outcome",
            "Never set\n`gc.outcome=noop`",
            "--set-metadata 'gc.outcome=pass'",
            "--set-metadata 'gc.publish_outcome=noop'",
            "--set-metadata 'gc.publish_mode=disabled'",
        ):
            with self.subTest(asset="publish", fragment=fragment):
                self.assertIn(fragment, publish_text)
        for fragment in (
            "canonical build implementation summary",
            "`gc.build.implementation_summary_path`",
            "`implementation-summary.md`",
            "`gc.build.implementation-summary.v1`",
            "accepted requirement IDs",
            "source anchor ids",
            "per-item summary paths",
        ):
            with self.subTest(asset="summarize-implementation", fragment=fragment):
                self.assertIn(fragment, summary_text)

        for relative_path in (
            "assets/workflows/build-basic/requirements.md",
            "assets/workflows/build-basic/plan.md",
            "assets/workflows/build-basic/decompose.md",
            "assets/workflows/build-base/summarize-implementation.md",
            "assets/workflows/build-basic/finalize.md",
            "assets/workflows/build-basic-review/{target}.md",
            "assets/workflows/do-work/implement.md",
            "assets/workflows/do-work-item/implement-item.md",
        ):
            text = (root / relative_path).read_text(encoding="utf-8")
            for fragment in (
                "Use mapping objects for front matter",
                "`workflow: build-basic`",
                "workflow: {id: <workflow-root-id>",
                "Trace front matter must use the validator shape exactly",
                "`trace.upstream[]` entries must include `path` and `hash`",
                "do not use\n  `id`/`title`/`type` entries as the upstream shape",
                "scheme-qualified",
                "Markdown coverage table with the same status",
                "The validator only recognizes",
                "| ID | Status |",
                "Coverage statuses are not artifact statuses",
                "do not use `approved` in `trace.coverage[].status`",
            ):
                with self.subTest(asset=relative_path, fragment=fragment):
                    self.assertIn(fragment, text)

        for relative_path in (
            "assets/workflows/build-basic/finalize.md",
            "assets/workflows/build-basic-review/{target}.md",
        ):
            text = (root / relative_path).read_text(encoding="utf-8")
            self.assertIn(
                "Do not create any additional Markdown table with both an `ID` column and a",
                text,
            )

        for relative_path in (
            "assets/workflows/do-work/implement.md",
            "assets/workflows/do-work-item/implement-item.md",
            "assets/workflows/implement/summarize.md",
        ):
            text = (root / relative_path).read_text(encoding="utf-8")
            for fragment in (
                "validator only recognizes a table",
                "an `ID` column",
                "a `Status` column",
                "| ID | Status |",
            ):
                with self.subTest(asset=relative_path, fragment=fragment):
                    self.assertIn(fragment, text)

        for relative_path in (
            "assets/workflows/do-work/implement.md",
            "assets/workflows/do-work-item/implement-item.md",
            "assets/workflows/implementation-base/implement.md",
            "assets/workflows/implementation-item-base/implement-item.md",
            "assets/workflows/implement/summarize.md",
            "assets/workflows/build-base/summarize-implementation.md",
        ):
            text = (root / relative_path).read_text(encoding="utf-8")
            for fragment in (
                "read the launcher rig root from the workflow root bead's `gc.work_dir`",
                MANUAL_BUILD_ARTIFACT_CHECK_COMMAND,
                "fix every reported validation error before setting `gc.outcome=pass`",
            ):
                with self.subTest(asset=relative_path, fragment=fragment):
                    self.assertIn(fragment, text)

    SUMMARY_PATH_FRAGMENTS = (
        "outside the repo's tracked tree",
        "`{{artifact_root}}/task-<source-anchor-id>-summary.md`",
        "Resolve a relative artifact root against the launcher rig root in `gc.work_dir`",
        "Only if the artifact root is blank or an unfilled placeholder, use `$WORKTREE/.gc-artifacts/<source-anchor-id>/summary.md`; it must never be committed",
        "Record the absolute path on the workflow root bead as `gc.implementation.summary_path`",
        "Never write it at the worktree root",
        "never `git add -A` or `git add .`",
        "`git diff --cached --name-only` lists no summary, report, or other workflow artifact",
    )

    def test_per_item_implementation_summary_is_bead_scoped_and_never_committed(
        self,
    ) -> None:
        """gc-9949w: the per-item implement prompts said to write the summary
        "inside `$WORKTREE`" without naming a path, so workers wrote
        `<bead>-implementation-summary.md` at the worktree root (which
        `git add -A` committed: 14 sidecars on ascent main) or overwrote one
        shared `.gc-artifacts/implementation-summary.md` (gcas-j201cw). The
        summary now goes to the bead-scoped `{{artifact_root}}` path that
        close-source-anchor already targets, and commits carry only the change.
        Checked in all four prompts (gc-6svtga's scope) and in what the three
        build-* formulas actually render through their drains.
        """
        root = pathlib.Path(__file__).resolve().parents[1]
        for relative_path in (
            "assets/workflows/do-work/implement.md",
            "assets/workflows/do-work-item/implement-item.md",
            "assets/workflows/implementation-base/implement.md",
            "assets/workflows/implementation-item-base/implement-item.md",
        ):
            # Prose wraps at each file's own width; match on whitespace-normalized text.
            normalized = " ".join((root / relative_path).read_text(encoding="utf-8").split())
            for fragment in self.SUMMARY_PATH_FRAGMENTS:
                with self.subTest(asset=relative_path, fragment=fragment):
                    self.assertIn(fragment, normalized)
            with self.subTest(asset=relative_path, fragment="no unnamed $WORKTREE write"):
                self.assertNotIn("Write this artifact inside `$WORKTREE`", normalized)
        for formula in self.R13_BUILD_FORMULAS:
            for step, drained_step in (("implement", "implement"), ("implement-same-session", "implement-item")):
                normalized = " ".join(drained_step_text(root, formula, step, drained_step).split())
                for fragment in self.SUMMARY_PATH_FRAGMENTS:
                    with self.subTest(formula=formula, step=step, fragment=fragment):
                        self.assertIn(fragment, normalized)
        # The implement step and close-source-anchor must name one destination,
        # and close-source-anchor must keep an already-durable path as-is.
        close = " ".join(
            (root / "assets/workflows/do-work/close-source-anchor.md").read_text(encoding="utf-8").split()
        )
        self.assertIn("`{{artifact_root}}/task-<source-anchor-id>-summary.md`", close)
        self.assertIn("If the current evidence path is already outside any worktree", close)

    def test_build_basic_review_context_is_worktree_anchored(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        workflow_dir = root / "assets" / "workflows" / "build-basic-review"
        setup = (workflow_dir / "{target}.setup-build-basic-review.md").read_text(
            encoding="utf-8"
        )
        acceptance = (workflow_dir / "{target}.acceptance-review.md").read_text(
            encoding="utf-8"
        )
        test_evidence = (workflow_dir / "{target}.test-evidence-review.md").read_text(
            encoding="utf-8"
        )
        simplicity = (workflow_dir / "{target}.simplicity-review.md").read_text(
            encoding="utf-8"
        )
        synthesize = (workflow_dir / "{target}.synthesize-review.md").read_text(
            encoding="utf-8"
        )
        apply = (workflow_dir / "{target}.apply-review-findings.md").read_text(
            encoding="utf-8"
        )

        for fragment in (
            "gc.build.code_review_context_path",
            "Implementation Worktrees",
            "metadata.work_dir",
            "Do not write\nliteral command substitutions",
            r"rg -n '\$\((cat|date)'",
        ):
            with self.subTest(asset="setup", fragment=fragment):
                self.assertIn(fragment, setup)

        # gc-s01jec: an item worktree can still be missing (the engine keeps it until the
        # root closes, gc-9ciduc), so setup must rebuild it from the recorded hand-off
        # commit and pin it, not fail.
        flat = " ".join(setup.split())
        for fragment in (
            "recover the worktree instead of failing",
            "keeps an item worktree until the workflow root closes (gc-9ciduc), so a missing one is the exception",
            "gc.build.handoff_commit",
            "worktree add --detach <path> <commit>",
            "set `work_dir=<path>` on the workflow root and on the source anchor",
            "gc.build.review_subject_commit=<commit>",
            "only when the hand-off commit itself cannot be found",
        ):
            with self.subTest(asset="setup-recovery", fragment=fragment):
                self.assertIn(fragment, flat)

        for asset_name, text in (
            ("acceptance", acceptance),
            ("test-evidence", test_evidence),
            ("simplicity", simplicity),
            ("synthesize", synthesize),
            ("apply", apply),
        ):
            with self.subTest(asset=asset_name, fragment="context path"):
                self.assertIn("gc.build.code_review_context_path", text)
            with self.subTest(asset=asset_name, fragment="worktree section"):
                self.assertIn("Implementation Worktrees", text)
            with self.subTest(asset=asset_name, fragment="launcher root"):
                self.assertIn(
                    "`gc.work_dir` is the launcher rig root, not the implementation worktree",
                    text,
                )

        for asset_name, text in (
            ("acceptance", acceptance),
            ("test-evidence", test_evidence),
            ("simplicity", simplicity),
            ("apply", apply),
        ):
            with self.subTest(asset=asset_name, fragment="cd worktree"):
                self.assertIn('cd "$WORKTREE"', text)
            with self.subTest(asset=asset_name, fragment="pwd verification"):
                self.assertIn("pwd -P", text)

        self.assertIn("do not patch the launcher root", apply)
        self.assertIn("source anchor and implementation\nworktree", synthesize)
    def test_build_artifact_prompts_use_set_metadata_for_paths(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        path_contracts = {
            "assets/workflows/build-base/requirements.md": ["gc.build.requirements_path"],
            "assets/workflows/build-base/plan.md": ["gc.build.plan_path"],
            "assets/workflows/build-base/decompose.md": ["gc.build.decomposition_path"],
            "assets/workflows/build-base/summarize-implementation.md": ["gc.build.implementation_summary_path"],
            "assets/workflows/build-base/review.md": ["gc.build.review_report_path"],
            "assets/workflows/build-base/finalize.md": ["gc.build.final_report_path"],
            "assets/workflows/build-basic/requirements.md": ["gc.build.requirements_path"],
            "assets/workflows/build-basic/plan.md": ["gc.build.plan_path"],
            "assets/workflows/build-basic/decompose.md": ["gc.build.decomposition_path"],
            "assets/workflows/build-basic/review.md": ["gc.build.review_report_path"],
            "assets/workflows/build-basic/finalize.md": [
                "gc.build.implementation_summary_path",
                "gc.build.final_report_path",
                "gc.build.factory_run_path",
            ],
            "assets/workflows/build-basic-review/{target}.md": ["gc.build.review_report_path"],
        }

        for relative_path, keys in path_contracts.items():
            text = (root / relative_path).read_text(encoding="utf-8")
            with self.subTest(asset=relative_path, fragment="metadata warning"):
                self.assertIn("Do not use `gc bd update --metadata 'key=value'`", text)
            for fragment in (
                'gc bd update "<claimed-step-id>" --set-metadata "gc.outcome=pass"',
                'gc bd close "<claimed-step-id>" --reason "<concise reason>"',
                "Do not pass\n`--metadata` or `--set-metadata` to `gc bd close`",
            ):
                with self.subTest(asset=relative_path, fragment=fragment):
                    self.assertIn(fragment, text)
            positive_guidance = "\n".join(
                line for line in text.splitlines() if "Do not use" not in line
            )
            self.assertIsNone(
                re.search(r"gc bd update[^`\n]*--metadata ['\"]?[A-Za-z0-9_.-]+=", positive_guidance),
                relative_path,
            )
            for key in keys:
                with self.subTest(asset=relative_path, key=key):
                    self.assertIn("--set-metadata", text)
                    self.assertIn(f"{key}=<", text)

    def test_third_party_build_packs_extend_base_and_vendor_sources(self) -> None:
        gascity_root = pathlib.Path(__file__).resolve().parents[1]
        packs_root = gascity_root.parent
        for pack_name, expected in THIRD_PARTY_BUILD_PACKS.items():
            with self.subTest(pack=pack_name):
                pack_root = packs_root / pack_name
                formula_name = expected["formula"]
                data = load_formula(pack_root, formula_name)
                resolved = resolve_formula_from_dirs(
                    [gascity_root / "formulas", pack_root / "formulas"],
                    formula_name,
                )

                self.assertEqual(data["extends"], ["build-base"])
                self.assertEqual(data["formula"], formula_name)
                self.assertEqual(data["catalog"]["name"], formula_name)
                self.assertEqual(data["vars"]["implementation_target"]["default"], expected["implementation_target"])
                for var_name, default in methodology_selector_defaults(expected).items():
                    with self.subTest(pack=pack_name, var=var_name):
                        self.assertEqual(resolved["vars"][var_name]["default"], default)
                expected_steps = BUILD_BASE_STEPS + expected.get("extra_steps", [])
                self.assertEqual([step["id"] for step in resolved["steps"]], expected_steps)
                self.assertNotIn("compound", [step["id"] for step in resolved["steps"]])
                step_by_id = {step["id"]: step for step in data["steps"]}
                if "implementation-readiness" in expected.get("extra_steps", []):
                    self.assertEqual(step_by_id["implementation-readiness"]["needs"], ["decompose"])
                    self.assertEqual(
                        step_by_id["implementation-readiness"]["metadata"]["gc.run_target"],
                        "bmad.readiness-reviewer",
                    )
                    self.assertEqual(step_by_id["implement"]["needs"], ["implementation-readiness"])
                    self.assertEqual(
                        step_by_id["implement-same-session"]["needs"],
                        ["implementation-readiness"],
                    )
                self.assertEqual(step_by_id["implement"]["metadata"]["gc.run_target"], "{{implementation_target}}")
                self.assertNotIn("expand", step_by_id["implement"])
                self.assertEqual(step_by_id["implement"]["condition"], "{{drain_policy}} == separate")
                self.assertEqual(step_by_id["implement"]["drain"]["context"], "separate")
                self.assertEqual(step_by_id["implement"]["drain"]["formula"], expected["implementation_formula"])
                self.assertEqual(step_by_id["implement"]["drain"]["member_access"], "exclusive")
                self.assertEqual(
                    step_by_id["implement-same-session"]["metadata"]["gc.run_target"],
                    "{{implementation_target}}",
                )
                self.assertEqual(
                    step_by_id["implement-same-session"]["condition"],
                    "{{drain_policy}} == same-session",
                )
                self.assertEqual(step_by_id["implement-same-session"]["drain"]["context"], "shared")
                self.assertEqual(
                    step_by_id["implement-same-session"]["drain"]["formula"],
                    expected["implementation_item_formula"],
                )
                self.assertEqual(
                    step_by_id["implement-same-session"]["drain"]["member_access"],
                    "exclusive",
                )
                self.assertEqual(
                    step_by_id["implement-same-session"]["drain"]["on_item_failure"],
                    "skip_remaining",
                )
                self.assertTrue(step_by_id["implement-same-session"]["drain"]["item"]["single_lane"])
                review_step = step_by_id["review"]
                self.assertEqual(review_step["needs"], ["summarize-implementation"])
                self.assertEqual(review_step["expand"], expected["review_expansion"])
                expected_review_expand_vars = {
                    "implementation_target": "{{implementation_target}}",
                    "review_mode": "{{review_mode}}",
                    "artifact_path_keys": "gc.build.review_report_path",
                }
                expected_review_expand_vars.update(expected.get("review_expand_vars", {}))
                self.assertEqual(
                    review_step["expand_vars"],
                    expected_review_expand_vars,
                )

                pack_data = tomllib.loads((pack_root / "pack.toml").read_text(encoding="utf-8"))
                self.assertEqual(pack_data["pack"]["name"], pack_name)
                base_import = pack_data["imports"][expected["base_import_binding"]]
                self.assertEqual(base_import["source"], expected["base_import_source"])

                vendor_root = pack_root / "vendor" / expected["vendor"]
                self.assertTrue((vendor_root / "LICENSE").is_file())
                upstream = tomllib.loads((vendor_root / "upstream.toml").read_text(encoding="utf-8"))["upstream"]
                self.assertEqual(upstream["source"], expected["upstream"])
                self.assertEqual(upstream["commit"], expected["commit"])
                self.assertEqual(upstream["license"], "MIT")

                formula_text = effective_formula_text_from_dirs(
                    [gascity_root / "formulas", pack_root / "formulas"],
                    formula_name,
                )
                for step_id, skill_name in expected["skills"].items():
                    self.assertTrue((vendor_root / "skills" / skill_name / "SKILL.md").is_file())
                    self.assertTrue((pack_root / "skills" / skill_name / "SKILL.md").is_file())
                    self.assertIn(f"assets/workflows/{formula_name}/{step_id}.md", formula_text)

                for persona_asset in expected.get("persona_assets", set()):
                    self.assertTrue((vendor_root / "agents" / persona_asset).is_file())

                for prompt_asset in expected.get("prompt_assets", set()):
                    self.assertTrue((vendor_root / prompt_asset).is_file())

                decompose_text = effective_formula_text_from_dirs(
                    [gascity_root / "formulas", pack_root / "formulas"],
                    formula_name,
                )
                if pack_name == "bmad":
                    decompose_text = (pack_root / "assets/workflows/bmad-build/decompose.md").read_text(
                        encoding="utf-8",
                    )
                for fragment in (
                    "gc.input_convoy_id",
                    "implementation convoy",
                    "workflow root bead",
                    "before closing",
                ):
                    with self.subTest(pack=pack_name, step="decompose", fragment=fragment):
                        self.assertIn(fragment, decompose_text)

    def test_third_party_build_steps_expand_native_delegation_to_gascity_formulas(self) -> None:
        gascity_root = pathlib.Path(__file__).resolve().parents[1]
        packs_root = gascity_root.parent
        for pack_name, expected in THIRD_PARTY_BUILD_PACKS.items():
            pack_root = packs_root / pack_name
            build = load_formula(pack_root, expected["formula"])
            step_by_id = {step["id"]: step for step in build["steps"]}

            for step_id, expansion_name in expected["expansions"].items():
                with self.subTest(pack=pack_name, step=step_id, expansion=expansion_name):
                    self.assertEqual(step_by_id[step_id]["expand"], expansion_name)
                    expansion = load_formula(pack_root, expansion_name)
                    self.assertEqual(expansion["formula"], expansion_name)
                    self.assertEqual(expansion["type"], "expansion")
                    self.assertEqual(expansion["contract"], "graph.v2")

                    nodes = formula_nodes(expansion)
                    self.assertGreaterEqual(len(nodes), 4)
                    text = effective_formula_text(pack_root, expansion_name)
                    self.assertIn("Gas City", text)
                    self.assertIn("Do not invoke provider-native subagents", text)
                    self.assertNotIn("Task tool (general-purpose):", text)
                    self.assertNotIn("Dispatch implementer subagent", text)

                    for node in nodes:
                        target = node.get("metadata", {}).get("gc.run_target", "")
                        if target:
                            assert_pack_or_role_route_target(
                                self,
                                target,
                                expansion.get("vars", {}),
                                pack_root,
                                pack_name,
                            )
                        description_file = node.get("description_file")
                        self.assertIsNotNone(description_file)
                        self.assertTrue((pack_root / "formulas" / description_file).resolve().is_file())

            item_formula = load_formula(pack_root, expected["implementation_formula"])
            with self.subTest(pack=pack_name, item_formula=expected["implementation_formula"]):
                self.assertEqual(item_formula["formula"], expected["implementation_formula"])
                self.assertEqual(item_formula["contract"], "graph.v2")
                self.assertEqual(item_formula["extends"], ["do-work"])
                self.assertNotEqual(item_formula.get("type"), "expansion")
                self.assertTrue(item_formula["target_required"])

                resolved_item = resolve_formula_from_dirs(
                    [gascity_root / "formulas", pack_root / "formulas"],
                    expected["implementation_formula"],
                )
                if pack_name == "superpowers":
                    resolved_steps = {step["id"]: step for step in resolved_item["steps"]}
                    self.assertEqual(
                        set(resolved_steps),
                        {
                            "prepare-worktree",
                            "implement",
                            "write-failing-test",
                            "verify-test-fails",
                            "implement-change",
                            "verify-test-passes",
                            "task-review",
                            "record-item-result",
                            "close-source-anchor",
                        },
                    )
                    self.assertEqual(
                        {step_id: step.get("needs", []) for step_id, step in resolved_steps.items()},
                        {
                            "prepare-worktree": [],
                            "implement": ["prepare-worktree"],
                            "write-failing-test": ["implement"],
                            "verify-test-fails": ["write-failing-test"],
                            "implement-change": ["verify-test-fails"],
                            "verify-test-passes": ["implement-change"],
                            "task-review": ["verify-test-passes"],
                            "record-item-result": ["task-review"],
                            "close-source-anchor": ["record-item-result"],
                        },
                    )
                else:
                    self.assertEqual(
                        [step["id"] for step in resolved_item["steps"]],
                        ["prepare-worktree", "implement", "close-source-anchor"],
                    )
                self.assertTrue(any(step["id"] == "implement" for step in item_formula["steps"]))
                text = effective_formula_text_from_dirs(
                    [gascity_root / "formulas", pack_root / "formulas"],
                    expected["implementation_formula"],
                )
                self.assertIn("Gas City", text)
                self.assertIn("Do not invoke provider-native subagents", text)
                self.assertNotIn("Task tool (general-purpose):", text)
                self.assertNotIn("Dispatch implementer subagent", text)

                for node in formula_nodes(resolved_item):
                    target = node.get("metadata", {}).get("gc.run_target", "")
                    if target:
                        assert_pack_or_role_route_target(
                            self,
                            target,
                            resolved_item.get("vars", {}),
                            pack_root,
                            pack_name,
                        )
                    description_file = node.get("description_file")
                    self.assertIsNotNone(description_file)
                    self.assertTrue(
                        any(
                            (formula_dir / description_file).resolve().is_file()
                            for formula_dir in (gascity_root / "formulas", pack_root / "formulas")
                        )
                    )

            shared_item_formula = load_formula(pack_root, expected["implementation_item_formula"])
            with self.subTest(pack=pack_name, item_formula=expected["implementation_item_formula"]):
                self.assertEqual(shared_item_formula["formula"], expected["implementation_item_formula"])
                self.assertEqual(shared_item_formula["contract"], "graph.v2")
                self.assertEqual(shared_item_formula["extends"], ["do-work-item"])
                self.assertNotEqual(shared_item_formula.get("type"), "expansion")
                self.assertTrue(shared_item_formula["target_required"])
                self.assertTrue(shared_item_formula["internal"])
                self.assertTrue(shared_item_formula["single_lane"])

                resolved_shared = resolve_formula_from_dirs(
                    [gascity_root / "formulas", pack_root / "formulas"],
                    expected["implementation_item_formula"],
                )
                if pack_name == "superpowers":
                    resolved_steps = {step["id"]: step for step in resolved_shared["steps"]}
                    self.assertEqual(
                        set(resolved_steps),
                        {
                            "implement-item",
                            "write-failing-test",
                            "verify-test-fails",
                            "implement-change",
                            "verify-test-passes",
                            "task-review",
                            "record-item-result",
                            "close-source-anchor",
                        },
                    )
                    self.assertEqual(
                        {step_id: step.get("needs", []) for step_id, step in resolved_steps.items()},
                        {
                            "implement-item": [],
                            "write-failing-test": ["implement-item"],
                            "verify-test-fails": ["write-failing-test"],
                            "implement-change": ["verify-test-fails"],
                            "verify-test-passes": ["implement-change"],
                            "task-review": ["verify-test-passes"],
                            "record-item-result": ["task-review"],
                            "close-source-anchor": ["record-item-result"],
                        },
                    )
                else:
                    self.assertEqual([step["id"] for step in resolved_shared["steps"]], ["implement-item"])
                self.assertTrue(any(step["id"] == "implement-item" for step in shared_item_formula["steps"]))
                text = effective_formula_text_from_dirs(
                    [gascity_root / "formulas", pack_root / "formulas"],
                    expected["implementation_item_formula"],
                )
                self.assertIn("Gas City", text)
                self.assertIn("Do not invoke provider-native subagents", text)
                self.assertNotIn("Task tool (general-purpose):", text)
                self.assertNotIn("Dispatch implementer subagent", text)

                for node in formula_nodes(resolved_shared):
                    target = node.get("metadata", {}).get("gc.run_target", "")
                    if target:
                        assert_pack_or_role_route_target(
                            self,
                            target,
                            resolved_shared.get("vars", {}),
                            pack_root,
                            pack_name,
                        )
                    description_file = node.get("description_file")
                    self.assertIsNotNone(description_file)
                    self.assertTrue(
                        any(
                            (formula_dir / description_file).resolve().is_file()
                            for formula_dir in (gascity_root / "formulas", pack_root / "formulas")
                        )
                    )

            review_expansion = load_formula(pack_root, expected["review_expansion"])
            with self.subTest(pack=pack_name, expansion=expected["review_expansion"], route="review-fix"):
                self.assertEqual(
                    review_expansion["vars"]["implementation_target"]["default"],
                    expected["implementation_target"],
                )
                self.assertNotIn("drain_policy", review_expansion["vars"])
                review_fix_targets = [
                    node.get("metadata", {}).get("gc.run_target")
                    for node in formula_nodes(review_expansion)
                    if node.get("metadata", {}).get("gc.continuation_group", "").endswith("fixes")
                ]
                self.assertIn("{implementation_target}", review_fix_targets)
                gap_targets = [
                    node.get("metadata", {}).get("gc.run_target")
                    for node in formula_nodes(review_expansion)
                    if node["id"].endswith(".gap-analysis-review")
                ]
                self.assertEqual(gap_targets, [expected["gap_analysis_target"]])

    def test_third_party_methodology_contract_wrappers_are_adapter_selectable(self) -> None:
        gascity_root = pathlib.Path(__file__).resolve().parents[1]
        packs_root = gascity_root.parent
        for pack_name, expected in THIRD_PARTY_BUILD_PACKS.items():
            pack_root = packs_root / pack_name
            formula_dirs = [gascity_root / "formulas", pack_root / "formulas"]

            planning = load_formula(pack_root, expected["planning_formula"])
            with self.subTest(pack=pack_name, formula=expected["planning_formula"]):
                self.assertEqual(planning["extends"], ["planning-base"])
                self.assertFalse(planning["target_required"])
                self.assertTrue(planning["internal"])
                self.assertNotIn("catalog", planning)
                resolved = resolve_formula_from_dirs(formula_dirs, expected["planning_formula"])
                self.assertEqual(
                    [step["id"] for step in resolved["steps"]],
                    METHODOLOGY_STAGE_CONTRACTS["planning-base"]["steps"],
                )

            decomposition = load_formula(pack_root, expected["decomposition_formula"])
            with self.subTest(pack=pack_name, formula=expected["decomposition_formula"]):
                self.assertEqual(decomposition["extends"], ["decomposition-base"])
                self.assertFalse(decomposition["target_required"])
                self.assertTrue(decomposition["internal"])
                resolved = resolve_formula_from_dirs(formula_dirs, expected["decomposition_formula"])
                self.assertIn("decompose", [step["id"] for step in resolved["steps"]])
                if pack_name == "bmad":
                    self.assertIn("implementation-readiness", [step["id"] for step in resolved["steps"]])

            implementation = load_formula(pack_root, expected["implementation_entry_formula"])
            with self.subTest(pack=pack_name, formula=expected["implementation_entry_formula"]):
                self.assertEqual(implementation["extends"], ["implement"])
                self.assertTrue(implementation["target_required"])
                self.assertTrue(implementation["internal"])
                self.assertEqual(
                    implementation["vars"]["implementation_target"]["default"],
                    expected["implementation_target"],
                )
                steps = {step["id"]: step for step in implementation["steps"]}
                self.assertEqual(steps["drain-separate"]["drain"]["formula"], expected["implementation_formula"])
                self.assertEqual(
                    steps["drain-same-session"]["drain"]["formula"],
                    expected["implementation_item_formula"],
                )

            review = load_formula(pack_root, expected["code_review_entry_formula"])
            with self.subTest(pack=pack_name, formula=expected["code_review_entry_formula"]):
                self.assertEqual(review["extends"], ["code-review-base"])
                self.assertFalse(review["target_required"])
                self.assertTrue(review["internal"])
                self.assertEqual(review["mode"], "report")
                self.assertEqual(
                    review["vars"]["implementation_target"]["default"],
                    expected["implementation_target"],
                )
                write_report = next(step for step in review["steps"] if step["id"] == "write-report")
                self.assertEqual(write_report["expand"], expected["review_expansion"])
                expected_review_expand_vars = {
                    "implementation_target": "{{implementation_target}}",
                    "review_mode": "{{review_mode}}",
                }
                expected_review_expand_vars.update(
                    expected.get(
                        "code_review_entry_expand_vars",
                        expected.get("review_expand_vars", {}),
                    )
                )
                self.assertEqual(
                    write_report["expand_vars"],
                    expected_review_expand_vars,
                )
                text = effective_formula_text_from_dirs(formula_dirs, expected["code_review_entry_formula"])
                for fragment in ("{{subject_path}}", "{{report_path}}", "{{context_path}}"):
                    self.assertIn(fragment, text)

            fix_loop = load_formula(pack_root, expected["review_fix_formula"])
            with self.subTest(pack=pack_name, formula=expected["review_fix_formula"]):
                self.assertEqual(fix_loop["extends"], ["fix-loop-base"])
                self.assertFalse(fix_loop["target_required"])
                self.assertTrue(fix_loop["internal"])
                self.assertEqual(
                    fix_loop["vars"]["implementation_formula"]["default"],
                    expected["implementation_entry_formula"],
                )
                self.assertEqual(
                    fix_loop["vars"]["code_review_formula"]["default"],
                    expected["code_review_entry_formula"],
                )
                self.assertEqual(
                    fix_loop["vars"]["implementation_target"]["default"],
                    expected["implementation_target"],
                )

    def test_gstack_build_pack_models_garrytan_sprint_with_gascity_fanouts(self) -> None:
        gascity_root = pathlib.Path(__file__).resolve().parents[1]
        packs_root = gascity_root.parent
        pack_root = packs_root / "gstack"
        formula_dirs = [gascity_root / "formulas", pack_root / "formulas"]

        build = load_formula(pack_root, "gstack-build")
        resolved = resolve_formula_from_dirs(formula_dirs, "gstack-build")
        step_by_id = {step["id"]: step for step in build["steps"]}

        self.assertEqual(build["extends"], ["build-base"])
        self.assertEqual([step["id"] for step in resolved["steps"]], BUILD_BASE_STEPS + ["qa", "release-readiness"])
        self.assertEqual(build["vars"]["interaction_mode"]["default"], "interactive")
        self.assertEqual(build["vars"]["review_mode"]["default"], "interactive")
        self.assertEqual(step_by_id["requirements"]["metadata"]["gc.run_target"], "gstack.office-hours")
        self.assertEqual(step_by_id["plan-review"]["expand"], "gstack-plan-review")
        self.assertEqual(step_by_id["qa"]["expand"], "gstack-qa-review")
        self.assertEqual(step_by_id["release-readiness"]["expand"], "gstack-release-readiness")
        self.assertEqual(step_by_id["finalize"]["needs"], ["release-readiness"])

        plan_review = load_formula(pack_root, "gstack-plan-review")
        plan_loop = {
            template["id"]: template
            for template in plan_review["template"]
        }["{target}.gstack-plan-review-loop"]
        self.assertEqual(
            [child["id"] for child in plan_loop["children"]],
            [
                "{target}.founder-scope-review",
                "{target}.design-plan-review",
                "{target}.engineering-plan-review",
                "{target}.devex-plan-review",
                "{target}.synthesize-plan-review",
                "{target}.apply-plan-review-findings",
            ],
        )
        for target in (
            "gstack.founder-reviewer",
            "gstack.design-reviewer",
            "gstack.eng-reviewer",
            "gstack.devex-reviewer",
        ):
            with self.subTest(expansion="plan-review", target=target):
                self.assertIn(
                    target,
                    [child["metadata"]["gc.run_target"] for child in plan_loop["children"] if "gc.run_target" in child["metadata"]],
                )
        self.assertEqual(
            plan_loop["children"][-1]["metadata"]["gc.continuation_group"],
            "gstack-plan-review-fixes",
        )

        code_review = load_formula(pack_root, "gstack-code-review")
        code_loop = {
            template["id"]: template
            for template in code_review["template"]
        }["{target}.gstack-code-review-loop"]
        self.assertEqual(
            [child["id"] for child in code_loop["children"]],
            [
                "{target}.staff-code-review",
                "{target}.qa-evidence-review",
                "{target}.security-review",
                "{target}.gap-analysis-review",
                "{target}.synthesize-code-review",
                "{target}.apply-review-findings",
            ],
        )
        for target in (
            "gstack.staff-reviewer",
            "gstack.qa-lead",
            "gstack.security-officer",
        ):
            with self.subTest(expansion="code-review", target=target):
                self.assertIn(
                    target,
                    [child["metadata"]["gc.run_target"] for child in code_loop["children"] if "gc.run_target" in child["metadata"]],
                )

        qa = load_formula(pack_root, "gstack-qa-review")
        qa_loop = {
            template["id"]: template
            for template in qa["template"]
        }["{target}.gstack-qa-loop"]
        self.assertEqual(
            [child["id"] for child in qa_loop["children"]],
            [
                "{target}.browser-qa",
                "{target}.regression-test-review",
                "{target}.qa-fix-findings",
                "{target}.synthesize-qa",
            ],
        )
        self.assertEqual(
            qa_loop["children"][2]["metadata"]["gc.continuation_group"],
            "gstack-qa-fixes",
        )

        release = load_formula(pack_root, "gstack-release-readiness")
        release_loop = {
            template["id"]: template
            for template in release["template"]
        }["{target}.gstack-release-readiness-loop"]
        self.assertEqual(
            [child["id"] for child in release_loop["children"]],
            [
                "{target}.document-release",
                "{target}.ship-readiness",
                "{target}.deployment-readiness",
                "{target}.synthesize-release-readiness",
            ],
        )

        asset_text = "\n".join(
            path.read_text(encoding="utf-8")
            for path in sorted((pack_root / "assets" / "workflows").glob("**/*.md"))
        )
        for fragment in (
            "garrytan/gstack",
            "Think -> Plan -> Build -> Review -> Test -> Ship -> Reflect",
            "office-hours",
            "plan-ceo-review",
            "plan-eng-review",
            "plan-design-review",
            "plan-devex-review",
            "review",
            "qa",
            "cso",
            "ship",
            "land-and-deploy",
            "document-release",
            "interaction_mode",
            "review_mode",
            "Do not invoke provider-native subagents",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, asset_text)

        readme = (pack_root / "README.md").read_text(encoding="utf-8")
        for fragment in (
            "garrytan/gstack",
            "`gstack-build`",
            "Think -> Plan -> Build -> Review -> Test -> Ship -> Reflect",
            "Gas City fanouts",
            "`interaction_mode`",
            "`review_mode`",
        ):
            with self.subTest(readme=fragment):
                self.assertIn(fragment, readme)

    def test_github_adapter_methodology_selector_matrix_covers_all_toolkits(self) -> None:
        gascity_root = pathlib.Path(__file__).resolve().parents[1]
        packs_root = gascity_root.parent
        scenarios = {
            "gascity": {
                "formula_dirs": [gascity_root / "formulas"],
                "selectors": METHODOLOGY_FORMULA_VARS,
                "implementation_target": "gc.implementation-worker",
                "separate_item_formula": "do-work",
                "pack_root": gascity_root,
            },
        }
        for pack_name, expected in THIRD_PARTY_BUILD_PACKS.items():
            pack_root = packs_root / pack_name
            scenarios[pack_name] = {
                "formula_dirs": [gascity_root / "formulas", pack_root / "formulas"],
                "selectors": methodology_selector_defaults(expected),
                "implementation_target": expected["implementation_target"],
                "separate_item_formula": expected["implementation_formula"],
                "pack_root": pack_root,
            }

        for toolkit, scenario in scenarios.items():
            with self.subTest(toolkit=toolkit):
                formula_dirs = scenario["formula_dirs"]
                selectors = scenario["selectors"]
                implementation_target = scenario["implementation_target"]
                separate_item_formula = scenario["separate_item_formula"]

                pr_adapter = resolve_formula_from_dirs(formula_dirs, "github-pr-review")
                issue_adapter = resolve_formula_from_dirs(formula_dirs, "github-issue-fix")
                self.assertFalse(pr_adapter["target_required"])
                self.assertFalse(issue_adapter["target_required"])
                pr_routes = {step["id"]: step["metadata"]["gc.run_target"] for step in pr_adapter["steps"]}
                issue_routes = {step["id"]: step["metadata"]["gc.run_target"] for step in issue_adapter["steps"]}
                self.assertEqual(pr_routes["run-review"], "gc.run-operator")
                self.assertEqual(issue_routes["build"], "gc.run-operator")

                pr_launch = {
                    "github_pr_url": "https://github.com/example/project/pull/123",
                    "code_review_formula": selectors["code_review_formula"],
                    "interaction_mode": "autonomous",
                    "review_mode": "report",
                }
                issue_launch = {
                    "github_issue_url": "https://github.com/example/project/issues/456",
                    "planning_formula": selectors["planning_formula"],
                    "decomposition_formula": selectors["decomposition_formula"],
                    "implementation_formula": selectors["implementation_formula"],
                    "implementation_item_formula": selectors["implementation_item_formula"],
                    "code_review_formula": selectors["code_review_formula"],
                    "review_fix_formula": selectors["review_fix_formula"],
                    "implementation_target": implementation_target,
                    "interaction_mode": "autonomous",
                    "review_mode": "agent",
                    "drain_policy": "separate",
                }
                for var_name in pr_launch:
                    self.assertIn(var_name, pr_adapter["vars"])
                for var_name in issue_launch:
                    self.assertIn(var_name, issue_adapter["vars"])

                planning = resolve_formula_from_dirs(formula_dirs, selectors["planning_formula"])
                self.assertFalse(planning["target_required"])
                self.assertEqual(
                    [step["id"] for step in planning["steps"]],
                    METHODOLOGY_STAGE_CONTRACTS["planning-base"]["steps"],
                )

                decomposition = resolve_formula_from_dirs(formula_dirs, selectors["decomposition_formula"])
                self.assertFalse(decomposition["target_required"])
                self.assertIn("decompose", [step["id"] for step in decomposition["steps"]])

                implementation = resolve_formula_from_dirs(formula_dirs, selectors["implementation_formula"])
                self.assertTrue(implementation["target_required"])
                implementation_steps = {step["id"]: step for step in implementation["steps"]}
                self.assertEqual(implementation_steps["drain-separate"]["drain"]["formula"], separate_item_formula)
                self.assertEqual(
                    implementation_steps["drain-same-session"]["drain"]["formula"],
                    selectors["implementation_item_formula"],
                )

                implementation_item = resolve_formula_from_dirs(
                    formula_dirs,
                    selectors["implementation_item_formula"],
                )
                self.assertTrue(implementation_item["target_required"])
                self.assertIn("implement-item", [step["id"] for step in implementation_item["steps"]])

                code_review_raw = load_formula_from_dirs(formula_dirs, selectors["code_review_formula"])
                code_review = resolve_formula_from_dirs(formula_dirs, selectors["code_review_formula"])
                self.assertFalse(code_review_raw["target_required"])
                self.assertEqual(code_review_raw["mode"], "report")
                for var_name in ("context_path", "subject_path", "report_path"):
                    self.assertIn(var_name, code_review["vars"])

                fix_loop = resolve_formula_from_dirs(formula_dirs, selectors["review_fix_formula"])
                self.assertFalse(fix_loop["target_required"])
                self.assertEqual(
                    fix_loop["vars"]["implementation_formula"]["default"],
                    selectors["implementation_formula"],
                )
                self.assertEqual(
                    fix_loop["vars"]["code_review_formula"]["default"],
                    selectors["code_review_formula"],
                )
                self.assertEqual(fix_loop["vars"]["implementation_target"]["default"], implementation_target)

                pr_text = effective_formula_text_from_dirs(formula_dirs, "github-pr-review")
                issue_text = effective_formula_text_from_dirs(formula_dirs, "github-issue-fix")
                self.assertIn("{{code_review_formula}}", pr_text)
                for var_name in selectors:
                    self.assertIn(f"{{{{{var_name}}}}}", issue_text)

                if toolkit != "gascity":
                    pack_root = scenario["pack_root"]
                    self.assertFalse((pack_root / "formulas" / "github-pr-review.formula.toml").exists())
                    self.assertFalse((pack_root / "formulas" / "github-issue-fix.formula.toml").exists())

    def test_superpowers_decomposition_keeps_procedure_in_drain_formula(self) -> None:
        packs_root = pathlib.Path(__file__).resolve().parents[2]
        pack_root = packs_root / "superpowers"
        build = load_formula(pack_root, "superpowers-build")
        step_by_id = {step["id"]: step for step in build["steps"]}

        self.assertIn("decompose", step_by_id)
        decompose_text = (
            pack_root / "assets" / "workflows" / "superpowers-build" / "decompose.md"
        ).read_text(encoding="utf-8")
        for fragment in (
            "Do not copy the plan checkbox steps into the implementation bead",
            "do not create implementation beads for Superpowers build",
            "actual source-code work from the original input task",
            "gc.input_convoy_id",
            "implementation convoy",
            "workflow root bead",
            "before closing",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, decompose_text)

        plan_text = (
            pack_root / "assets" / "workflows" / "superpowers-build" / "plan.md"
        ).read_text(encoding="utf-8")
        for fragment in (
            "Do not write `prepare`, `requirements`, `plan`",
            "Only `### Task N` sections are decomposed into implementation beads",
            "input task or convoy member",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, plan_text)

        plan_review_text = (
            pack_root
            / "assets"
            / "workflows"
            / "superpowers-plan-review"
            / "{target}.plan-document-review.md"
        ).read_text(encoding="utf-8")
        for fragment in (
            "Reject with `design_review.review_verdict=iterate`",
            "must not become implementation beads",
            "original input task or convoy member",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, plan_review_text)

        for formula_name in ("superpowers-development", "superpowers-development-item"):
            formula = load_formula(pack_root, formula_name)
            text = effective_formula_text_from_dirs(
                [packs_root / "gascity" / "formulas", pack_root / "formulas"],
                formula_name,
            )
            with self.subTest(formula=formula_name):
                self.assertIn("test-driven-development", text)
                self.assertIn("superpowers-task-{{issue}}", text)
                self.assertNotIn("superpowers-spec-fixes", text)
                self.assertNotIn("superpowers-quality-fixes", text)
                continuation_groups = [
                    node.get("metadata", {}).get("gc.continuation_group", "")
                    for node in formula_nodes(formula)
                    if node.get("metadata", {}).get("gc.continuation_group")
                ]
                self.assertGreaterEqual(len(continuation_groups), 5)
                self.assertTrue(
                    all(group == "superpowers-task-{{issue}}" for group in continuation_groups)
                )

    def test_superpowers_finalizer_materializes_canonical_build_summary(self) -> None:
        packs_root = pathlib.Path(__file__).resolve().parents[2]
        pack_root = packs_root / "superpowers"
        build = load_formula(pack_root, "superpowers-build")
        finalize_step = {step["id"]: step for step in build["steps"]}["finalize"]
        finalize = (
            pack_root / "assets" / "workflows" / "superpowers-build" / "finalize.md"
        ).read_text(encoding="utf-8")

        self.assertEqual(finalize_step["metadata"]["gc.run_target"], "superpowers.finisher")
        for fragment in (
            "materialize the canonical",
            "gc.build.implementation_summary_path",
            "implementation-summary.md",
            "{{artifact_root}}",
            "gc.build.implementation-summary.v1",
            "gc.implementation.summary_path",
            "source anchors",
            "gc bd update",
            "Do not create the final report",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, finalize)

    def test_superpowers_development_converts_subagent_reviews_to_fanout(self) -> None:
        packs_root = pathlib.Path(__file__).resolve().parents[2]
        pack_root = packs_root / "superpowers"
        formula_dirs = [packs_root / "gascity" / "formulas", pack_root / "formulas"]
        review = load_formula(pack_root, "superpowers-task-review")

        self.assertEqual(review["type"], "expansion")
        templates = {template["id"]: template for template in review["template"]}
        loop = templates["{target}.superpowers-task-review-loop"]
        self.assertEqual(
            [child["id"] for child in loop["children"]],
            [
                "{target}.spec-compliance-review",
                "{target}.apply-spec-compliance-findings",
                "{target}.code-quality-review",
                "{target}.apply-code-quality-findings",
            ],
        )
        self.assertEqual(
            loop["children"][0]["metadata"]["gc.run_target"],
            "superpowers.spec-reviewer",
        )
        self.assertEqual(
            loop["children"][2]["metadata"]["gc.run_target"],
            "superpowers.code-quality-reviewer",
        )
        self.assertEqual(
            loop["children"][3]["metadata"]["gc.continuation_group"],
            "superpowers-item-quality-fixes",
        )

        for formula_name, review_step_id in (
            ("superpowers-development", "task-review"),
            ("superpowers-development-item", "task-review"),
        ):
            with self.subTest(formula=formula_name):
                text = effective_formula_text_from_dirs(formula_dirs, formula_name)
                self.assertIn('expand = "superpowers-task-review"', text)
                self.assertIn(
                    'expand_vars = { implementation_target = "{{implementation_target}}" }',
                    text,
                )
                formula = load_formula(pack_root, formula_name)
                steps = {step["id"]: step for step in formula["steps"]}
                self.assertIn(review_step_id, steps)
                self.assertEqual(steps[review_step_id]["needs"], ["verify-test-passes"])
                self.assertEqual(steps["record-item-result"]["needs"], [review_step_id])

        asset_root = pack_root / "assets" / "workflows" / "superpowers-task-review"
        asset_text = "\n".join(
            path.read_text(encoding="utf-8") for path in sorted(asset_root.glob("*.md"))
        )
        for fragment in (
            "Gas City fanout lane",
            "Do not invoke provider-native subagents",
            "spec compliance",
            "code quality",
            "code_review.verdict=done|iterate",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, asset_text)

    def test_superpowers_brainstorming_expansion_preserves_stock_loops(self) -> None:
        packs_root = pathlib.Path(__file__).resolve().parents[2]
        pack_root = packs_root / "superpowers"
        formula = load_formula(pack_root, "superpowers-brainstorming")
        templates = {template["id"]: template for template in formula["template"]}

        self.assertEqual(
            [template["id"] for template in formula["template"]],
            [
                "{target}.setup-superpowers-brainstorming",
                "{target}.superpowers-design-approval-loop",
                "{target}.superpowers-written-spec-loop",
                "{target}",
            ],
        )

        design_loop = templates["{target}.superpowers-design-approval-loop"]
        self.assertEqual(design_loop["needs"], ["{target}.setup-superpowers-brainstorming"])
        self.assertEqual(design_loop["check"]["max_attempts"], 6)
        self.assertEqual(
            design_loop["check"]["check"],
            {
                "mode": "exec",
                "path": "../assets/scripts/checks/design-review-approved.sh",
                "timeout": "10m",
            },
        )
        self.assertEqual(
            [child["id"] for child in design_loop["children"]],
            ["{target}.brainstorm-design", "{target}.confirm-design-approval"],
        )
        self.assertEqual(
            design_loop["children"][1]["metadata"]["gc.continuation_group"],
            "superpowers-design-fixes",
        )

        spec_loop = templates["{target}.superpowers-written-spec-loop"]
        self.assertEqual(spec_loop["needs"], ["{target}.superpowers-design-approval-loop"])
        self.assertEqual(spec_loop["check"]["max_attempts"], 6)
        self.assertEqual(
            spec_loop["check"]["check"],
            {
                "mode": "exec",
                "path": "../assets/scripts/checks/design-review-approved.sh",
                "timeout": "10m",
            },
        )
        self.assertEqual(
            [child["id"] for child in spec_loop["children"]],
            [
                "{target}.write-requirements-spec",
                "{target}.review-written-spec",
                "{target}.apply-spec-feedback",
                "{target}.confirm-spec-approval",
            ],
        )
        self.assertEqual(
            spec_loop["children"][-1]["metadata"]["gc.continuation_group"],
            "superpowers-spec-fixes",
        )

        design_approval = (
            pack_root
            / "assets"
            / "workflows"
            / "superpowers-brainstorming"
            / "{target}.confirm-design-approval.md"
        ).read_text(encoding="utf-8")
        write_spec = (
            pack_root
            / "assets"
            / "workflows"
            / "superpowers-brainstorming"
            / "{target}.write-requirements-spec.md"
        ).read_text(encoding="utf-8")
        spec_approval = (
            pack_root
            / "assets"
            / "workflows"
            / "superpowers-brainstorming"
            / "{target}.confirm-spec-approval.md"
        ).read_text(encoding="utf-8")
        apply_spec_feedback = (
            pack_root
            / "assets"
            / "workflows"
            / "superpowers-brainstorming"
            / "{target}.apply-spec-feedback.md"
        ).read_text(encoding="utf-8")
        final_requirements = (
            pack_root
            / "assets"
            / "workflows"
            / "superpowers-brainstorming"
            / "{target}.md"
        ).read_text(encoding="utf-8")

        self.assertIn("design_review.verdict=done|iterate", design_approval)
        self.assertIn("stock `User approves design?` gate", design_approval)
        self.assertIn("Use `done` only after explicit approval", design_approval)
        self.assertIn("gc session wait", design_approval)
        self.assertIn("send exactly one mail", design_approval)
        self.assertIn("gc mail send human", design_approval)
        self.assertIn("gc.build.design_gate_mail_sent=true", design_approval)
        self.assertIn("waiting-human", design_approval)
        self.assertIn("silence", design_approval)
        self.assertIn("re-opens the design loop", design_approval)
        self.assertIn("revision summary", design_approval)
        self.assertIn("specific design sections", design_approval)
        self.assertIn('gc bd update "$CLAIMED_BEAD_ID"', design_approval)
        self.assertIn("Do not pass `--metadata` or `--set-metadata` to `gc bd close`", design_approval)
        self.assertIn("stock Superpowers checklist items 6-7", write_spec)
        self.assertIn("Spec self-review", write_spec)
        self.assertIn("stock design-doc state", write_spec)
        self.assertIn("docs/superpowers/specs/", write_spec)
        self.assertIn("On repeated attempts", write_spec)
        self.assertIn("without clobbering loop feedback", write_spec)
        self.assertIn('gc bd update "$CLAIMED_BEAD_ID"', write_spec)
        self.assertIn("Do not pass `--metadata` or `--set-metadata` to `gc bd close`", write_spec)
        self.assertIn("written spec", spec_approval)
        self.assertIn("stock `User reviews spec?` approval gate", spec_approval)
        self.assertIn("stock checklist item 8", spec_approval)
        self.assertIn("change request loops back through the written spec pass", spec_approval)
        self.assertIn("transition to downstream planning", spec_approval)
        self.assertIn("design_review.verdict=done|iterate", spec_approval)
        self.assertIn("Use `done` only after explicit approval", spec_approval)
        self.assertIn("gc session wait", spec_approval)
        self.assertIn("send exactly one mail", spec_approval)
        self.assertIn("gc mail send human", spec_approval)
        self.assertIn("gc.build.spec_gate_mail_sent=true", spec_approval)
        self.assertIn("waiting-human", spec_approval)
        self.assertIn("silence", spec_approval)
        self.assertIn("spec revision summary", spec_approval)
        self.assertIn("Do not run `../assets/scripts/checks/design-review-approved.sh`", spec_approval)
        self.assertIn("Do not use\n`gc bd update --metadata`", spec_approval)
        self.assertIn("--metadata-field gc.step_id=requirements.review-written-spec", spec_approval)
        self.assertIn("--metadata-field gc.step_id=requirements.apply-spec-feedback", spec_approval)
        self.assertIn("--metadata-field gc.scope_role=member", spec_approval)
        self.assertIn("Do not use `gc bd list --root`", spec_approval)
        self.assertIn('gc bd update "$CLAIMED_BEAD_ID"', spec_approval)
        self.assertIn('gc bd show "$CLAIMED_BEAD_ID" --json', spec_approval)
        self.assertIn("design_review.approval_mode=autonomous", spec_approval)
        self.assertIn("design_review.output_path=<approval-summary path>", spec_approval)
        self.assertIn('if type == "array" then .[0] else . end', spec_approval)
        self.assertIn('design_review.verdict == "done"', spec_approval)
        self.assertIn("Do not pass `--metadata` or `--set-metadata` to `gc bd close`", spec_approval)
        self.assertIn('gc bd update "$CLAIMED_BEAD_ID"', apply_spec_feedback)
        self.assertIn("Do not pass `--metadata` or `--set-metadata` to `gc bd close`", apply_spec_feedback)
        self.assertIn("stock brainstorming terminal state", final_requirements)
        self.assertIn("where Superpowers\nwould invoke `writing-plans`", final_requirements)
        self.assertIn("stock checklist item 9", final_requirements)
        self.assertIn("do not invoke that skill directly", final_requirements)
        self.assertIn("let the parent `superpowers-build` plan step", final_requirements)

        brainstorm_design = (
            pack_root
            / "assets"
            / "workflows"
            / "superpowers-brainstorming"
            / "{target}.brainstorm-design.md"
        ).read_text(encoding="utf-8")
        for fragment in (
            "stock Superpowers checklist items 1-5",
            "project context inspected",
            "Offer Visual Companion",
            "own message",
            "installed Visual\n  Companion guidance",
            "one clarifying question at a time",
            "two or three approaches",
            "recommended design presented in sections",
            "On repeated attempts",
            "revise that candidate in place",
            "unapproved",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, brainstorm_design)
        self.assertIn('gc bd update "$CLAIMED_BEAD_ID"', brainstorm_design)
        self.assertIn("Do not pass `--metadata` or `--set-metadata` to `gc bd close`", brainstorm_design)

        review_written_spec = (
            pack_root
            / "assets"
            / "workflows"
            / "superpowers-brainstorming"
            / "{target}.review-written-spec.md"
        ).read_text(encoding="utf-8")
        self.assertIn("stock spec reviewer subagent as a Gas City graph lane", review_written_spec)
        self.assertIn("spec-document-reviewer-prompt.md", review_written_spec)
        self.assertIn('gc bd update "$CLAIMED_BEAD_ID"', review_written_spec)
        self.assertIn("Do not pass `--metadata` or `--set-metadata` to `gc bd close`", review_written_spec)

        vendor_skill_root = pack_root / "vendor" / "superpowers" / "skills" / "brainstorming"
        installed_skill_root = pack_root / "skills" / "brainstorming"
        for relative_path in (
            "SKILL.md",
            "spec-document-reviewer-prompt.md",
            "visual-companion.md",
        ):
            with self.subTest(asset=relative_path):
                self.assertEqual(
                    (installed_skill_root / relative_path).read_text(encoding="utf-8"),
                    (vendor_skill_root / relative_path).read_text(encoding="utf-8"),
                )

        for relative_path in (
            "scripts/frame-template.html",
            "scripts/helper.js",
            "scripts/server.cjs",
            "scripts/start-server.sh",
            "scripts/stop-server.sh",
        ):
            with self.subTest(asset=relative_path):
                installed_path = installed_skill_root / relative_path
                self.assertTrue(installed_path.exists())

        for relative_path in ("scripts/start-server.sh", "scripts/stop-server.sh"):
            with self.subTest(executable=relative_path):
                self.assertTrue(os.access(installed_skill_root / relative_path, os.X_OK))

    def test_third_party_workflow_assets_guard_against_native_subagent_execution(self) -> None:
        gascity_root = pathlib.Path(__file__).resolve().parents[1]
        packs_root = gascity_root.parent
        forbidden_active_delegation = (
            "also use `{{pack_root}}/vendor/superpowers/skills/subagent-driven-development/SKILL.md`",
            "Hand `{spec_file}` to a sub-agent/task and let it implement",
            "Dispatch implementer subagent",
            "Task tool (general-purpose):",
            "{{pack_root}}/vendor",
            "{{pack_root}}/assets/scripts",
            "/SKILL.md",
            "Launch or reuse",
            "base `implement` formula",
            "read vendored files by path",
            "formula expansion is required",
            "formula already created",
        )

        for pack_name, expected in THIRD_PARTY_BUILD_PACKS.items():
            with self.subTest(pack=pack_name):
                pack_root = packs_root / pack_name
                asset_text = "\n".join(
                    path.read_text(encoding="utf-8")
                    for path in sorted((pack_root / "assets" / "workflows").glob("**/*.md"))
                )
                self.assertIn("Do not invoke provider-native subagents", asset_text)
                for phrase in forbidden_active_delegation:
                    self.assertNotIn(phrase, asset_text)

                implement_asset = (
                    pack_root / "assets" / "workflows" / expected["formula"] / "implement.md"
                ).read_text(encoding="utf-8")
                self.assertIn("{{implementation_target}}", implement_asset)
                self.assertIn("assigned", implement_asset)
                self.assertIn("implementation", implement_asset)
                self.assertIn("convoy", implement_asset)
                self.assertNotIn("expensive", implement_asset)

                review_fix_asset = (pack_root / expected["review_fix_asset"]).read_text(encoding="utf-8")
                for fragment in (
                    "{{implementation_target}}",
                    "review-fix artifact",
                    "Do not invoke provider-native subagents",
                    "graph lane is the delegation\nmechanism",
                ):
                    with self.subTest(pack=pack_name, asset=expected["review_fix_asset"], fragment=fragment):
                        self.assertIn(fragment, review_fix_asset)

                build_text = effective_formula_text_from_dirs(
                    [gascity_root / "formulas", pack_root / "formulas"],
                    expected["formula"],
                )
                for step_id, expansion_name in expected["expansions"].items():
                    with self.subTest(pack=pack_name, step=step_id):
                        self.assertIn(f'expand = "{expansion_name}"', build_text)
                        self.assertIn(f"assets/workflows/{expected['formula']}/{step_id}.md", build_text)
                self.assertIn(f'formula = "{expected["implementation_formula"]}"', build_text)
                self.assertIn(f'formula = "{expected["implementation_item_formula"]}"', build_text)

    def test_methodology_readmes_explain_modes_and_fanout_conversion(self) -> None:
        packs_root = pathlib.Path(__file__).resolve().parents[2]
        root_readme = (packs_root / "README.md").read_text(encoding="utf-8")
        gascity_readme = (packs_root / "gascity" / "README.md").read_text(encoding="utf-8")

        for fragment in (
            "Raw-framework subagents become Gas City fanouts",
            "`interaction_mode`",
            "`review_mode`",
        ):
            with self.subTest(readme="root", fragment=fragment):
                self.assertIn(fragment, root_readme)
            with self.subTest(readme="gascity", fragment=fragment):
                self.assertIn(fragment, gascity_readme)

        pack_expectations = {
            "superpowers": (
                "Superpowers task review",
                "`superpowers-task-review`",
                "spec-compliance and code-quality fanout lanes",
            ),
            "compound-engineering": (
                "Compound review fanout",
                "report-only adapter runs",
                "interactive direct builds",
            ),
            "bmad": (
                "BMAD structured steps",
                "step-file discipline",
                "fanout lanes",
            ),
            "gstack": (
                "garrytan/gstack sprint",
                "`gstack-build`",
                "Gas City fanouts",
            ),
        }
        for pack_name, fragments in pack_expectations.items():
            text = (packs_root / pack_name / "README.md").read_text(encoding="utf-8")
            for fragment in fragments:
                with self.subTest(pack=pack_name, fragment=fragment):
                    self.assertIn(fragment, text)

    def test_build_methodology_assets_do_not_prompt_formula_launch_or_path_skills(self) -> None:
        gascity_root = pathlib.Path(__file__).resolve().parents[1]
        packs_root = gascity_root.parent
        workflow_roots = [
            gascity_root / "assets" / "workflows" / name
            for name in (
                "build-base",
                "build-basic",
                "github-issue-fix-base",
                "implement",
                "same-session-implement",
            )
        ]
        workflow_roots.extend(
            packs_root / pack_name / "assets" / "workflows"
            for pack_name in THIRD_PARTY_BUILD_PACKS
        )
        agent_roots = [
            packs_root / pack_name / "agents"
            for pack_name in THIRD_PARTY_BUILD_PACKS
        ]
        forbidden_fragments = (
            "{{pack_root}}/vendor",
            "/SKILL.md",
            "Launch or reuse",
            "launch or reuse",
            "base `implement` formula",
            "run implement on",
            "run implement until",
            "run the public\ngap-analysis formula",
            "run the generic review workflow",
            "This expansion formula",
            "The expansion formula",
            "formula owns",
            "formula already created",
            "formula expansion is required",
            "formula's child steps",
        )

        paths: list[pathlib.Path] = []
        for root in (*workflow_roots, *agent_roots):
            paths.extend(sorted(root.glob("**/*.md")))

        for path in paths:
            text = path.read_text(encoding="utf-8")
            for fragment in forbidden_fragments:
                with self.subTest(path=path.relative_to(packs_root), fragment=fragment):
                    self.assertNotIn(fragment, text)

    def test_targeted_formulas_consume_graphv2_input_convoy(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        targeted_formulas = {
            "design-review",
            "do-work",
            "do-work-item",
            "fix-convoy",
            "implement",
            "same-session-implement",
        }

        for name in sorted(targeted_formulas):
            with self.subTest(formula=name):
                data = tomllib.loads((root / "formulas" / f"{name}.formula.toml").read_text(encoding="utf-8"))
                self.assertTrue(data.get("target_required"), f"{name} should reject targetless launches")
                self.assertIn("{{convoy_id}}", effective_formula_text(root, name))

    def test_graphv2_formula_text_avoids_legacy_source_workflow_root_key(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]

        for name in FORMULAS:
            with self.subTest(formula=name):
                self.assertNotIn("gc.source_bead_id", effective_formula_text(root, name))

    def test_formula_node_descriptions_delegate_to_shadowable_assets(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        for formula_path in sorted((root / "formulas").glob("*.formula.toml")):
            formula = formula_path.name.removesuffix(".formula.toml")
            data = tomllib.loads(formula_path.read_text(encoding="utf-8"))
            for node in formula_nodes(data):
                with self.subTest(formula=formula, node=node["id"]):
                    self.assertNotIn("description", node)
                    description_file = node.get("description_file")
                    self.assertEqual(
                        description_file,
                        f"../assets/workflows/{formula}/{node['id']}.md",
                    )
                    self.assertTrue((formula_path.parent / description_file).resolve().is_file())

    def test_implement_formula_uses_core_drain_steps(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        data = tomllib.loads((root / "formulas" / "implement.formula.toml").read_text(encoding="utf-8"))

        self.assertNotIn("infra_target", data["vars"])
        self.assertNotIn("hard_target", data["vars"])
        self.assertNotIn("worker_target", data["vars"])
        self.assertEqual(data["vars"]["implementation_target"]["default"], "gc.implementation-worker")
        self.assertEqual(data["sling_container_mode"], "source")

        step_ids = [step["id"] for step in data["steps"]]
        self.assertEqual(
            step_ids,
            ["prepare", "drain-separate", "drain-same-session", "wait-for-drain", "summarize", "publish"],
        )

        separate = data["steps"][1]
        same = data["steps"][2]
        self.assertEqual(data["steps"][0]["metadata"]["gc.run_target"], "gc.run-operator")
        self.assertEqual(separate["metadata"]["gc.run_target"], "{{implementation_target}}")
        self.assertEqual(separate["condition"], "{{drain_policy}} == separate")
        self.assertEqual(separate["drain"]["context"], "separate")
        self.assertEqual(separate["drain"]["formula"], "do-work")
        self.assertEqual(separate["drain"]["member_access"], "exclusive")
        self.assertEqual(same["metadata"]["gc.run_target"], "{{implementation_target}}")
        self.assertEqual(same["condition"], "{{drain_policy}} == same-session")
        self.assertEqual(same["drain"]["context"], "shared")
        self.assertEqual(same["drain"]["formula"], "do-work-item")
        self.assertEqual(same["drain"]["member_access"], "exclusive")
        self.assertTrue(same["drain"]["item"]["single_lane"])
        self.assertEqual(same["drain"]["on_item_failure"], "skip_remaining")
        self.assertEqual(data["steps"][3]["metadata"]["gc.run_target"], "gc.run-operator")
        self.assertEqual(data["steps"][4]["metadata"]["gc.run_target"], "gc.run-operator")
        self.assertEqual(data["steps"][5]["metadata"]["gc.run_target"], "gc.publisher")
        self.assertEqual(data["steps"][5]["needs"], ["summarize"])
        summarize = node_description(root, data["steps"][4])
        self.assertIn("gc.implementation.summary_path", summarize)
        wait = node_description(root, data["steps"][3])
        for fragment in (
            "Wait only on the core drain control bead",
            "gc.drain_manifest.v1",
            "Do not wait for or inspect downstream steps",
            "summarize, workflow-finalize, or root workflow closure",
            "cannot progress\nuntil this bead closes",
            "close only this wait step",
        ):
            with self.subTest(step="wait-for-drain", fragment=fragment):
                self.assertIn(fragment, wait)
        publish = node_description(root, data["steps"][5])
        for fragment in (
            "push {{push}}",
            "open_pr {{open_pr}}",
            "summary_path {{summary_path}}",
            "publish",
        ):
            with self.subTest(step="publish", fragment=fragment):
                self.assertIn(fragment, publish)

        helper = tomllib.loads((root / "formulas" / "same-session-implement.formula.toml").read_text(encoding="utf-8"))
        self.assertEqual(helper["vars"]["implementation_target"]["default"], "gc.implementation-worker")
        self.assertEqual(helper["steps"][0]["metadata"]["gc.run_target"], "{{implementation_target}}")
        self.assertEqual(helper["steps"][0]["drain"]["formula"], "do-work-item")
        self.assertEqual(helper["steps"][0]["drain"]["member_access"], "exclusive")

    def test_implement_prepare_is_validation_only(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        data = tomllib.loads((root / "formulas" / "implement.formula.toml").read_text(encoding="utf-8"))
        prepare = next(step for step in data["steps"] if step["id"] == "prepare")

        for fragment in (
            "validation only",
            "Do not edit source files in the launcher checkout",
            "Do not create, modify, or commit source code",
            "Do not run implementation or test-fix loops",
            "CLAIMED_BEAD_ID",
            "gc.root_bead_id",
            "gc.input_convoy_id",
            "validate that input bead is a convoy",
            "do not search repo, plan, report, artifact, session-log, or runtime files",
            "hard-fail if metadata is missing",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, node_description(root, prepare))

    def test_item_implementation_formulas_route_role_agents(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]

        do_work = tomllib.loads((root / "formulas" / "do-work.formula.toml").read_text(encoding="utf-8"))
        self.assertEqual(do_work["extends"], ["implementation-base"])
        self.assertNotIn("infra_target", do_work["vars"])
        self.assertNotIn("hard_target", do_work["vars"])
        self.assertEqual(do_work["vars"]["implementation_target"]["default"], "gc.implementation-worker")
        self.assertEqual(do_work["steps"][0]["metadata"]["gc.run_target"], "gc.run-operator")
        self.assertEqual(do_work["steps"][1]["metadata"]["gc.run_target"], "{{implementation_target}}")
        self.assertEqual(do_work["steps"][2]["metadata"]["gc.run_target"], "gc.run-operator")

        do_work_item = tomllib.loads((root / "formulas" / "do-work-item.formula.toml").read_text(encoding="utf-8"))
        self.assertEqual(do_work_item["extends"], ["implementation-item-base"])
        self.assertNotIn("infra_target", do_work_item["vars"])
        self.assertNotIn("hard_target", do_work_item["vars"])
        self.assertEqual(do_work_item["vars"]["implementation_target"]["default"], "gc.implementation-worker")
        self.assertEqual(do_work_item["steps"][0]["metadata"]["gc.run_target"], "{{implementation_target}}")

    def test_do_work_formula_requires_persisted_item_worktree(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        do_work = tomllib.loads((root / "formulas" / "do-work.formula.toml").read_text(encoding="utf-8"))
        steps = {step["id"]: step for step in do_work["steps"]}

        prepare = node_description(root, steps["prepare-worktree"])
        for fragment in (
            "current step bead metadata",
            "gc.root_bead_id",
            "gc.input_convoy_id",
            "gc.synthetic_kind",
            "gc.drain_member_id",
            "do not use the synthetic drain-unit convoy id as `<source-anchor-id>`",
            "never persist `work_dir` on the synthetic drain-unit convoy",
            "hard-fail if the selected source anchor id equals the synthetic input convoy id",
            "worktrees/<source-anchor-id>",
            "git worktree add",
            "gc bd update <source-anchor-id> --set-metadata work_dir=",
            "Do not edit source files in the launcher checkout",
            "make -n worktree-deps",
            "make worktree-deps",
            "worktree-deps: exit <code>",
            "`gc.outcome=fail`, `gc.failure_class=hard`, and a `gc.failure_reason`",
            "sleep 30; make worktree-deps; DEPS_RC=$?",
            "Makefile at all (`make -n` exits non-zero either way), is not a failure",
        ):
            with self.subTest(step="prepare-worktree", fragment=fragment):
                self.assertIn(fragment, prepare)

        implement = node_description(root, steps["implement"])
        for fragment in (
            "Read `work_dir` from the source anchor",
            "never read `work_dir` from the synthetic drain-unit convoy",
            "Do not infer the source anchor from dependency ids",
            "`gc.work_dir` is the launcher rig root, not the implementation worktree",
            "if the JSON output is a one-element list, unwrap the",
            "verify `pwd -P` equals",
            "cd \"$WORKTREE\"",
            "fail this step before editing",
            "Do not edit files in the launcher checkout",
            "Leave the source anchor open",
        ):
            with self.subTest(step="implement", fragment=fragment):
                self.assertIn(fragment, implement)

        close_source = node_description(root, steps["close-source-anchor"])
        for fragment in (
            "Read `work_dir` from the source anchor",
            "close only `<source-anchor-id>`",
            "handle both an object and a",
            "`gc.work_dir` is the launcher rig",
            "does not contain the recorded implementation commit",
            "the city's managed worktree root, not just the",
            "gc bd show <source-anchor-id> --json",
            "status=closed",
            "gc.outcome=pass",
            "if either check fails",
            "anchor before closing this step",
            "Do not close this step with pass while the source anchor remains open",
        ):
            with self.subTest(step="close-source-anchor", fragment=fragment):
                self.assertIn(fragment, close_source)

    def test_close_source_anchor_preserves_evidence_before_reap(self) -> None:
        """Regression coverage for the four durability invariants required
        when preserving implementation evidence before the worktree reaper
        can remove `work_dir` (gcas-bnygo8)."""
        root = pathlib.Path(__file__).resolve().parents[1]
        do_work = tomllib.loads((root / "formulas" / "do-work.formula.toml").read_text(encoding="utf-8"))
        steps = {step["id"]: step for step in do_work["steps"]}
        close_source = node_description(root, steps["close-source-anchor"])

        # (a) copy happens before the source anchor closes.
        copy_pos = close_source.index("Before closing the source anchor, copy any implementation evidence")
        close_pos = close_source.index("On success, close only `<source-anchor-id>`")
        self.assertLess(copy_pos, close_pos)

        # (b) the destination is validated as durable — outside every
        # city-managed worktree, not only the current source anchor's
        # `work_dir` — and the check applies to both the `{{summary_path}}`
        # candidate and the `{{artifact_root}}` fallback.
        for fragment in (
            "Canonicalize the resolved candidate",
            "$GC_CITY/.gc/worktrees/",
            "Apply this same check to the",
            "{{artifact_root}}` fallback itself",
            "fail this step with a configuration error",
        ):
            with self.subTest(invariant="durable-destination", fragment=fragment):
                self.assertIn(fragment, close_source)

        # (c) the primary metadata key is always repointed after a copy.
        self.assertIn(
            'gc bd update <root-bead-id> --set-metadata "gc.implementation.summary_path=<destination>"',
            close_source,
        )

        # (d) the secondary key is repointed only when it also pointed at
        # the worktree-local path.
        self.assertIn(
            "repoint `gc.build.implementation_summary_path` too if it also pointed\n  at the worktree-local path",
            close_source,
        )

    def test_wrapper_formulas_route_role_agents(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]

        issue_fix = resolve_formula(root, "github-issue-fix")
        self.assertNotIn("infra_target", issue_fix["vars"])
        self.assertNotIn("hard_target", issue_fix["vars"])
        route_by_step = {step["id"]: step["metadata"]["gc.run_target"] for step in issue_fix["steps"]}
        self.assertEqual(route_by_step["snapshot"], "gc.run-operator")
        self.assertEqual(route_by_step["triage"], "gc.issue-triager")
        self.assertEqual(route_by_step["triage-gate"], "gc.run-operator")
        self.assertEqual(route_by_step["resume-or-create-run"], "gc.run-operator")
        self.assertEqual(route_by_step["update-status-started"], "gc.run-operator")
        self.assertEqual(route_by_step["generate-requirements"], "gc.requirements-planner")
        self.assertEqual(route_by_step["implementation-plan"], "gc.design-author")
        self.assertEqual(route_by_step["design-review"], "gc.review-synthesizer")
        self.assertEqual(route_by_step["create-beads"], "gc.task-decomposer")
        self.assertEqual(route_by_step["build"], "gc.run-operator")
        self.assertEqual(route_by_step["publish-pr"], "gc.publisher")
        self.assertEqual(route_by_step["finalize"], "gc.run-operator")

        design_review = load_formula(root, "github-issue-fix-design-review-work")
        self.assertEqual(set(design_review.get("vars", {})), {"mode"})
        design_review_text = effective_formula_text(root, "github-issue-fix-design-review-work")
        for target in (
            "gc.run-operator",
            "gc.design-implementation-reviewer",
            "gc.design-test-risk-reviewer",
            "gc.review-synthesizer",
        ):
            with self.subTest(formula="github-issue-fix-design-review-work", target=target):
                self.assertIn(f'"gc.run_target" = "{target}"', design_review_text)
        self.assertNotIn("reviewer_one_target", design_review_text)
        self.assertNotIn("reviewer_two_target", design_review_text)
        self.assertNotIn("synthesizer_target", design_review_text)

    def test_base_formulas_do_not_ship_private_workflow_language(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]

        self.assertFalse((root / "formulas" / "release.formula.toml").exists())
        for path in sorted((root / "formulas").glob("*.formula.toml")):
            raw_text = path.read_text(encoding="utf-8")
            text = raw_text.lower()
            with self.subTest(formula=path.name):
                self.assertNotIn("homebrew", text)
                self.assertNotIn("goreleaser", text)
                self.assertNotIn("gastownhall/gascity", text)
                self.assertNotIn("bugflow", text)
                self.assertNotIn("Ralph", raw_text)
                self.assertNotIn(".ralph", text)

    def test_report_formulas_are_targetless_and_report_only(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        for name in ("gap-analysis", "review"):
            data = tomllib.loads((root / "formulas" / f"{name}.formula.toml").read_text(encoding="utf-8"))
            self.assertEqual(data["mode"], "report")
            self.assertFalse(data["target_required"])
            self.assertEqual([step["id"] for step in data["steps"]], ["validate-context", "write-report"])

    def test_github_adapter_formulas_are_targetless_url_adapters(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        expected = {
            "github-issue-triage": ("github_issue_url", {"artifact_root", "post_mode", "triage_rubric_path"}),
            "github-pr-review": (
                "github_pr_url",
                {
                    "artifact_root",
                    "code_review_formula",
                    "context_path",
                    "interaction_mode",
                    "review_mode",
                    "post_mode",
                },
            ),
            "github-issue-fix": (
                "github_issue_url",
                {
                    "artifact_root",
                    "code_review_formula",
                    "decomposition_formula",
                    "mode",
                    "interaction_mode",
                    "review_mode",
                    "implementation_formula",
                    "implementation_item_formula",
                    "pr_mode",
                    "planning_formula",
                    "drain_policy",
                    "implementation_target",
                    "review_fix_formula",
                },
            ),
        }
        for name, (url_var, optional_vars) in expected.items():
            with self.subTest(name=name):
                data = resolve_formula(root, name)
                self.assertEqual(data["requires"]["formula_compiler"], ">=2.0.0")
                self.assertFalse(data["target_required"])
                self.assertTrue(data["vars"][url_var]["required"])
                self.assertEqual(set(data["vars"]) - {url_var}, optional_vars)
                text = effective_formula_text(root, name)
                self.assertIn("{{pack_root}}/assets/scripts/github_api.py", text)
                self.assertNotIn("{{pack_root}}" + "/scripts/", text)

    def test_github_adapter_formulas_define_source_bead_contract(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        expected = {
            "github-issue-triage": ("issue", "gc.github.body_hash"),
            "github-issue-fix": ("issue", "gc.github.body_hash"),
            "github-pr-review": ("pull", "gc.github.head_sha"),
        }
        required_common = {
            "gc bd list --metadata-field gc.kind=github_source",
            "gc bd create",
            "gc bd update",
            "--external-ref",
            "gc.github.kind",
            "gc.github.repo",
            "gc.github.number",
            "gc.github.url",
            "gc.github.snapshot_path",
            "Do not route the source bead",
        }

        for name, (github_kind, idempotency_key) in expected.items():
            with self.subTest(name=name):
                text = effective_formula_text(root, name)
                for fragment in required_common:
                    self.assertIn(fragment, text)
                self.assertIn(f"gc.github.kind={github_kind}", text)
                self.assertIn(idempotency_key, text)

    def test_github_adapter_formulas_define_artifact_root_semantics(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        for name in ("github-issue-triage", "github-issue-fix", "github-pr-review"):
            with self.subTest(name=name):
                text = effective_formula_text(root, name)
                self.assertIn("{{pack_root}}/assets/scripts/artifacts.py root", text)
                self.assertIn("{{pack_root}}/assets/scripts/artifacts.py path", text)
                self.assertIn("artifact-root-relative", text)
                self.assertIn("not filesystem-root absolute", text)
                self.assertIn("gc.github.snapshot_path=<absolute source.json path>", text)

    def test_github_pr_review_delegates_with_explicit_review_artifacts(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        data = resolve_formula(root, "github-pr-review")
        text = effective_formula_text(root, "github-pr-review")
        reuse_current = node_description(root, next(step for step in data["steps"] if step["id"] == "reuse-current-head"))
        run_review = node_description(root, next(step for step in data["steps"] if step["id"] == "run-review"))
        render_comment = node_description(root, next(step for step in data["steps"] if step["id"] == "render-comment"))

        for fragment in (
            "gc.github.review_dir=<absolute review directory>",
            "gc.github.review_subject_path",
            "gc.github.review_report_path",
            "gc.github.comment_path",
            "gc.github.review_outcome",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, text)
        for fragment in (
            "gc.github.reused_current_output=true",
            "gc.github.reused_current_output=false",
            "gc.github.review_report_path",
            "gc.github.comment_path",
        ):
            with self.subTest(step="reuse-current-head", fragment=fragment):
                self.assertIn(fragment, reuse_current)
        for fragment in (
            "SUBJECT_PATH=<gc.github.review_dir>/subject.md",
            "REPORT_PATH=<gc.github.review_dir>/review-report.md",
            "gc sling gc.run-operator {{code_review_formula}} --formula",
            "--var subject_path=\"$SUBJECT_PATH\"",
            "--var report_path=\"$REPORT_PATH\"",
            "review-outcome \"$REPORT_PATH\"",
            "gc.github.reused_current_output=true",
            "do not\nlaunch the generic `review` formula",
            "leave the reused\nartifacts untouched",
        ):
            with self.subTest(step="run-review", fragment=fragment):
                self.assertIn(fragment, run_review)
        for fragment in (
            "<gc.github.review_dir>/comment.md",
            "gc.github.reused_current_output=true",
            "do not\nrewrite the rendered comment",
            "real no-op path",
        ):
            with self.subTest(step="render-comment", fragment=fragment):
                self.assertIn(fragment, render_comment)

    def test_github_issue_fix_uses_implementation_plan_artifact_contract(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        text = effective_formula_text(root, "github-issue-fix")

        self.assertIn("implementation-plan.md", text)
        self.assertIn("implementation_plan_file", text)
        self.assertIn("create beads", text.lower())
        self.assertNotIn("design_file", text)

    def test_github_issue_fix_run_setup_publishes_plan_artifact_metadata(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        data = resolve_formula(root, "github-issue-fix")
        steps = {step["id"]: step for step in data["steps"]}

        setup = node_description(root, steps["resume-or-create-run"])
        requirements = node_description(root, steps["generate-requirements"])
        implementation_plan = node_description(root, steps["implementation-plan"])
        create_beads = node_description(root, steps["create-beads"])
        publish_pr = node_description(root, steps["publish-pr"])
        requirements_normalized = " ".join(requirements.split())
        implementation_plan_normalized = " ".join(implementation_plan.split())

        for fragment in (
            "gc bd update <root-bead-id>",
            "gc.github.run_dir",
            "gc.github.requirements_path",
            "gc.github.implementation_plan_path",
            "gc.github.design_path",
            "absolute path",
        ):
            with self.subTest(step="resume-or-create-run", fragment=fragment):
                self.assertIn(fragment, setup)
        for fragment in (
            "gc.github.requirements_path",
            "different path",
        ):
            with self.subTest(step="generate-requirements", fragment=fragment):
                self.assertIn(fragment, requirements_normalized)
        self.assertIn("Do not choose or invent", requirements)
        for fragment in (
            "gc.github.implementation_plan_path",
            "different path",
        ):
            with self.subTest(step="implementation-plan", fragment=fragment):
                self.assertIn(fragment, implementation_plan_normalized)
        self.assertIn("Do not choose or invent", implementation_plan)
        for step_name, text in (
            ("resume-or-create-run", setup),
            ("implementation-plan", implementation_plan),
            ("create-beads", create_beads),
            ("publish-pr", publish_pr),
        ):
            for fragment in (
                "passive wait + mail",
                "gc session wait",
                "gc mail send human",
                "mail_sent=true",
                "silence",
            ):
                with self.subTest(step=step_name, fragment=fragment):
                    self.assertIn(fragment, text)

    def test_github_issue_fix_reviews_implementation_plan_without_design_alias_step(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        data = resolve_formula(root, "github-issue-fix")
        steps = {step["id"]: step for step in data["steps"]}
        step_ids = [step["id"] for step in data["steps"]]

        self.assertNotIn("design", steps)
        self.assertLess(step_ids.index("implementation-plan"), step_ids.index("design-review"))
        self.assertEqual(steps["design-review"]["needs"], ["implementation-plan"])
        self.assertFalse((root / "assets" / "workflows" / "github-issue-fix-base" / "design.md").exists())

    def test_layered_github_issue_overrides_preserve_catalog_and_resolve(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            override_dir = pathlib.Path(tmp)
            (override_dir / "github-issue-fix.formula.toml").write_text(
                """
formula = "github-issue-fix"
extends = ["github-issue-fix-base"]
version = 1
contract = "graph.v2"
target_required = false

[catalog]
name = "github-issue-fix"
description = "Fix a GitHub issue with a local advanced design-review override."

[[steps]]
id = "design-review"
title = "Run local advanced design review"
needs = ["implementation-plan"]
metadata = { "gc.run_target" = "gc.review-synthesizer" }
description = "Override sink that preserves the base issue-fix protocol."
""".lstrip(),
                encoding="utf-8",
            )
            (override_dir / "github-issue-triage.formula.toml").write_text(
                """
formula = "github-issue-triage"
extends = ["github-issue-triage-base"]
version = 1
contract = "graph.v2"
target_required = false

[catalog]
name = "github-issue-triage"
description = "Triage a GitHub issue with a local triage-work override."

[[steps]]
id = "write-triage-report"
title = "Run local issue triage"
needs = ["reuse-current-body-hash"]
metadata = { "gc.run_target" = "gc.issue-triager" }
description = "Override sink that writes the base triage report contract."
""".lstrip(),
                encoding="utf-8",
            )

            layered_dirs = [root / "formulas", override_dir]
            issue_fix = resolve_formula_from_dirs(layered_dirs, "github-issue-fix")
            issue_triage = resolve_formula_from_dirs(layered_dirs, "github-issue-triage")

            self.assertEqual(load_formula_from_dirs(layered_dirs, "github-issue-fix")["catalog"]["name"], "github-issue-fix")
            self.assertEqual(
                load_formula_from_dirs(layered_dirs, "github-issue-triage")["catalog"]["name"],
                "github-issue-triage",
            )
            self.assertEqual(
                next(step for step in issue_fix["steps"] if step["id"] == "design-review")["needs"],
                ["implementation-plan"],
            )
            for data in (issue_fix, issue_triage):
                step_ids = {step["id"] for step in data["steps"]}
                for step in data["steps"]:
                    for need in step.get("needs", []):
                        with self.subTest(formula=data["formula"], step=step["id"], need=need):
                            self.assertIn(need, step_ids)

    def test_github_issue_triage_formula_requires_human_readable_analysis(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        text = effective_formula_text(root, "github-issue-triage")
        self.assertIn("human-readable analysis body", text)
        self.assertIn("## Summary", text)
        self.assertIn("## Evidence", text)
        self.assertIn("## Recommendation", text)
        self.assertIn("render-triage-comment", text)

    def test_github_issue_triage_uses_workflow_metadata_as_context_index(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        text = effective_formula_text(root, "github-issue-triage")

        required_fragments = {
            "workflow root metadata",
            "gc.root_bead_id",
            "gc.github.source_bead_id",
            "gc.github.triage_dir",
            "gc bd show <root-bead-id> --json",
            "gc bd update <root-bead-id>",
            "Read `gc.github.snapshot_path`",
            "Do not write a separate triage context file",
        }
        for fragment in required_fragments:
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, text)
        self.assertNotIn("triage-context.json", text)

    def test_github_issue_triage_reuse_path_noops_downstream_steps(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        data = resolve_formula(root, "github-issue-triage")
        reuse_current = node_description(root, next(step for step in data["steps"] if step["id"] == "reuse-current-body-hash"))
        write_report = node_description(root, next(step for step in data["steps"] if step["id"] == "write-triage-report"))
        render_comment = node_description(root, next(step for step in data["steps"] if step["id"] == "render-comment"))

        for fragment in (
            "gc.github.reused_current_output=true",
            "gc.github.reused_current_output=false",
            "gc.github.triage_report_path",
            "gc.github.comment_path",
        ):
            with self.subTest(step="reuse-current-body-hash", fragment=fragment):
                self.assertIn(fragment, reuse_current)
        for fragment in (
            "gc.github.reused_current_output=true",
            "do not\n  investigate or rewrite `triage-report.md`",
            "leave the reused artifacts\n  untouched",
        ):
            with self.subTest(step="write-triage-report", fragment=fragment):
                self.assertIn(fragment, write_report)
        for fragment in (
            "gc.github.reused_current_output=true",
            "do not rewrite the rendered comment",
            "real no-op path",
        ):
            with self.subTest(step="render-comment", fragment=fragment):
                self.assertIn(fragment, render_comment)

    def test_github_issue_triage_snapshot_creates_triage_directory(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        data = resolve_formula(root, "github-issue-triage")
        snapshot = node_description(root, next(step for step in data["steps"] if step["id"] == "snapshot"))

        self.assertIn(
            '--relative "/github/issues/<owner>/<repo>/<number>/triage/<body-hash>/" --directory --mkdir-parents',
            snapshot,
        )

    def test_github_issue_triage_supports_rubric_override_without_protocol_override(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        data = resolve_formula(root, "github-issue-triage")
        text = effective_formula_text(root, "github-issue-triage")

        self.assertIn("triage_rubric_path", data["vars"])
        self.assertEqual(data["vars"]["triage_rubric_path"]["default"], "")
        self.assertIn("{{triage_rubric_path}}", text)
        self.assertIn("Optional rubric/prompt override path", text)
        self.assertIn("report behavior, not the metadata protocol", text)
        self.assertIn("must not override", text)
        self.assertIn("gc.github-issue-triage-report.v1", text)

    def test_github_issue_triage_human_gate_uses_runtime_metadata_in_step_body(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        data = resolve_formula(root, "github-issue-triage")

        gate = next(step for step in data["steps"] if step["id"] == "human-gate-sensitive-output")
        self.assertNotIn("condition", gate)
        self.assertIn("gc.github.triage_priority", node_description(root, gate))
        self.assertIn("no-op gate", node_description(root, gate))
        self.assertIn("gc.github.public_comment_gate", node_description(root, gate))

    def test_github_public_comment_post_steps_enforce_gate_contract(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        pr_review = resolve_formula(root, "github-pr-review")
        issue_triage = resolve_formula(root, "github-issue-triage")

        pr_gate = next(step for step in pr_review["steps"] if step["id"] == "human-gate-comment")
        self.assertNotIn("condition", pr_gate)
        issue_gate = next(step for step in issue_triage["steps"] if step["id"] == "human-gate-sensitive-output")

        checks = (
            ("github-pr-review gate", node_description(root, pr_gate)),
            (
                "github-pr-review post",
                node_description(root, next(step for step in pr_review["steps"] if step["id"] == "post-comment")),
            ),
            (
                "github-issue-triage gate",
                node_description(root, issue_gate),
            ),
            (
                "github-issue-triage post",
                node_description(root, next(step for step in issue_triage["steps"] if step["id"] == "post-comment")),
            ),
        )
        for label, text in checks:
            for fragment in (
                "gc.github.public_comment_gate",
                "approved",
                "not_required",
                "rejected",
                "revision_requested",
            ):
                with self.subTest(label=label, fragment=fragment):
                    self.assertIn(fragment, text)

        for label, text in (
            ("github-pr-review gate", node_description(root, pr_gate)),
            ("github-issue-triage gate", node_description(root, issue_gate)),
        ):
            for fragment in (
                "passive wait + mail",
                "gc session wait",
                "gc mail send human",
                "mail_sent=true",
                "silence",
            ):
                with self.subTest(label=label, fragment=fragment):
                    self.assertIn(fragment, text)

    def test_all_declared_formula_vars_are_rendered_into_graph_text(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        for path in sorted((root / "formulas").glob("*.formula.toml")):
            data = tomllib.loads(path.read_text(encoding="utf-8"))
            text = effective_formula_text(root, path.name.removesuffix(".formula.toml"))
            for var_name in data.get("vars", {}):
                with self.subTest(formula=path.name, var=var_name):
                    if data.get("type") == "expansion":
                        self.assertTrue(
                            f"{{{{{var_name}}}}}" in text or f"{{{var_name}}}" in text,
                            f"{path.name} must render {var_name} as a runtime or expansion variable",
                        )
                    else:
                        self.assertIn(f"{{{{{var_name}}}}}", text)

    def test_check_scripts_are_executable_and_portable(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        scripts = sorted((root / "assets" / "scripts" / "checks").glob("*.sh"))

        self.assertEqual(
            [script.name for script in scripts],
            [
                "build-artifact-valid.sh",
                "design-review-approved.sh",
                "gap-analysis-approved.sh",
                "handoff-commit-ancestor.sh",
                "implementation-handoff-valid.sh",
                "implementation-review-approved.sh",
                "pr-ci-green.sh",
                "preflight-evidence-valid.sh",
            ],
        )
        for script in scripts:
            text = script.read_text(encoding="utf-8")
            self.assertTrue(os.access(script, os.X_OK), f"{script} must be executable")
            self.assertNotIn("/data/projects", text)
            self.assertNotIn("gascity-packs-worktrees", text)

    # gc-0dbwj9: operators guessed the validator's entrypoint
    # (validate_artifact_text) and its schema ids (plan-review for
    # gc.build.plan_review.v1). Every step that validates states the exact
    # command line and its schema id; the file-to-id table lives once.
    VALIDATOR_RESOLVER = (
        "uv run --with pyyaml python3 \"$(gc formula list --json | python3 -c 'import json,os,sys; "
        "c=[os.path.join(os.path.dirname(p),\"assets/scripts/validate_build_artifact.py\") "
        "for p in json.load(sys.stdin)[\"search_paths\"]]; print([p for p in c if os.path.isfile(p)][-1])')\""
    )
    INPUT_VALIDATING_STEPS = (
        "build-from-review-base/finalize.md",
        "build-base/finalize.md",
        "build-basic/finalize.md",
        "build-from-review-base/prepare-review.md",
        "build-from-convoy-base/prepare-review.md",
        "build-from-plan-base/prepare-decompose.md",
        "build-from-decompose-base/prepare-decompose.md",
        "build-from-plan-base/prepare-plan.md",
    )

    def test_every_validating_step_states_the_exact_validator_cli_and_schema_id(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        schema_ids = set()
        for path in sorted((root / "schemas" / "build").glob("*.yaml")):
            (schema_id,) = re.findall(r"^schema_id: (\S+)$", path.read_text(encoding="utf-8"), re.MULTILINE)
            schema_ids.add(schema_id)
        self.assertEqual(len(schema_ids), 8)

        table = (root / "assets" / "workflows" / "artifact-validation.md").read_text(encoding="utf-8")
        tabled = set(re.findall(r"\| `(gc\.build\.[a-z_-]+\.v\d+)` \|", table))
        self.assertEqual(tabled, schema_ids, "artifact-validation.md must table every schema file, and only those")
        self.assertIn(f"{self.VALIDATOR_RESOLVER} --schema <schema id from the table> --path <artifact file>", table)
        self.assertIn("there is no\n`validate_artifact_text` command", table)
        self.assertIn("`plan-review.md`\ncarries `gc.build.plan_review.v1`", table)
        self.assertIn(MANUAL_BUILD_ARTIFACT_CHECK_COMMAND, table)

        # Producers: the shared paragraph names the step's own schema id and
        # the one command line, and points at the table.
        paragraphs = 0
        for path in sorted((root / "assets" / "workflows").rglob("*.md")):
            text = path.read_text(encoding="utf-8")
            lines = [line for line in text.splitlines() if line.startswith("Artifact validation:")]
            if not lines:
                continue
            paragraphs += 1
            (line,) = lines
            with self.subTest(asset=str(path.relative_to(root))):
                (schema,) = re.findall(r"against schema `([^`]+)`", line)
                self.assertIn(schema, schema_ids)
                self.assertIn(f"The schema id of this artifact is `{schema}` (never the file name)", line)
                self.assertIn(f"`{self.VALIDATOR_RESOLVER} --schema {schema} --path <artifact file>`", line)
                self.assertIn("`assets/workflows/artifact-validation.md`", line)
        self.assertEqual(paragraphs, 33)

        # Consumers: finalize and the prepare-* gates read several artifacts,
        # so they carry the table itself, identical everywhere.
        blocks = set()
        for relative in self.INPUT_VALIDATING_STEPS:
            text = (root / "assets" / "workflows" / relative).read_text(encoding="utf-8")
            with self.subTest(asset=relative):
                start = text.index("Validating inputs:")
                end = text.index("which goes into the stop record verbatim.\n", start)
                block = text[start:end]
                for schema in schema_ids:
                    self.assertIn(f"`{schema}`", block)
                self.assertIn(f"{self.VALIDATOR_RESOLVER} --schema <id from the table> --path <artifact file>", block)
                blocks.add(block)
        self.assertEqual(len(blocks), 1, "the consumer table drifted between steps")

    def test_finalize_shows_both_coverage_forms_and_runs_the_gate_before_closing(self) -> None:
        # gc-d09g6 (b), gc-u7am1s: the final-report prompt showed the YAML
        # coverage block but not the Markdown table the validator pairs with
        # it; operators headed the table "Requirement" and the report failed
        # with "markdown coverage matrix is missing", two retries in a day.
        root = pathlib.Path(__file__).resolve().parents[1]
        for relative in (
            "build-from-review-base/finalize.md",
            "build-base/finalize.md",
            "build-basic/finalize.md",
        ):
            text = (root / "assets" / "workflows" / relative).read_text(encoding="utf-8")
            with self.subTest(asset=relative):
                self.assertIn("coverage:", text)
                self.assertTrue("| id | status |" in text or "| ID | Status |" in text, relative)
                self.assertIn("MUST MATCH", text)
                self.assertIn("markdown coverage matrix is missing", text)
                self.assertIn("`Requirement`", text)
                self.assertLess(text.index(MANUAL_BUILD_ARTIFACT_CHECK_COMMAND), text.index("Artifact validation:"))
                self.assertIn("until it prints `build artifact\nvalid`", text)
        for relative in ("build-from-review-base/finalize.md", "build-base/finalize.md"):
            text = (root / "assets" / "workflows" / relative).read_text(encoding="utf-8")
            with self.subTest(asset=relative, form="template"):
                self.assertIn("## Final report shape", text)
                self.assertIn("schema: gc.build.final-report.v1", text)
                self.assertIn("    - {id: AC-2, status: blocked, rationale:", text)
                self.assertIn("| id | status |\n| --- | --- |\n| REQ-1 | covered |\n| AC-2 | blocked |", text)

    def test_entrypoints_validate_the_approved_artifact_they_consume_at_their_first_step(self) -> None:
        # gcas-6ut42h: three mayor-written requirements files missing `W6H`
        # or `Problem Statement` were consumed by build-from-plan and the
        # gap surfaced at prepare-review a day later. The first step of the
        # entrypoint now carries the gate on the input, one attempt.
        root = pathlib.Path(__file__).resolve().parents[1]
        for (formula_name, step_id), (schema, path_keys) in BUILD_INPUT_VALIDATION_GATES.items():
            with self.subTest(formula=formula_name, step=step_id):
                step = {node["id"]: node for node in load_formula(root, formula_name)["steps"]}[step_id]
                self.assertEqual(step["metadata"].get("gc.on_fail"), "abort_scope")
                self.assertEqual(step["metadata"]["gc.build.artifact_schema"], schema)
                self.assertEqual(step["metadata"]["gc.build.artifact_path_keys"], path_keys)
                self.assertEqual(step["check"]["max_attempts"], BUILD_INPUT_GATE_MAX_ATTEMPTS)
                self.assertEqual(
                    step["check"]["check"],
                    {"mode": "exec", "path": BUILD_ARTIFACT_CHECK_SCRIPT, "timeout": "5m"},
                )
                text = node_description(root, step)
                for fragment in (
                    "**Input gate.**",
                    "A\nnon-zero exit is a stop, not a warning" if step_id == "prepare-plan" else "A non-zero exit is a stop, not a\nwarning",
                    "Record\nthe validator's `error:` line verbatim in `gc.restart.reason`" if step_id == "prepare-plan" else "Record the validator's `error:` line\nverbatim in `gc.restart.reason`",
                    f"against schema `{schema}` when this step closes",
                    "It is an input gate with one attempt",
                    "There is no second attempt" if step_id == "prepare-decompose" else "there is no second attempt",
                    "Validating inputs:",
                ):
                    self.assertIn(fragment, text)
        # The same step ids one base up are overrides without the gate: the
        # artifact was produced and validated in that workflow.
        for formula_name, step_id in (
            ("build-from-requirements-base", "prepare-plan"),
            ("build-from-plan-base", "prepare-decompose"),
        ):
            with self.subTest(formula=formula_name, step=step_id, override=True):
                step = {node["id"]: node for node in load_formula(root, formula_name)["steps"]}[step_id]
                self.assertNotIn("check", step)
                self.assertNotIn("gc.build.artifact_schema", step["metadata"])
        # The resolved entrypoints see the gate only where the artifact is an input.
        plan = {node["id"]: node for node in resolve_formula(root, "build-from-plan")["steps"]}
        self.assertIn("check", plan["prepare-plan"])
        self.assertNotIn("check", plan["prepare-decompose"])
        requirements = {node["id"]: node for node in resolve_formula(root, "build-from-requirements")["steps"]}
        self.assertNotIn("check", requirements["prepare-plan"])
        decompose = {node["id"]: node for node in resolve_formula(root, "build-from-decompose")["steps"]}
        self.assertIn("check", decompose["prepare-decompose"])
        ledger = (root / "REQUIREMENTS.md").read_text(encoding="utf-8")
        self.assertIn("The one exception is an input gate", ledger)

    def test_producer_stages_gate_artifacts_with_bounded_repair(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]

        for (formula_name, step_id), (schema, path_keys) in BUILD_ARTIFACT_VALIDATION_GATES.items():
            with self.subTest(formula=formula_name, step=step_id):
                formula = load_formula(root, formula_name)
                nodes = formula.get("steps") or formula.get("template") or []
                nodes_by_id = {node["id"]: node for node in nodes}
                self.assertIn(step_id, nodes_by_id, f"{formula_name} lost producer node {step_id}")
                step = nodes_by_id[step_id]

                self.assertIn(
                    "check",
                    step,
                    f"{formula_name}.{step_id} lost its build-artifact validation gate",
                )
                self.assertEqual(
                    step["check"]["max_attempts"],
                    BUILD_ARTIFACT_GATE_MAX_ATTEMPTS,
                    f"{formula_name}.{step_id} must keep one produce plus two bounded repair attempts",
                )
                check_script, check_timeout = BUILD_ARTIFACT_GATE_CHECK_OVERRIDES.get(
                    (formula_name, step_id),
                    (BUILD_ARTIFACT_CHECK_SCRIPT, "5m"),
                )
                self.assertEqual(
                    step["check"]["check"],
                    {
                        "mode": "exec",
                        "path": check_script,
                        "timeout": check_timeout,
                    },
                )
                self.assertEqual(step["metadata"]["gc.build.artifact_schema"], schema)
                self.assertEqual(step["metadata"]["gc.build.artifact_path_keys"], path_keys)

    def _run_build_artifact_check(
        self,
        beads_by_id: dict[str, str],
        bead_id: str,
        extra_env: dict[str, str] | None = None,
        script_root: pathlib.Path | None = None,
        bead_errors: dict[str, str] | None = None,
        check: str = "build-artifact-valid.sh",
        timeout: float | None = None,
    ) -> subprocess.CompletedProcess:
        """bead_errors: extra files for the fake store, `<id>.error` (what
        `gc bd show <id>` prints when it fails) and `<id>.flaky` (how many
        times it fails before it answers)."""
        root = pathlib.Path(__file__).resolve().parents[1]
        script = root / "assets" / "scripts" / "checks" / check

        if script_root is not None:
            installed_check_dir = script_root / ".gc" / "scripts" / "checks"
            installed_check_dir.mkdir(parents=True)
            installed_script = installed_check_dir / script.name
            installed_script.write_text(script.read_text(encoding="utf-8"), encoding="utf-8")
            installed_script.chmod(0o755)
            validator = root / "assets" / "scripts" / "validate_build_artifact.py"
            (installed_check_dir.parent / validator.name).write_text(
                validator.read_text(encoding="utf-8"), encoding="utf-8"
            )
            script = installed_script

        with tempfile.TemporaryDirectory() as td:
            tmp = pathlib.Path(td)
            bin_dir = tmp / "bin"
            bin_dir.mkdir()
            show_dir = tmp / "show"
            show_dir.mkdir()
            for bead, payload in beads_by_id.items():
                (show_dir / f"{bead}.json").write_text(payload, encoding="utf-8")
            fake_gc = bin_dir / "gc"
            fake_gc.write_text(
                "#!/usr/bin/env bash\n"
                "set -euo pipefail\n"
                "if [ \"${1:-}\" = \"formula\" ] && [ \"${2:-}\" = \"list\" ]; then\n"
                "  [ -n \"${FORMULA_LIST_JSON:-}\" ] || exit 2\n"
                "  cat \"$FORMULA_LIST_JSON\"\n"
                "  exit 0\n"
                "fi\n"
                "while [ \"${1:-}\" != \"bd\" ]; do [ $# -gt 0 ] || exit 2; shift; done\n"
                "shift\n"
                "case \"$1\" in\n"
                "  version) exit 0 ;;\n"
                "  show)\n"
                "    if [ -f \"$BD_SHOW_DIR/$2.flaky\" ] && [ \"$(cat \"$BD_SHOW_DIR/$2.flaky\")\" -gt 0 ]; then\n"
                "      echo $(( $(cat \"$BD_SHOW_DIR/$2.flaky\") - 1 )) >\"$BD_SHOW_DIR/$2.flaky\"\n"
                "      cat \"$BD_SHOW_DIR/$2.error\" >&2; exit 1\n"
                "    fi\n"
                "    if [ -f \"$BD_SHOW_DIR/$2.json\" ]; then cat \"$BD_SHOW_DIR/$2.json\"; exit 0; fi\n"
                "    if [ -f \"$BD_SHOW_DIR/$2.error\" ]; then cat \"$BD_SHOW_DIR/$2.error\" >&2; exit 1; fi\n"
                "    echo \"Error fetching $2: no issue found matching \\\"$2\\\"\" >&2; exit 1 ;;\n"
                "  *) exit 2 ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            fake_gc.chmod(0o755)
            for name, text in (bead_errors or {}).items():
                (show_dir / name).write_text(text, encoding="utf-8")

            env = {
                **os.environ,
                "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                "BD_SHOW_DIR": str(show_dir),
                "GC_BEAD_ID": bead_id,
                "BUILD_ARTIFACT_RETRY_SLEEP_SECONDS": "0.05",
                "BUILD_ARTIFACT_INFRA_BUDGET_SECONDS": "30",
                **(extra_env or {}),
            }
            return subprocess.run(
                [str(script)],
                env=env,
                text=True,
                capture_output=True,
                check=False,
                timeout=timeout,
            )

    def _run_implementation_review_check(
        self,
        *,
        show_json: str,
        list_json: str,
        parent_show_json: str | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess:
        root = pathlib.Path(__file__).resolve().parents[1]
        script = root / "assets" / "scripts" / "checks" / "implementation-review-approved.sh"

        with tempfile.TemporaryDirectory() as td:
            tmp = pathlib.Path(td)
            bin_dir = tmp / "bin"
            bin_dir.mkdir()
            show_path = tmp / "show.json"
            parent_show_path = tmp / "parent-show.json"
            list_path = tmp / "list.json"
            show_path.write_text(show_json, encoding="utf-8")
            parent_show_path.write_text(parent_show_json or show_json, encoding="utf-8")
            list_path.write_text(list_json, encoding="utf-8")
            write_check_gc_stub(bin_dir, parent_show=True)

            env = {
                **os.environ,
                "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                "BD_SHOW_JSON": str(show_path),
                "BD_PARENT_SHOW_JSON": str(parent_show_path),
                "BD_LIST_JSON": str(list_path),
                "GC_BEAD_ID": "loop",
                "GC_ITERATION": "1",
                **(extra_env or {}),
            }
            return subprocess.run(
                [str(script)],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )

    def test_implementation_review_check_accepts_approved_build_basic_lanes(self) -> None:
        show_json = """[
  {
    "id": "loop",
    "metadata": {
      "gc.root_bead_id": "root",
      "gc.step_id": "review.build-basic-review-loop",
      "gc.step_ref": "build-basic.review.build-basic-review-loop"
    }
  }
]"""
        list_json = """[
  {
    "id": "acceptance",
    "updated_at": "2026-06-15T01:00:00Z",
    "metadata": {
      "gc.root_bead_id": "root",
      "gc.attempt": "1",
      "gc.ralph_step_id": "review.build-basic-review-loop",
      "gc.scope_ref": "review.build-basic-review-loop.iteration.1",
      "code_review.acceptance_verdict": "approve"
    }
  },
  {
    "id": "test-evidence",
    "updated_at": "2026-06-15T01:00:01Z",
    "metadata": {
      "gc.root_bead_id": "root",
      "gc.attempt": "1",
      "gc.ralph_step_id": "review.build-basic-review-loop",
      "gc.scope_ref": "review.build-basic-review-loop.iteration.1",
      "code_review.test_evidence_verdict": "approve"
    }
  },
  {
    "id": "simplicity",
    "updated_at": "2026-06-15T01:00:02Z",
    "metadata": {
      "gc.root_bead_id": "root",
      "gc.attempt": "1",
      "gc.ralph_step_id": "review.build-basic-review-loop",
      "gc.scope_ref": "review.build-basic-review-loop.iteration.1",
      "code_review.simplicity_verdict": "approve"
    }
  },
  {
    "id": "preflight",
    "updated_at": "2026-06-15T01:00:03Z",
    "metadata": {
      "gc.root_bead_id": "root",
      "gc.attempt": "1",
      "gc.ralph_step_id": "review.build-basic-review-loop",
      "gc.scope_ref": "review.build-basic-review-loop.iteration.1",
      "code_review.preflight_verdict": "approve"
    }
  }
]"""

        result = self._run_implementation_review_check(show_json=show_json, list_json=list_json)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Implementation review approved from lane verdicts", result.stdout)

    def test_implementation_review_check_accepts_resolved_critical_findings(self) -> None:
        show_json = """[
  {
    "id": "loop",
    "metadata": {
      "gc.root_bead_id": "root",
      "gc.step_id": "superpowers-review.write-report.superpowers-code-review-loop"
    }
  }
]"""
        list_json = """[
  {
    "id": "review-fixes",
    "metadata": {
      "gc.root_bead_id": "root",
      "gc.attempt": "1",
      "gc.ralph_step_id": "superpowers-review.write-report.superpowers-code-review-loop",
      "code_review.verdict": "done",
      "code_review.report_path": "review-fix-summary.md"
    }
  }
]"""

        with tempfile.TemporaryDirectory() as td:
            work_dir = pathlib.Path(td)
            (work_dir / "review-fix-summary.md").write_text(
                "# Review Fix Summary\n\n"
                "## Findings\n\n"
                "### [ALREADY RESOLVED] R-001\n\n"
                "**Severity**: Critical\n\n"
                "The critical command-injection finding was fixed and verified.\n",
                encoding="utf-8",
            )

            result = self._run_implementation_review_check(
                show_json=show_json,
                list_json=list_json,
                extra_env={"GC_WORK_DIR": str(work_dir)},
            )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Implementation review approved", result.stdout)

    def test_implementation_review_check_accepts_the_verdict_word_approve(self) -> None:
        # A no-op fix pass recorded code_review.verdict=approve (the lane verdicts' word) instead of done;
        # the check rejected it and an approved build looped to max attempts.
        show_json = """[
  {
    "id": "loop",
    "metadata": {
      "gc.root_bead_id": "root",
      "gc.step_id": "review.build-basic-review-loop"
    }
  }
]"""
        for word, expected in (("approve", 0), ("approved", 0), ("done", 0), ("iterate", 1)):
            list_json = """[
  {
    "id": "review-fixes",
    "metadata": {
      "gc.root_bead_id": "root",
      "gc.attempt": "1",
      "gc.ralph_step_id": "review.build-basic-review-loop",
      "code_review.verdict": "%s"
    }
  }
]""" % word
            with self.subTest(verdict=word):
                result = self._run_implementation_review_check(show_json=show_json, list_json=list_json)
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)

    def test_implementation_review_check_accepts_report_mode_with_report_path(self) -> None:
        show_json = """[
  {
    "id": "loop",
    "metadata": {
      "gc.root_bead_id": "root",
      "gc.step_id": "write-report.bmad-code-review-loop"
    }
  }
]"""
        parent_show_json = """[
  {
    "id": "root",
    "metadata": {
      "gc.var.review_mode": "report",
      "gc.build.code_review_report_path": ".gc/inference-gate/code-review/review-report.md"
    }
  }
]"""
        list_json = "[]"

        result = self._run_implementation_review_check(
            show_json=show_json,
            parent_show_json=parent_show_json,
            list_json=list_json,
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Implementation review report mode satisfied", result.stdout)

    def test_methodology_code_review_expansions_are_report_mode_aware(self) -> None:
        repo = pathlib.Path(__file__).resolve().parents[2]
        cases = {
            "bmad": {
                "pack_dir": repo / "bmad",
                "review_formula": "bmad-review",
                "build_formula": "bmad-build",
                "expansion": "bmad-code-review-flow",
                "fix_child": "{target}.apply-bmad-review-findings",
                "synthesis": "bmad-code-review-flow/{target}.synthesize-bmad-review.md",
                "finalize": "bmad-code-review-flow/{target}.md",
            },
            "compound-engineering": {
                "pack_dir": repo / "compound-engineering",
                "review_formula": "compound-review",
                "build_formula": "compound-build",
                "expansion": "compound-code-review",
                "fix_child": "{target}.apply-review-findings",
                "synthesis": "compound-code-review/{target}.synthesize-code-review.md",
                "finalize": "compound-code-review/{target}.md",
            },
            "gstack": {
                "pack_dir": repo / "gstack",
                "review_formula": "gstack-review",
                "build_formula": "gstack-build",
                "expansion": "gstack-code-review",
                "fix_child": "{target}.apply-review-findings",
                "synthesis": "gstack-code-review/{target}.synthesize-code-review.md",
                "finalize": "gstack-code-review/{target}.md",
            },
            "superpowers": {
                "pack_dir": repo / "superpowers",
                "review_formula": "superpowers-review",
                "build_formula": "superpowers-build",
                "expansion": "superpowers-code-review",
                "fix_child": "{target}.process-code-review",
                "synthesis": None,
                "finalize": "superpowers-code-review/{target}.md",
            },
        }

        def expanded_steps(formula_data: dict) -> list[dict]:
            return [
                step
                for step in formula_data.get("steps", [])
                if step.get("expand") in {case["expansion"] for case in cases.values()}
            ]

        def child_by_id(formula_data: dict, child_id: str) -> dict:
            for template in formula_data.get("template", []):
                for child in template.get("children", []):
                    if child.get("id") == child_id:
                        return child
            raise AssertionError(f"missing child {child_id}")

        for pack_name, case in cases.items():
            pack_dir = case["pack_dir"]
            expansion_data = tomllib.loads(
                (pack_dir / "formulas" / f"{case['expansion']}.formula.toml").read_text(encoding="utf-8")
            )
            with self.subTest(pack=pack_name, check="expansion-var"):
                self.assertIn("review_mode", expansion_data.get("vars", {}))
                self.assertEqual(
                    expansion_data.get("vars", {}).get("artifact_path_keys", {}).get("default"),
                    "gc.build.code_review_report_path,gc.build.review_report_path,gc.var.report_path",
                )
                self.assertEqual(
                    child_by_id(expansion_data, case["fix_child"]).get("condition"),
                    "{{review_mode}} != report",
                )

            for formula_name in (case["review_formula"], case["build_formula"]):
                formula_data = tomllib.loads(
                    (pack_dir / "formulas" / f"{formula_name}.formula.toml").read_text(encoding="utf-8")
                )
                matching_steps = expanded_steps(formula_data)
                self.assertTrue(matching_steps, f"{pack_name}/{formula_name} has no review expansion")
                for step in matching_steps:
                    with self.subTest(pack=pack_name, formula=formula_name, step=step["id"]):
                        self.assertEqual(step["expand_vars"].get("review_mode"), "{{review_mode}}")

            finalize_text = (pack_dir / "assets" / "workflows" / case["finalize"]).read_text(encoding="utf-8")
            with self.subTest(pack=pack_name, check="finalize-report-mode"):
                self.assertIn("gc.var.review_mode=report", finalize_text)
                self.assertIn("code_review.verdict=reported", finalize_text)

            if case["synthesis"]:
                synthesis_text = (pack_dir / "assets" / "workflows" / case["synthesis"]).read_text(
                    encoding="utf-8"
                )
                with self.subTest(pack=pack_name, check="synthesis-schema"):
                    self.assertIn("schema: gc.build.review.v1", synthesis_text)
                    self.assertIn("workflow:\n", synthesis_text)
                    self.assertIn("methodology:\n", synthesis_text)
                    self.assertIn("producer:\n", synthesis_text)
                    self.assertIn("trace:\n", synthesis_text)
                    self.assertIn("upstream:\n", synthesis_text)
                    self.assertIn("coverage:\n", synthesis_text)
                    self.assertIn("status: changes_required", synthesis_text)
                    self.assertIn("Do not use dotted YAML keys", synthesis_text)
                    self.assertIn("do not make `trace` a list", synthesis_text)
                    self.assertIn("`ID` and `Status` columns", synthesis_text)

        context_prompt = (repo / "gascity" / "assets" / "workflows" / "code-review-base" / "validate-context.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("rendered values in this prompt are authoritative", context_prompt)
        self.assertIn("interaction_mode: `{{interaction_mode}}`", context_prompt)
        self.assertIn("review_mode: `{{review_mode}}`", context_prompt)
        self.assertIn("Do not require the `report_path` file to exist before review", context_prompt)
        self.assertIn("Do not require", context_prompt)
        self.assertIn("review-config.yaml", context_prompt)

    def test_implementation_review_check_rejects_incomplete_build_basic_lanes(self) -> None:
        show_json = """[
  {
    "id": "loop",
    "metadata": {
      "gc.root_bead_id": "root",
      "gc.step_id": "review.build-basic-review-loop"
    }
  }
]"""
        list_json = """[
  {
    "id": "acceptance",
    "metadata": {
      "gc.root_bead_id": "root",
      "gc.attempt": "1",
      "gc.ralph_step_id": "review.build-basic-review-loop",
      "code_review.acceptance_verdict": "approve"
    }
  },
  {
    "id": "test-evidence",
    "metadata": {
      "gc.root_bead_id": "root",
      "gc.attempt": "1",
      "gc.ralph_step_id": "review.build-basic-review-loop",
      "code_review.test_evidence_verdict": "iterate"
    }
  },
  {
    "id": "simplicity",
    "metadata": {
      "gc.root_bead_id": "root",
      "gc.attempt": "1",
      "gc.ralph_step_id": "review.build-basic-review-loop",
      "code_review.simplicity_verdict": "approve"
    }
  }
]"""

        result = self._run_implementation_review_check(show_json=show_json, list_json=list_json)

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Implementation review needs another iteration", result.stdout)
        self.assertIn("test_evidence=iterate", result.stdout)

    @staticmethod
    def _valid_requirements_artifact() -> str:
        sections = []
        for section in (
            "Problem Statement",
            "W6H",
            "User Stories",
            "Technical Stories",
            "Behavior Requirements",
            "Example Mapping",
            "Acceptance Criteria",
            "Out Of Scope",
            "Open Questions",
        ):
            content = f"{section} content."
            if section == "Example Mapping":
                content += (
                    "\n\n| ID | Status |\n"
                    "| --- | --- |\n"
                    "| GC-METH-001 | covered |"
                )
            sections.append(f"## {section}\n\n{content}")
        body = "\n\n".join(sections)
        return (
            "---\n"
            "schema: gc.build.requirements.v1\n"
            "workflow:\n"
            "  id: build-20260610-001\n"
            "  formula: build-basic\n"
            "methodology:\n"
            "  pack: gascity\n"
            "  name: build-basic\n"
            "producer:\n"
            "  formula: planning-base\n"
            "  stage: requirements\n"
            "  attempt: 1\n"
            "status: approved\n"
            "trace:\n"
            "  upstream:\n"
            "    - path: request.md\n"
            "      hash: sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n"
            "  coverage:\n"
            "    - id: GC-METH-001\n"
            "      status: covered\n"
            "---\n"
            "\n"
            f"{body}\n"
        )

    def test_build_artifact_check_passes_valid_recorded_artifact(self) -> None:
        with tempfile.TemporaryDirectory() as artifact_dir:
            artifact = pathlib.Path(artifact_dir) / "requirements.md"
            artifact.write_text(self._valid_requirements_artifact(), encoding="utf-8")

            control = (
                '[{"id": "loop", "metadata": {'
                '"gc.root_bead_id": "root", '
                '"gc.build.artifact_schema": "gc.build.requirements.v1", '
                '"gc.build.artifact_path_keys": "gc.build.requirements_path,gc.var.requirements_path"}}]'
            )
            root_bead = (
                '[{"id": "root", "metadata": {'
                f'"gc.build.requirements_path": "{artifact}"'
                "}}]"
            )
            result = self._run_build_artifact_check(
                {"loop": control, "root": root_bead}, "loop"
            )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("build artifact valid", result.stdout)

    def _plan_review_artifact(self, *, drop_section: str | None = None) -> str:
        sections = "\n\n".join(
            "## Coverage\n\n| id | status | where the plan delivers it |\n| --- | --- | --- |\n| AC-1 | covered | step 1 |"
            if name == "Coverage"
            else f"## {name}\n\n{name} text."
            for name in (
                "Verdict",
                "Requirement traceability",
                "Coverage",
                "Findings",
                "Must-Address Notes",
                "Fix Handoff",
            )
            if name != drop_section
        )
        digest = "a" * 64
        return (
            "---\n"
            "schema: gc.build.plan_review.v1\n"
            "workflow:\n  id: root\n  formula: build-basic\n"
            "methodology:\n  pack: gascity\n  name: build-basic\n"
            "producer:\n  formula: build-basic\n  stage: plan-review\n  attempt: 1\n"
            "reviewer:\n  stage: plan-review\n  bead_id: step\n  attempt: 1\n"
            f"plan:\n  path: implementation-plan.md\n  sha256: {digest}\n"
            f"requirements:\n  path: requirements.md\n  sha256: {digest}\n"
            "base:\n  branch: main\n  commit: abc1234\n"
            "verdict: approved\n"
            "status: approved\n"
            "trace:\n"
            "  upstream:\n"
            f"    - path: implementation-plan.md\n      hash: sha256:{digest}\n"
            f"    - path: requirements.md\n      hash: sha256:{digest}\n"
            "  coverage:\n"
            "    - id: AC-1\n      status: covered\n"
            "---\n\n"
            f"{sections}\n"
        )

    def test_full_build_plan_review_is_gated_at_its_own_step(self) -> None:
        # gc-4yvjm7: build-basic's plan-review step had no artifact gate. A plan
        # review without `## Requirement traceability` (gcas-e17vnf1) passed the
        # step and failed the build at finalize, after implementation and review.
        # The gate now runs when the step closes, on the key the step records.
        root = pathlib.Path(__file__).resolve().parents[1]
        for formula_name in ("build-basic", "build-base"):
            steps = {node["id"]: node for node in load_formula(root, formula_name)["steps"]}
            metadata = steps["plan-review"]["metadata"]
            self.assertEqual(steps["decompose"]["needs"], ["plan-review"])
            control = json.dumps(
                [
                    {
                        "id": "loop",
                        "metadata": {
                            "gc.root_bead_id": "root",
                            "gc.build.artifact_schema": metadata["gc.build.artifact_schema"],
                            "gc.build.artifact_path_keys": metadata["gc.build.artifact_path_keys"],
                        },
                    }
                ]
            )
            for drop_section, expected_code in ((None, 0), ("Requirement traceability", 1)):
                with self.subTest(formula=formula_name, drop_section=drop_section):
                    with tempfile.TemporaryDirectory() as artifact_dir:
                        artifact = pathlib.Path(artifact_dir) / "plan-review.md"
                        artifact.write_text(
                            self._plan_review_artifact(drop_section=drop_section), encoding="utf-8"
                        )
                        # The key the prompt tells the reviewer to record.
                        root_bead = json.dumps(
                            [{"id": "root", "metadata": {"gc.build.plan_review_report_path": str(artifact)}}]
                        )
                        result = self._run_build_artifact_check({"loop": control, "root": root_bead}, "loop")
                    self.assertEqual(result.returncode, expected_code, result.stdout + result.stderr)
                    if drop_section is None:
                        self.assertIn("build artifact valid", result.stdout)
                    else:
                        self.assertIn("Requirement traceability", result.stdout + result.stderr)

            prompt = (root / "assets" / "workflows" / formula_name / "plan-review.md").read_text(encoding="utf-8")
            with self.subTest(formula=formula_name, part="prompt"):
                self.assertIn("Always write the plan-review artifact, whatever the verdict", prompt)
                self.assertNotIn("If you write a plan-readiness note", prompt)
                self.assertIn('--set-metadata "gc.build.plan_review_report_path=<absolute path>"', prompt)
                for section in (
                    "`## Verdict`",
                    "`## Requirement traceability`",
                    "`## Coverage`",
                    "`## Findings`",
                    "`## Must-Address Notes`",
                    "`## Fix Handoff`",
                ):
                    self.assertIn(section, prompt)
                self.assertLess(prompt.index(MANUAL_BUILD_ARTIFACT_CHECK_COMMAND), prompt.index("Artifact validation:"))
                self.assertIn("until it prints `build artifact\nvalid`", prompt)

    def _item_summary_artifact(self, workflow_id: str) -> str:
        sections = "\n\n".join(
            f"## {name}\n\n{name} text."
            for name in ("Summary", "Intended Behavior", "Changed Files", "Verification", "Remaining Risks")
        )
        return (
            "---\n"
            "schema: gc.build.implementation-summary.v1\n"
            f"workflow:\n  id: {workflow_id}\n  formula: do-work\n"
            "methodology:\n  pack: gascity\n  name: do-work\n"
            "producer:\n  formula: do-work\n  stage: implement\n  attempt: 1\n"
            "status: approved\n"
            "trace:\n"
            "  upstream:\n"
            "    - path: beads/item\n"
            "      hash: bead:item\n"
            "  coverage:\n"
            "    - id: AC-1\n      status: covered\n"
            "---\n\n"
            "| id | status |\n| --- | --- |\n| AC-1 | covered |\n\n"
            f"{sections}\n"
        )

    def test_build_artifact_check_rejects_a_summary_naming_another_workflow_root(self) -> None:
        # gc-d09g6 (c): gcas-kjuk6b's task-gcas-onsl2r-summary.md named the
        # previous item's root gcas-o8gynk; the consumer repaired it. The
        # producer gate now passes the step's gc.root_bead_id to the
        # validator for implementation summaries, and only for them: a plan
        # or plan review may be an approved artifact reused from an earlier
        # workflow.
        control = (
            '[{"id": "step", "metadata": {'
            '"gc.root_bead_id": "root", '
            '"gc.build.artifact_schema": "gc.build.implementation-summary.v1", '
            '"gc.build.artifact_path_keys": "gc.implementation.summary_path"}}]'
        )
        with tempfile.TemporaryDirectory() as artifact_dir:
            artifact = pathlib.Path(artifact_dir) / "task-item-summary.md"
            root_bead = '[{"id": "root", "metadata": {' f'"gc.implementation.summary_path": "{artifact}"' "}}]"

            artifact.write_text(self._item_summary_artifact("gcas-o8gynk"), encoding="utf-8")
            wrong = self._run_build_artifact_check({"step": control, "root": root_bead}, "step")
            artifact.write_text(self._item_summary_artifact("root"), encoding="utf-8")
            right = self._run_build_artifact_check({"step": control, "root": root_bead}, "step")

        self.assertEqual(wrong.returncode, 1, wrong.stdout + wrong.stderr)
        self.assertIn("workflow.id must be the workflow root this step produces for, 'root', got 'gcas-o8gynk'", wrong.stderr)
        self.assertEqual(right.returncode, 0, right.stdout + right.stderr)
        self.assertIn("build artifact valid", right.stdout)
        self.assertIn("workflow-id=root", right.stdout)

        # A requirements artifact from another workflow is not held to it.
        with tempfile.TemporaryDirectory() as artifact_dir:
            artifact = pathlib.Path(artifact_dir) / "requirements.md"
            artifact.write_text(self._valid_requirements_artifact(), encoding="utf-8")
            control = (
                '[{"id": "step", "metadata": {'
                '"gc.root_bead_id": "root", '
                '"gc.build.artifact_schema": "gc.build.requirements.v1", '
                '"gc.build.artifact_path_keys": "gc.build.requirements_path"}}]'
            )
            root_bead = '[{"id": "root", "metadata": {' f'"gc.build.requirements_path": "{artifact}"' "}}]"
            reused = self._run_build_artifact_check({"step": control, "root": root_bead}, "step")
        self.assertEqual(reused.returncode, 0, reused.stdout + reused.stderr)
        self.assertNotIn("workflow-id=", reused.stdout)

    def test_summary_writers_state_the_workflow_id_field_explicitly(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        for relative in (
            "do-work/implement.md",
            "do-work-item/implement-item.md",
            "implementation-base/implement.md",
            "implementation-item-base/implement-item.md",
            "implement/summarize.md",
            "build-base/summarize-implementation.md",
        ):
            text = " ".join((root / "assets" / "workflows" / relative).read_text(encoding="utf-8").split())
            with self.subTest(asset=relative):
                self.assertIn("`workflow.id` is THIS workflow's root bead id", text)
                self.assertIn("never a value copied from another work item's summary file", text)
                self.assertIn("The gate passes that id to the validator and rejects any other (gc-d09g6", text)

    def test_build_artifact_check_resolves_relative_path_from_rig_root(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = pathlib.Path(td)
            rig_root = tmp / "rig"
            artifact = rig_root / ".gc" / "inference-gate" / "requirements.md"
            artifact.parent.mkdir(parents=True)
            artifact.write_text(self._valid_requirements_artifact(), encoding="utf-8")
            per_bead_worktree = tmp / "per-bead-worktree"
            per_bead_worktree.mkdir()

            control = (
                '[{"id": "loop", "metadata": {'
                '"gc.root_bead_id": "root", '
                '"gc.build.artifact_schema": "gc.build.requirements.v1", '
                '"gc.build.artifact_path_keys": "gc.build.requirements_path"}}]'
            )
            root_bead = (
                '[{"id": "root", "metadata": {'
                '"gc.build.requirements_path": ".gc/inference-gate/requirements.md"'
                '}}]'
            )
            result = self._run_build_artifact_check(
                {"loop": control, "root": root_bead},
                "loop",
                extra_env={
                    "GC_RIG_ROOT": str(rig_root),
                    "GC_WORK_DIR": str(per_bead_worktree),
                },
            )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(str(artifact), result.stdout)

    def test_build_artifact_check_uses_beads_scope_root_when_rig_root_is_unset(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = pathlib.Path(td)
            rig_root = tmp / "rig"
            artifact = rig_root / ".gc" / "inference-gate" / "requirements.md"
            artifact.parent.mkdir(parents=True)
            artifact.write_text(self._valid_requirements_artifact(), encoding="utf-8")
            per_bead_worktree = tmp / "per-bead-worktree"
            per_bead_worktree.mkdir()

            control = (
                '[{"id": "loop", "metadata": {'
                '"gc.root_bead_id": "root", '
                '"gc.build.artifact_schema": "gc.build.requirements.v1", '
                '"gc.build.artifact_path_keys": "gc.build.requirements_path"}}]'
            )
            root_bead = (
                '[{"id": "root", "metadata": {'
                '"gc.build.requirements_path": ".gc/inference-gate/requirements.md"'
                '}}]'
            )
            result = self._run_build_artifact_check(
                {"loop": control, "root": root_bead},
                "loop",
                extra_env={
                    "GC_RIG_ROOT": "",
                    "GC_BEADS_SCOPE_ROOT": str(rig_root),
                    "GC_WORK_DIR": str(per_bead_worktree),
                },
            )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(str(artifact), result.stdout)

    def test_build_artifact_check_derives_rig_root_from_installed_script_when_env_is_unset(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = pathlib.Path(td)
            rig_root = tmp / "rig"
            artifact = rig_root / ".gc" / "inference-gate" / "requirements.md"
            artifact.parent.mkdir(parents=True)
            artifact.write_text(self._valid_requirements_artifact(), encoding="utf-8")
            per_bead_worktree = tmp / "per-bead-worktree"
            per_bead_worktree.mkdir()
            source_root = pathlib.Path(__file__).resolve().parents[1]
            validator = source_root / "assets" / "scripts" / "validate_build_artifact.py"
            worktree_validator = per_bead_worktree / "gascity" / "assets" / "scripts" / validator.name
            worktree_validator.parent.mkdir(parents=True)
            worktree_validator.write_text(validator.read_text(encoding="utf-8"), encoding="utf-8")
            for schema in (source_root / "schemas" / "build").glob("*.yaml"):
                destination = per_bead_worktree / "gascity" / "schemas" / "build" / schema.name
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_text(schema.read_text(encoding="utf-8"), encoding="utf-8")

            control = (
                '[{"id": "loop", "metadata": {'
                '"gc.root_bead_id": "root", '
                '"gc.build.artifact_schema": "gc.build.requirements.v1", '
                '"gc.build.artifact_path_keys": "gc.build.requirements_path"}}]'
            )
            root_bead = (
                '[{"id": "root", "metadata": {'
                '"gc.build.requirements_path": ".gc/inference-gate/requirements.md"'
                '}}]'
            )
            result = self._run_build_artifact_check(
                {"loop": control, "root": root_bead},
                "loop",
                extra_env={
                    "GC_RIG_ROOT": "",
                    "GC_BEADS_SCOPE_ROOT": "",
                    "GC_DIR": "",
                    "GC_WORK_DIR": str(per_bead_worktree),
                },
                script_root=rig_root,
            )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(str(artifact), result.stdout)

    @staticmethod
    def _valid_review_artifact() -> str:
        return (
            "---\n"
            "schema: gc.build.review.v1\n"
            "workflow:\n"
            "  id: build-20260929-001\n"
            "  formula: build-from-plan\n"
            "methodology:\n"
            "  pack: gascity\n"
            "  name: build-from-plan\n"
            "producer:\n"
            "  formula: code-review-base\n"
            "  stage: review\n"
            "  attempt: 1\n"
            "status: approved\n"
            "trace:\n"
            "  upstream:\n"
            "    - path: implementation-plan.md\n"
            "      hash: sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n"
            "  coverage:\n"
            "    - id: GC-METH-001\n"
            "      status: covered\n"
            "---\n"
            "\n"
            "## Verdict\n\nApproved.\n\n"
            "| ID | Status |\n"
            "| --- | --- |\n"
            "| GC-METH-001 | covered |\n\n"
            "## Findings\n\nNone.\n\n"
            "## Verification\n\nRan the suite.\n"
        )

    def _run_materialized_review_check(
        self,
        tmp: pathlib.Path,
        *,
        installed_pack: pathlib.Path | None,
    ) -> subprocess.CompletedProcess:
        # Mirrors a city/rig root whose .gc/scripts holds copies of the pack's
        # check + validator: gc copies nothing else there, so no schemas/ sits
        # beside the copies (gc-qcs76). The pinned pack is only discoverable
        # through gc's formula search paths.
        rig_root = tmp / "root"
        artifact = rig_root / "plans" / "review-report.md"
        artifact.parent.mkdir(parents=True)
        artifact.write_text(self._valid_review_artifact(), encoding="utf-8")
        per_bead_worktree = tmp / "per-bead-worktree"
        per_bead_worktree.mkdir()
        control = (
            '[{"id": "loop", "metadata": {'
            '"gc.root_bead_id": "root", '
            '"gc.build.artifact_schema": "gc.build.review.v1", '
            '"gc.build.artifact_path_keys": "gc.build.review_report_path"}}]'
        )
        root_bead = (
            '[{"id": "root", "metadata": {'
            '"gc.build.review_report_path": "plans/review-report.md"'
            '}}]'
        )
        extra_env = {
            "GC_RIG_ROOT": str(rig_root),
            "GC_WORK_DIR": str(per_bead_worktree),
            "GC_BUILD_SCHEMA_ROOTS": "",
        }
        if installed_pack is not None:
            formula_list = tmp / "formula-list.json"
            formula_list.write_text(
                json.dumps({"ok": True, "search_paths": [str(installed_pack / "formulas")]}),
                encoding="utf-8",
            )
            extra_env["FORMULA_LIST_JSON"] = str(formula_list)
        else:
            extra_env["FORMULA_LIST_JSON"] = ""
        return self._run_build_artifact_check(
            {"loop": control, "root": root_bead},
            "loop",
            extra_env=extra_env,
            script_root=rig_root,
        )

    def test_materialized_build_artifact_check_resolves_installed_pack_schemas(self) -> None:
        source_root = pathlib.Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as td:
            tmp = pathlib.Path(td)
            self.assertFalse((tmp / "root" / "schemas").exists())
            result = self._run_materialized_review_check(tmp, installed_pack=source_root)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("build artifact valid: schema=gc.build.review.v1", result.stdout)

    def test_materialized_build_artifact_check_prefers_installed_pack_over_stale_local_schemas(self) -> None:
        # A hand-copied <root>/schemas/build (what ascent carries) is not kept
        # current across repins; the pinned pack's schemas must win over it.
        source_root = pathlib.Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as td:
            tmp = pathlib.Path(td)
            stale = tmp / "root" / "schemas" / "build"
            stale.mkdir(parents=True)
            (stale / "review.v1.yaml").write_text(
                "schema_id: gc.build.review.v1\n"
                "required_front_matter: [schema, status, trace]\n"
                "allowed_statuses: [approved]\n"
                "coverage_statuses: [covered]\n"
                "required_sections: [Stale Section Removed Upstream]\n",
                encoding="utf-8",
            )
            result = self._run_materialized_review_check(tmp, installed_pack=source_root)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("build artifact valid: schema=gc.build.review.v1", result.stdout)

    def test_materialized_build_artifact_check_fails_closed_without_installed_pack(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            result = self._run_materialized_review_check(pathlib.Path(td), installed_pack=None)

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("unknown build artifact schema 'gc.build.review.v1'", result.stderr)

    def test_build_artifact_check_blocks_invalid_artifact_with_repair_context(self) -> None:
        with tempfile.TemporaryDirectory() as artifact_dir:
            artifact = pathlib.Path(artifact_dir) / "requirements.md"
            artifact.write_text(
                self._valid_requirements_artifact().replace("status: approved", "status: bogus"),
                encoding="utf-8",
            )

            control = (
                '[{"id": "loop", "metadata": {'
                '"gc.root_bead_id": "root", '
                '"gc.build.artifact_schema": "gc.build.requirements.v1", '
                '"gc.build.artifact_path_keys": "gc.build.requirements_path,gc.var.requirements_path"}}]'
            )
            root_bead = (
                '[{"id": "root", "metadata": {'
                f'"gc.build.requirements_path": "{artifact}"'
                "}}]"
            )
            result = self._run_build_artifact_check(
                {"loop": control, "root": root_bead}, "loop"
            )

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("failed validation", result.stderr)
        self.assertIn("error:", result.stderr)
        self.assertIn("status", result.stderr)

    @staticmethod
    def _blocked_final_report(*, sections: tuple[str, ...] = ("Summary", "Outcome", "Artifacts", "Remaining Risks")) -> str:
        """Final report of a build stopped at the prepare-decompose gate: only
        the requirements and the plan exist, and nothing was delivered."""
        body = "\n\n".join(f"## {section}\n\n{section} content." for section in sections)
        return (
            "---\n"
            "schema: gc.build.final-report.v1\n"
            "workflow:\n  id: root\n  formula: build-from-plan\n"
            "methodology:\n  pack: gascity\n  name: build-from-plan\n"
            "producer:\n  formula: build-from-plan\n  stage: finalize\n  attempt: 1\n"
            "status: blocked\n"
            "trace:\n"
            "  upstream:\n"
            "    - path: requirements.md\n"
            "      hash: sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n"
            "      ids: [AC-1]\n"
            "    - path: implementation-plan.md\n"
            "      hash: sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\n"
            "  coverage:\n"
            "    - id: AC-1\n"
            "      status: blocked\n"
            "      rationale: plan review returned changes_required; the build stopped before decomposition.\n"
            "---\n"
            "\n"
            f"{body}\n\n"
            "| ID | Status |\n| --- | --- |\n| AC-1 | blocked |\n"
        )

    def _run_final_report_check(self, report: str) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as artifact_dir:
            artifact = pathlib.Path(artifact_dir) / "factory-run.md"
            artifact.write_text(report, encoding="utf-8")
            # The check runs with the finalize attempt bead as GC_BEAD_ID. It
            # reads the artifact contract and the root pointer from that bead
            # and never looks at the bead's own gc.outcome.
            attempt = (
                '[{"id": "finalize-attempt", "metadata": {'
                '"gc.root_bead_id": "root", '
                '"gc.outcome": "pass", '
                '"gc.build.artifact_schema": "gc.build.final-report.v1", '
                '"gc.build.artifact_path_keys": "gc.build.final_report_path"}}]'
            )
            root_bead = (
                '[{"id": "root", "metadata": {'
                '"gc.build.status": "blocked", '
                '"gc.build.blocked_step": "prepare-decompose", '
                '"gc.failure_class": "plan_review_not_approved", '
                '"gc.restart.entrypoint": "build-from-plan", '
                f'"gc.build.final_report_path": "{artifact}"'
                "}}]"
            )
            return self._run_build_artifact_check(
                {"finalize-attempt": attempt, "root": root_bead}, "finalize-attempt"
            )

    def test_build_artifact_check_fails_when_no_artifact_path_recorded(self) -> None:
        control = (
            '[{"id": "loop", "metadata": {'
            '"gc.root_bead_id": "root", '
            '"gc.build.artifact_schema": "gc.build.requirements.v1", '
            '"gc.build.artifact_path_keys": "gc.build.requirements_path,gc.var.requirements_path"}}]'
        )
        root_bead = '[{"id": "root", "metadata": {}}]'
        result = self._run_build_artifact_check({"loop": control, "root": root_bead}, "loop")

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("no artifact path recorded", result.stderr)
        self.assertIn("gc.build.requirements_path,gc.var.requirements_path", result.stderr)

    def _run_coverage_permit_check(
        self,
        plan_text: str,
        *,
        step_permits: str | None = "required",
        root_metadata: dict[str, str] | None = None,
        requirements_text: str | None = COVERAGE_PERMIT_REQUIREMENTS,
        extra_beads: dict[str, str] | None = None,
        requirements_relative_to: str = "",
        parent_root_metadata: dict[str, str] | None = None,
        bead_errors: dict[str, str] | None = None,
        extra_env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> subprocess.CompletedProcess:
        """root_metadata replaces the default requirements key on the step's
        workflow root. parent_root_metadata adds the workflow that launched it
        (root -> drain control bead `drain` -> `parent`); the placeholder
        `<requirements>` in its values is the requirements file's path."""
        with tempfile.TemporaryDirectory() as artifact_dir:
            root_dir = pathlib.Path(artifact_dir)
            plan = root_dir / "implementation-plan.md"
            plan.write_text(plan_text, encoding="utf-8")
            requirements = root_dir / "requirements.md"
            if requirements_text is not None:
                requirements.write_text(requirements_text, encoding="utf-8")
            step_meta = {
                "gc.root_bead_id": "root",
                "gc.build.artifact_schema": "gc.build.plan.v1",
                "gc.build.artifact_path_keys": "gc.build.plan_path,gc.var.plan_path",
            }
            if step_permits is not None:
                step_meta["gc.build.coverage_permits"] = step_permits
            root_meta = {"gc.build.plan_path": str(plan)}
            if root_metadata is None:
                root_meta["gc.var.requirements_path"] = (
                    "requirements.md" if requirements_relative_to else str(requirements)
                )
            else:
                root_meta.update(
                    {key: value.replace("<requirements>", str(requirements)) for key, value in root_metadata.items()}
                )
            beads = {
                "loop": json.dumps([{"id": "loop", "metadata": step_meta}]),
                **(extra_beads or {}),
            }
            if parent_root_metadata is not None:
                root_meta["gc.drain_control_id"] = "drain"
                parent_meta = {
                    key: value.replace("<requirements>", str(requirements)) for key, value in parent_root_metadata.items()
                }
                beads.setdefault("drain", json.dumps([{"id": "drain", "metadata": {"gc.root_bead_id": "parent"}}]))
                beads.setdefault("parent", json.dumps([{"id": "parent", "metadata": parent_meta}]))
            beads.setdefault("root", json.dumps([{"id": "root", "metadata": root_meta}]))
            env = {"GC_RIG_ROOT": str(root_dir)} if requirements_relative_to else {}
            return self._run_build_artifact_check(
                beads, "loop", extra_env={**env, **(extra_env or {})}, bead_errors=bead_errors, timeout=timeout
            )

    def test_build_artifact_check_rejects_unpermitted_deferral_when_step_requires_permits(self) -> None:
        result = self._run_coverage_permit_check(coverage_permit_plan(None))

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("failed validation", result.stderr)
        self.assertIn("trace.coverage[AC-2] (status 'deferred'): missing permit", result.stderr)

    def test_build_artifact_check_accepts_permit_quoted_from_root_requirements(self) -> None:
        for relative in ("", "rig-relative"):
            with self.subTest(requirements_path=relative or "absolute"):
                result = self._run_coverage_permit_check(
                    coverage_permit_plan(COVERAGE_PERMIT_QUOTE), requirements_relative_to=relative
                )

                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("build artifact valid", result.stdout)
                self.assertIn("requirements=", result.stdout)
                self.assertIn("/requirements.md", result.stdout)

    def test_build_artifact_check_rejects_permit_that_is_not_in_the_requirements(self) -> None:
        result = self._run_coverage_permit_check(
            coverage_permit_plan("This criterion is left for the publish stage to observe.")
        )

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("trace.coverage[AC-2]", result.stderr)
        self.assertIn("permit text is not in the requirements artifact", result.stderr)

    def test_build_artifact_check_leaves_permits_alone_unless_the_step_opts_in(self) -> None:
        # A step instantiated from an older formula carries no switch: its
        # artifact is validated exactly as before.
        result = self._run_coverage_permit_check(coverage_permit_plan(None), step_permits=None)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("requirements=", result.stdout)

    def test_build_artifact_check_fails_when_recorded_requirements_file_is_missing(self) -> None:
        result = self._run_coverage_permit_check(
            coverage_permit_plan(COVERAGE_PERMIT_QUOTE), requirements_text=None
        )

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("recorded at gc.var.requirements_path", result.stderr)
        self.assertIn("coverage permits cannot be checked", result.stderr)

    def test_build_artifact_check_finds_the_requirements_on_the_workflow_that_launched_the_item(self) -> None:
        # build-basic and build-from-requirements write the requirements in
        # their own requirements stage and record the path on THEIR root. The
        # implementation item's root has no requirements key, so the gate used
        # to compare the quote with the work item's text and reject a correct
        # quote of requirements.md.
        work_item = json.dumps([{"id": "item-1", "title": "Guard team-less items", "description": "Do the work."}])
        for key in ("gc.build.requirements_path", "gc.var.requirements_path"):
            with self.subTest(parent_key=key):
                result = self._run_coverage_permit_check(
                    coverage_permit_plan(COVERAGE_PERMIT_QUOTE),
                    root_metadata={"gc.drain_member_id": "item-1"},
                    parent_root_metadata={key: "<requirements>"},
                    extra_beads={"item-1": work_item},
                )

                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("/requirements.md", result.stdout)

        # The same walk rejects a quote that is not in the parent's requirements.
        rejected = self._run_coverage_permit_check(
            coverage_permit_plan("This criterion is out of scope for the item, says nobody."),
            root_metadata={"gc.drain_member_id": "item-1"},
            parent_root_metadata={"gc.build.requirements_path": "<requirements>"},
            extra_beads={"item-1": work_item},
        )
        self.assertNotEqual(rejected.returncode, 0, rejected.stdout + rejected.stderr)
        self.assertIn("permit text is not in the requirements artifact", rejected.stderr)

    def test_build_artifact_check_never_checks_a_quote_against_the_work_item(self) -> None:
        # No root records a requirements artifact. The work item happens to
        # contain the quoted sentence; that must not make the permit valid.
        work_item = json.dumps(
            [
                {
                    "id": "item-1",
                    "title": "Guard team-less items",
                    "description": "AC-2: after merge the alerts auto-close. " + COVERAGE_PERMIT_QUOTE,
                }
            ]
        )
        for name, parent in (("no parent workflow", None), ("parent records nothing", {"gc.var.push": "true"})):
            with self.subTest(name):
                result = self._run_coverage_permit_check(
                    coverage_permit_plan(COVERAGE_PERMIT_QUOTE),
                    root_metadata={"gc.drain_member_id": "item-1"},
                    parent_root_metadata=parent,
                    extra_beads={"item-1": work_item},
                )

                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("the requirements path could not be resolved", result.stderr)
                self.assertIn("1 coverage entries are not 'covered' (AC-2)", result.stderr)
                self.assertIn("records gc.build.requirements_path or gc.var.requirements_path", result.stderr)
                top = "parent" if parent is not None else "root"
                self.assertIn(
                    f"gc bd update {top} --set-metadata gc.build.requirements_path=<absolute path to the requirements file>",
                    result.stderr,
                )
                self.assertNotIn("work-item", result.stdout + result.stderr)

    def test_build_artifact_check_without_requirements_passes_an_artifact_that_leaves_nothing_open(self) -> None:
        # A bare implementation convoy has no requirements artifact. With every
        # entry covered there is no quote to check and no id list to compare.
        covered = (
            coverage_permit_plan(None)
            .replace("status: deferred\n      rationale: Observable only after merge.\n", "status: covered\n")
            .replace("| AC-2 | deferred |", "| AC-2 | covered |")
        )
        result = self._run_coverage_permit_check(covered, root_metadata={})

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("requirements=unresolved", result.stdout)

    def test_build_artifact_check_requires_every_id_the_requirements_define(self) -> None:
        # The plan lists and covers AC-1 and AC-2 only; the requirements also
        # define AC-3. The artifact agrees with itself and still fails.
        requirements = COVERAGE_PERMIT_REQUIREMENTS + "- **AC-3 (post-merge, mayor):** the mayor records the deploy.\n"
        result = self._run_coverage_permit_check(
            coverage_permit_plan(COVERAGE_PERMIT_QUOTE), requirements_text=requirements
        )

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("every requirement id the requirements artifact defines", result.stderr)
        self.assertIn("missing from", result.stderr)
        self.assertIn("requirements.md: AC-3", result.stderr)

        # A drain of one work item is the whole build: same rule.
        single = self._run_coverage_permit_check(
            coverage_permit_plan(COVERAGE_PERMIT_QUOTE),
            requirements_text=requirements,
            root_metadata={"gc.drain_count": "1", "gc.var.requirements_path": "<requirements>"},
        )
        self.assertNotEqual(single.returncode, 0, single.stdout + single.stderr)
        self.assertIn("requirements.md: AC-3", single.stderr)

    def test_build_artifact_check_does_not_ask_one_work_item_of_several_for_every_id(self) -> None:
        # The engine stamps the number of drain members on each item root. One
        # item of three delivers part of the requirements; its permits are
        # still checked.
        requirements = COVERAGE_PERMIT_REQUIREMENTS + "- **AC-3:** the other work item's criterion.\n"
        root_metadata = {"gc.drain_count": "3", "gc.drain_index": "1", "gc.var.requirements_path": "<requirements>"}
        accepted = self._run_coverage_permit_check(
            coverage_permit_plan(COVERAGE_PERMIT_QUOTE), requirements_text=requirements, root_metadata=root_metadata
        )
        unpermitted = self._run_coverage_permit_check(
            coverage_permit_plan(None), requirements_text=requirements, root_metadata=root_metadata
        )

        self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
        self.assertIn("requirement-ids=not-required(one-work-item-of-3)", accepted.stdout)
        self.assertNotEqual(unpermitted.returncode, 0, unpermitted.stdout + unpermitted.stderr)
        self.assertIn("trace.coverage[AC-2] (status 'deferred'): missing permit", unpermitted.stderr)
        self.assertNotIn("every requirement id", unpermitted.stderr)

    def test_build_artifact_check_rejects_a_permit_that_quotes_the_requirement_itself(self) -> None:
        result = self._run_coverage_permit_check(coverage_permit_plan("after merge the alerts auto-close."[6:]))
        # "merge the alerts auto-close." is in the requirements and hands nothing off.
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("does not hand the requirement off", result.stderr)

    def test_build_artifact_check_retries_a_bead_read_and_reports_no_verdict_not_a_failed_artifact(self) -> None:
        recovered = self._run_coverage_permit_check(
            coverage_permit_plan(COVERAGE_PERMIT_QUOTE),
            bead_errors={"root.error": "dolt circuit breaker is open\n", "root.flaky": "2"},
        )
        self.assertEqual(recovered.returncode, 0, recovered.stdout + recovered.stderr)
        self.assertIn("build-artifact-check: INFRA gc bd show root failed: dolt circuit breaker is open", recovered.stderr)
        self.assertIn("retrying with backoff for up to 30s", recovered.stderr)

        down = self._run_coverage_permit_check(
            coverage_permit_plan(COVERAGE_PERMIT_QUOTE),
            bead_errors={"loop.error": "events: lock timed out\n", "loop.flaky": "100000"},
            extra_env={"BUILD_ARTIFACT_INFRA_BUDGET_SECONDS": "1"},
        )
        self.assertEqual(down.returncode, 75, down.stdout + down.stderr)
        self.assertIn("INFRA no verdict: gc bd show loop kept failing: events: lock timed out", down.stderr)
        self.assertNotIn("failed validation", down.stderr)

        # The parent workflow's beads are read through the same retry.
        parent_down = self._run_coverage_permit_check(
            coverage_permit_plan(COVERAGE_PERMIT_QUOTE),
            root_metadata={},
            parent_root_metadata={"gc.build.requirements_path": "<requirements>"},
            bead_errors={"drain.error": "i/o timeout\n", "drain.flaky": "100000"},
            extra_env={"BUILD_ARTIFACT_INFRA_BUDGET_SECONDS": "1"},
        )
        self.assertEqual(parent_down.returncode, 75, parent_down.stdout + parent_down.stderr)

        missing = self._run_build_artifact_check({}, "gone")
        self.assertEqual(missing.returncode, 1, missing.stdout + missing.stderr)
        self.assertIn("bead gone does not exist", missing.stderr)

    def test_build_artifact_check_default_retry_budget_is_unbounded_under_the_controller_and_45s_by_hand(self) -> None:
        # The dispatcher counts an exit code as a failed attempt and a check
        # still running at its timeout as "could not run". The script cannot
        # know its check's timeout (2m, 5m, 20m), so under the controller
        # (GC_ITERATION set) it has no budget of its own.
        down = {"loop.error": "events: lock timed out\n", "loop.flaky": "100000"}
        no_budget = {"BUILD_ARTIFACT_INFRA_BUDGET_SECONDS": ""}
        for name, env, announced in (
            ("controller", {**no_budget, "GC_ITERATION": "1"}, "retrying with backoff until the check times out; the controller then runs the check again without counting a failed attempt"),
            ("by hand", {**no_budget, "GC_ITERATION": ""}, "retrying with backoff for up to 45s"),
        ):
            with self.subTest(name):
                with self.assertRaises(subprocess.TimeoutExpired) as caught:
                    self._run_coverage_permit_check(
                        coverage_permit_plan(COVERAGE_PERMIT_QUOTE), bead_errors=down, extra_env=env, timeout=6
                    )
                stderr = caught.exception.stderr or b""
                stderr = stderr.decode("utf-8") if isinstance(stderr, bytes) else stderr
                self.assertIn("INFRA gc bd show loop failed: events: lock timed out", stderr)
                self.assertIn(announced, stderr)
                self.assertNotIn("INFRA no verdict", stderr)

    def test_preflight_evidence_check_passes_no_verdict_through_unchanged(self) -> None:
        # review.write-report runs preflight-evidence-valid.sh (20m timeout),
        # which chains the artifact gate. `|| exit 1` there turned a store
        # outage into a failed review attempt.
        result = self._run_build_artifact_check(
            {},
            "loop",
            bead_errors={"loop.error": "events: lock timed out\n", "loop.flaky": "100000"},
            extra_env={"BUILD_ARTIFACT_INFRA_BUDGET_SECONDS": "1"},
            check="preflight-evidence-valid.sh",
        )

        self.assertEqual(result.returncode, 75, result.stdout + result.stderr)
        self.assertIn("INFRA no verdict: gc bd show loop kept failing", result.stderr)

    def test_coverage_permit_stages_carry_the_switch_and_explain_the_rule(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]

        for (formula_name, step_id), doc in COVERAGE_PERMIT_STEPS.items():
            with self.subTest(formula=formula_name, step=step_id):
                formula = load_formula(root, formula_name)
                step = {node["id"]: node for node in formula["steps"]}[step_id]
                self.assertEqual(step["metadata"].get("gc.build.coverage_permits"), "required")
                # The switch is read by the artifact gate, directly or through
                # a script that chains it.
                self.assertIn(
                    pathlib.PurePosixPath(step["check"]["check"]["path"]).name,
                    {"build-artifact-valid.sh", "implementation-handoff-valid.sh"},
                )
                text = " ".join((root / "assets" / "workflows" / doc).read_text(encoding="utf-8").split())
                for fragment in (
                    "`permit`",
                    "word for word",
                    "gc-gdyaz",
                    "`status: blocked`",
                    # Ids come from the requirements file, and a permit must
                    # hand the requirement off.
                    "`AC-1`, `SCOPE-2`, `REQ-3`",
                    "out of scope, non-goals, open questions, background or verified",
                    # A conditional requirement that does not apply.
                    "`not_applicable`",
                    "own conditional clause",
                    "why the condition is false",
                    "hands the requirement off",
                    '"out of scope"',
                    "own statement",
                    "is not a permit",
                ):
                    self.assertIn(fragment, text, f"{doc} must explain coverage permits ({fragment})")
                self.assertNotIn("the text of the work item", text)

        # No other producer stage enforces permits without telling its worker.
        for path in sorted((root / "formulas").glob("*.formula.toml")):
            formula = tomllib.loads(path.read_text(encoding="utf-8"))
            for step in formula.get("steps", []):
                if (step.get("metadata") or {}).get("gc.build.coverage_permits"):
                    self.assertIn((formula["formula"], step["id"]), COVERAGE_PERMIT_STEPS)

    def test_plan_stage_tells_the_author_how_to_account_for_each_requirement(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        plan = (root / "assets" / "workflows" / "build-from-plan-base" / "plan.md").read_text(encoding="utf-8")
        skill = (root / "skills" / "mayor" / "SKILL.md").read_text(encoding="utf-8")

        for fragment in (
            "Account for every requirement.",
            "`trace.upstream[].ids`",
            "`{{requirements_path}}`",
            "A requirement already satisfied on the base branch",
            "A plan that is not\n  approved needs no permits.",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, plan)
        self.assertIn("State hand-offs in the requirements themselves.", skill)
        self.assertIn("`permit`", skill)
        self.assertIn("in words the build gate recognises", skill)
        self.assertIn("the gate takes the ids from\nthe requirements file", skill)
        self.assertIn("`AC-<n>`, `SCOPE-<n>` or `REQ-<n>`", skill)
        self.assertIn("Write a conditional requirement with its condition first", skill)
        self.assertIn("A conditional requirement (\"If only the test is wrong: ...\") whose condition\n  does not hold is `not_applicable`", plan)
        # Every hand-off phrase the docs teach is one the validator accepts.
        spec = importlib.util.spec_from_file_location(
            "validate_build_artifact_for_docs", root / "assets" / "scripts" / "validate_build_artifact.py"
        )
        validator = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = validator  # dataclasses resolve the module by name
        self.addCleanup(sys.modules.pop, spec.name, None)
        spec.loader.exec_module(validator)
        taught = {
            "plan.md": (
                " ".join(plan.split()),
                ("post-merge", "after merge", "next round", "follow-up bead", "out of scope", "not in this work",
                 "do not touch", "mayor-owned", "the mayor checks", "Jon's decision", "deferred", "blocked on"),
            ),
            "SKILL.md": (
                " ".join(skill.split()),
                ("post-merge", "after merge", "next round", "out of scope", "not in this work", "follow-up bead",
                 "separate bead", "mayor-owned", "the mayor checks", "Jon's decision", "deferred"),
            ),
        }
        for doc, (text, phrases) in taught.items():
            for phrase in phrases:
                with self.subTest(doc=doc, phrase=phrase):
                    self.assertIn(f'"{phrase}"', text)
                    self.assertTrue(validator.permit_cue(validator.normalize_permit_text(phrase)), phrase)
        for phrase in validator.PERMIT_CUE_EXAMPLES.replace('"', "").split(", "):
            with self.subTest(example=phrase):
                self.assertTrue(validator.permit_cue(validator.normalize_permit_text(phrase)), phrase)

    def test_review_report_prompt_writes_to_the_rig_root(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        prompt = (root / "assets" / "workflows" / "review" / "write-report.md").read_text(
            encoding="utf-8"
        )

        for fragment in (
            "GC_RIG_ROOT",
            "per-bead worktree",
            "gc.build.review_report_path={{report_path}}",
            "or `$GC_WORK_DIR`",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, prompt)

    def test_bmad_story_development_emits_base_check_verdict(self) -> None:
        gascity_root = pathlib.Path(__file__).resolve().parents[1]
        bmad_root = gascity_root.parent / "bmad"

        for formula_name, step_id in (
            ("bmad-story-development", "implement"),
            ("bmad-story-development-item", "implement-item"),
        ):
            with self.subTest(formula=formula_name):
                formula = load_formula(bmad_root, formula_name)
                step = next(step for step in formula["steps"] if step["id"] == step_id)
                self.assertEqual(
                    step["check"]["check"]["path"],
                    "../assets/scripts/checks/implementation-review-approved.sh",
                )

        story_root = bmad_root / "assets" / "workflows" / "bmad-story-development"
        setup_text = (story_root / "setup-bmad-story-development.md").read_text(encoding="utf-8")
        self.assertIn("gc.outcome=pass", setup_text)

        apply_text = (story_root / "apply-story-findings.md").read_text(encoding="utf-8")
        self.assertIn("bmad_story.verdict=done", apply_text)
        self.assertIn("bmad_story.verdict=iterate", apply_text)
        self.assertIn("bmad_story.report_path=<fix summary path>", apply_text)
        self.assertIn("code_review.verdict=done", apply_text)
        self.assertIn("code_review.verdict=iterate", apply_text)
        self.assertIn("code_review.report_path=<fix summary path>", apply_text)

    def test_implementation_review_check_takes_newest_verdict_not_highest_id(self) -> None:
        """`| last` in the verdict extractors has to mean newest, not highest id.

        gmol dedupes the four status legs with `unique_by(.id)`, and jq's
        unique_by sorts — so without a re-sort the union arrives in bead-id
        order and this gate's `| last` picks a verdict by id hash. Here the
        stale `iterate` sorts after the newer `done`, so an already-approved
        review would loop until Ralph ran out of attempts: the exact symptom
        the federating-reader fix was written to end, re-entering by ordering
        rather than by starvation.
        """
        show_json = json.dumps(
            [{"id": "loop", "metadata": {"gc.root_bead_id": "root", "gc.attempt": "1"}}]
        )

        def member(bead_id: str, updated: str, verdict: str) -> dict:
            return {
                "id": bead_id,
                "updated_at": updated,
                "metadata": {
                    "gc.root_bead_id": "root",
                    "gc.attempt": "1",
                    "code_review.verdict": verdict,
                    "code_review.report_path": f"/reports/{bead_id}.md",
                },
            }

        # "gcg-zzz" sorts last by id but carries the OLDER verdict.
        list_json = json.dumps(
            [
                member("gcg-aaa", "2026-08-13T03:00:00Z", "done"),
                member("gcg-zzz", "2026-08-13T01:00:00Z", "iterate"),
            ]
        )
        result = self._run_implementation_review_check(show_json=show_json, list_json=list_json)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_design_review_check_unions_every_status_leg(self) -> None:
        """The verdict usually lands on a bead the review just closed.

        `gc ready` takes exactly one --status, so the gate queries open,
        in_progress, blocked and closed and unions the results. Drop any leg and
        a verdict parked in that state disappears — which is the original bug:
        the gate reports a member set it could not actually read, and Ralph
        iterates until it runs out of attempts. Pin the closed leg specifically,
        because that is where an approval comes to rest.
        """
        root = pathlib.Path(__file__).resolve().parents[1]
        script = root / "assets" / "scripts" / "checks" / "design-review-approved.sh"

        with tempfile.TemporaryDirectory() as td:
            tmp = pathlib.Path(td)
            bin_dir = tmp / "bin"
            bin_dir.mkdir()
            write_check_gc_stub(bin_dir)

            show_json = tmp / "show.json"
            list_json = tmp / "list.json"
            show_json.write_text(
                json.dumps(
                    [{"id": "loop", "metadata": {"gc.root_bead_id": "root", "gc.attempt": "1"}}]
                ),
                encoding="utf-8",
            )
            list_json.write_text(
                json.dumps(
                    [
                        {
                            "id": "approved-and-closed",
                            "status": "closed",
                            "metadata": {
                                "gc.root_bead_id": "root",
                                "gc.attempt": "1",
                                "gc.continuation_group": "design-review-fixes",
                                "design_review.verdict": "done",
                            },
                        }
                    ]
                ),
                encoding="utf-8",
            )

            env = {
                **os.environ,
                "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                "BD_SHOW_JSON": str(show_json),
                "BD_LIST_JSON": str(list_json),
                "GC_BEAD_ID": "loop",
            }
            result = subprocess.run(
                [str(script)], env=env, text=True, capture_output=True, check=False
            )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Design review approved", result.stdout)

    def test_design_review_check_scopes_verdict_to_current_loop(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        script = root / "assets" / "scripts" / "checks" / "design-review-approved.sh"

        with tempfile.TemporaryDirectory() as td:
            tmp = pathlib.Path(td)
            bin_dir = tmp / "bin"
            bin_dir.mkdir()
            write_check_gc_stub(bin_dir)

            show_json = tmp / "show.json"
            list_json = tmp / "list.json"
            show_json.write_text(
                """[
  {
    "id": "loop",
    "metadata": {
      "gc.root_bead_id": "root",
      "gc.attempt": "1",
      "gc.step_ref": "requirements.superpowers-brainstorming-loop.iteration.1"
    }
  }
]""",
                encoding="utf-8",
            )
            list_json.write_text(
                """[
  {
    "id": "current-loop-feedback",
    "metadata": {
      "gc.root_bead_id": "root",
      "gc.attempt": "1",
      "gc.scope_ref": "requirements.superpowers-brainstorming-loop.iteration.1",
      "gc.continuation_group": "design-review-fixes",
      "design_review.verdict": "iterate"
    }
  },
  {
    "id": "old-loop-approval",
    "metadata": {
      "gc.root_bead_id": "root",
      "gc.attempt": "1",
      "gc.scope_ref": "plan-review.superpowers-plan-review-loop.iteration.1",
      "gc.continuation_group": "design-review-fixes",
      "design_review.verdict": "done"
    }
  }
]""",
                encoding="utf-8",
            )

            env = {
                **os.environ,
                "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                "BD_SHOW_JSON": str(show_json),
                "BD_LIST_JSON": str(list_json),
                "GC_BEAD_ID": "loop",
            }
            result = subprocess.run(
                [str(script)],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("needs another pass", result.stdout)

    def test_design_review_check_finds_verdict_from_logical_loop_root(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        script = root / "assets" / "scripts" / "checks" / "design-review-approved.sh"

        with tempfile.TemporaryDirectory() as td:
            tmp = pathlib.Path(td)
            bin_dir = tmp / "bin"
            bin_dir.mkdir()
            write_check_gc_stub(bin_dir)

            show_json = tmp / "show.json"
            list_json = tmp / "list.json"
            show_json.write_text(
                """[
  {
    "id": "loop-root",
    "metadata": {
      "gc.root_bead_id": "root",
      "gc.step_id": "requirements.superpowers-design-approval-loop",
      "gc.step_ref": "superpowers-build.requirements.superpowers-design-approval-loop"
    }
  }
]""",
                encoding="utf-8",
            )
            list_json.write_text(
                """[
  {
    "id": "unrelated-plan-approval",
    "updated_at": "2026-06-08T09:40:00Z",
    "metadata": {
      "gc.root_bead_id": "root",
      "gc.attempt": "1",
      "gc.ralph_step_id": "plan-review.superpowers-plan-review-loop",
      "gc.scope_ref": "plan-review.superpowers-plan-review-loop.iteration.1",
      "design_review.verdict": "done"
    }
  },
  {
    "id": "design-review-feedback",
    "updated_at": "2026-06-08T09:41:00Z",
    "metadata": {
      "gc.root_bead_id": "root",
      "gc.attempt": "1",
      "gc.ralph_step_id": "requirements.superpowers-design-approval-loop",
      "gc.scope_ref": "requirements.superpowers-design-approval-loop.iteration.1",
      "design_review.verdict": "iterate"
    }
  },
  {
    "id": "design-approval",
    "updated_at": "2026-06-08T09:42:00Z",
    "metadata": {
      "gc.root_bead_id": "root",
      "gc.attempt": "1",
      "gc.ralph_step_id": "requirements.superpowers-design-approval-loop",
      "gc.scope_ref": "requirements.superpowers-design-approval-loop.iteration.1",
      "design_review.verdict": "done"
    }
  }
]""",
                encoding="utf-8",
            )

            env = {
                **os.environ,
                "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                "BD_SHOW_JSON": str(show_json),
                "BD_LIST_JSON": str(list_json),
                "GC_BEAD_ID": "loop-root",
            }
            result = subprocess.run(
                [str(script)],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Design review approved", result.stdout)

    def test_design_review_check_finds_verdict_from_child_loop_member(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        script = root / "assets" / "scripts" / "checks" / "design-review-approved.sh"

        with tempfile.TemporaryDirectory() as td:
            tmp = pathlib.Path(td)
            bin_dir = tmp / "bin"
            bin_dir.mkdir()
            write_check_gc_stub(bin_dir)

            show_json = tmp / "show.json"
            list_json = tmp / "list.json"
            show_json.write_text(
                """[
  {
    "id": "design-approval-child",
    "metadata": {
      "gc.root_bead_id": "root",
      "gc.attempt": "1",
      "gc.step_id": "requirements.confirm-design-approval",
      "gc.step_ref": "requirements.superpowers-design-approval-loop.iteration.1.requirements.confirm-design-approval",
      "gc.scope_ref": "requirements.superpowers-design-approval-loop.iteration.1"
    }
  }
]""",
                encoding="utf-8",
            )
            list_json.write_text(
                """[
  {
    "id": "design-approval-child",
    "updated_at": "2026-06-08T09:42:00Z",
    "metadata": {
      "gc.root_bead_id": "root",
      "gc.attempt": "1",
      "gc.ralph_step_id": "requirements.superpowers-design-approval-loop",
      "gc.scope_ref": "requirements.superpowers-design-approval-loop.iteration.1",
      "design_review.verdict": "done"
    }
  }
]""",
                encoding="utf-8",
            )

            env = {
                **os.environ,
                "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                "BD_SHOW_JSON": str(show_json),
                "BD_LIST_JSON": str(list_json),
                "GC_BEAD_ID": "design-approval-child",
            }
            result = subprocess.run(
                [str(script)],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Design review approved", result.stdout)

    def test_superpowers_plan_review_loop_has_single_verdict_owner(self) -> None:
        packs_root = pathlib.Path(__file__).resolve().parents[2]
        setup = (
            packs_root
            / "superpowers"
            / "assets"
            / "workflows"
            / "superpowers-plan-review"
            / "{target}.setup-superpowers-plan-review.md"
        ).read_text(encoding="utf-8")
        review = (
            packs_root
            / "superpowers"
            / "assets"
            / "workflows"
            / "superpowers-plan-review"
            / "{target}.plan-document-review.md"
        ).read_text(encoding="utf-8")
        apply = (
            packs_root
            / "superpowers"
            / "assets"
            / "workflows"
            / "superpowers-plan-review"
            / "{target}.apply-plan-feedback.md"
        ).read_text(encoding="utf-8")
        finalize = (
            packs_root
            / "superpowers"
            / "assets"
            / "workflows"
            / "superpowers-plan-review"
            / "{target}.md"
        ).read_text(encoding="utf-8")

        self.assertNotIn("design_review.verdict=", review)
        self.assertIn("design_review.review_verdict", review)
        self.assertIn("design_review.verdict=done|iterate", apply)
        self.assertIn("gc.outcome=pass", apply)

        self.assertIn("plan-review-context.md", setup)
        self.assertIn("plan-review-report.md", setup)
        self.assertIn("plan-review-apply-summary.md", setup)
        self.assertIn("gc.build.plan_review_context_path", setup)
        self.assertIn("gc.build.plan_review_report_path", setup)
        self.assertIn("gc.build.plan_review_apply_summary_path", setup)
        self.assertIn("gc.build.plan_review_context_path", review)
        self.assertIn("gc.build.plan_review_report_path", review)
        self.assertIn("gc.build.plan_review_apply_summary_path", apply)
        self.assertIn("gc.build.plan_review_status=approved", finalize)
        self.assertIn("gc.build.plan_review_approved_at", finalize)
        self.assertIn("gc.build.plan_review_report_path", finalize)
        self.assertIn("gc.build.plan_review_apply_summary_path", finalize)
        self.assertIn("gc.build.plan_review_status=failed", finalize)

    def test_superpowers_code_review_loop_has_single_verdict_owner(self) -> None:
        packs_root = pathlib.Path(__file__).resolve().parents[2]
        workflow_dir = (
            packs_root
            / "superpowers"
            / "assets"
            / "workflows"
            / "superpowers-code-review"
        )
        expansion_formula = tomllib.loads(
            (
                packs_root
                / "superpowers"
                / "formulas"
                / "superpowers-code-review.formula.toml"
            ).read_text(encoding="utf-8")
        )
        review_formula = tomllib.loads(
            (
                packs_root
                / "superpowers"
                / "formulas"
                / "superpowers-review.formula.toml"
            ).read_text(encoding="utf-8")
        )
        setup = (workflow_dir / "{target}.setup-superpowers-code-review.md").read_text(
            encoding="utf-8"
        )
        request = (workflow_dir / "{target}.request-code-review.md").read_text(
            encoding="utf-8"
        )
        gap = (workflow_dir / "{target}.gap-analysis-review.md").read_text(
            encoding="utf-8"
        )
        process = (workflow_dir / "{target}.process-code-review.md").read_text(
            encoding="utf-8"
        )
        finalize = (workflow_dir / "{target}.md").read_text(encoding="utf-8")

        self.assertIn("code-review-context.md", setup)
        self.assertIn("implementation-review-report.md", setup)
        self.assertIn("gap-analysis-report.md", setup)
        self.assertIn("review-fix-summary.md", setup)
        self.assertIn("gc.build.code_review_context_path", setup)
        self.assertIn("gc.build.code_review_report_path", setup)
        self.assertIn("gc.build.gap_analysis_report_path", setup)
        self.assertIn("gc.build.review_fix_summary_path", setup)
        self.assertIn("implementation_convoy_id: not provided", setup)
        self.assertIn("Do not invent an external convoy", setup)
        self.assertIn("per-bead worktree", setup)

        self.assertIn("code_review.review_verdict", request)
        self.assertIn("code_review.review_report_path", request)
        self.assertIn("valid for `gc.build.review.v1`", request)
        self.assertIn("schema: gc.build.review.v1", request)
        self.assertIn("producer:", request)
        self.assertIn("stage: request-code-review", request)
        self.assertIn("| ID | Status |", request)
        self.assertIn("Use only schema\nallowed coverage statuses", request)
        self.assertIn("For `status: changes_required`, use\n`blocked`", request)
        self.assertIn("include\n`rationale: <why this id is blocked>`", request)
        self.assertIn("not use `violated`, `resolved`, `approved`, or `changes_required`", request)
        self.assertNotIn("code_review.verdict=done", request)
        self.assertNotIn("code_review.report_path=<", request)

        self.assertIn("code_review.gap_verdict", gap)
        self.assertIn("code_review.gap_report_path", gap)
        self.assertIn("valid for `gc.build.review.v1`", gap)
        self.assertIn("schema: gc.build.review.v1", gap)
        self.assertIn("stage: gap-analysis-review", gap)
        self.assertIn("| ID | Status |", gap)
        self.assertIn("include\n`rationale: <why this id is blocked>`", gap)
        self.assertIn("not use `violated`, `resolved`, `approved`, or `changes_required`", gap)
        self.assertNotIn("code_review.verdict=done", gap)
        self.assertNotIn("code_review.report_path=<", gap)

        for reviewer_name, reviewer in (("request", request), ("gap", gap)):
            with self.subTest(reviewer=reviewer_name):
                self.assertIn("Initial-review baseline", reviewer)
                self.assertIn("highest numeric `gc.attempt`", reviewer)
                self.assertIn("gc.build.review_fix_summary_path", reviewer)
                self.assertIn("fixed implementation worktree", reviewer)
                self.assertIn("must not issue an `iterate` verdict merely", reviewer)

        self.assertIn("may be intentionally absent", gap)
        self.assertIn("must not by itself cause `iterate`", gap)
        self.assertIn("implementation_convoy_id: not provided", gap)

        self.assertIn("code_review.verdict=done|iterate", process)
        self.assertIn("code_review.report_path=<review fix summary path>", process)
        self.assertIn("Use `covered` for resolved\nfindings", process)
        self.assertIn("Include `rationale: <why this id is not covered>`", process)
        self.assertIn("gc.build.code_review_status=approved", process)
        self.assertIn("gc.build.code_review_status=draft", process)
        self.assertIn("non-blocking for this standalone review", process)
        self.assertIn("implementation_convoy_id: not provided", process)
        self.assertIn("must not self-approve its own remediation", process)
        self.assertIn("next attempt must independently re-review", process)

        self.assertIn("gc.build.code_review_status=approved", finalize)
        self.assertIn("gc.build.code_review_approved_at", finalize)
        self.assertIn("gc.build.code_review_status=failed", finalize)

        artifact_keys = (
            "gc.build.code_review_report_path,"
            "gc.build.review_report_path,"
            "gc.var.report_path"
        )
        self.assertEqual(
            expansion_formula["vars"]["artifact_path_keys"]["default"],
            artifact_keys,
        )
        write_report_step = next(
            step
            for step in review_formula["steps"]
            if step["id"] == "write-report"
        )
        self.assertEqual(
            write_report_step["metadata"]["gc.build.artifact_path_keys"],
            artifact_keys,
        )
        self.assertEqual(
            write_report_step["expand_vars"]["artifact_path_keys"],
            artifact_keys,
        )



REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
PACK_CHECK_ASSET_PREFIX = "../assets/scripts/checks/"
MATERIALIZED_CHECK_PREFIX = ".gc/scripts/checks/"


def _repo_packs() -> dict[str, pathlib.Path]:
    return {
        pack_toml.parent.name: pack_toml.parent
        for pack_toml in sorted(REPO_ROOT.glob("*/pack.toml"))
    }


def _pack_layer_roots(pack_dir: pathlib.Path) -> list[pathlib.Path]:
    """The pack's own dir followed by every pack it imports (local sources)."""
    roots = [pack_dir]
    data = tomllib.loads((pack_dir / "pack.toml").read_text(encoding="utf-8"))
    for spec in (data.get("imports") or {}).values():
        source = spec.get("source", "") if isinstance(spec, dict) else ""
        if source.startswith("."):
            imported = (pack_dir / source).resolve()
            if (imported / "pack.toml").is_file():
                roots.append(imported)
    return roots


def _formula_check_paths(steps: list[dict], out: list[tuple[str, str]]) -> None:
    for step in steps or []:
        check = (step.get("check") or {}).get("check") or {}
        if check.get("path"):
            out.append((step.get("id", "?"), check["path"]))
        _formula_check_paths(step.get("children") or [], out)
        _formula_check_paths((step.get("loop") or {}).get("body") or [], out)


class PackCheckPathContractTests(unittest.TestCase):
    """gc-yrouy: formula gates must run the pinned pack's check scripts.

    `.gc/scripts/checks/<name>.sh` is resolved by the controller against the
    rig/city root, where only hand-copied snapshots live (gc never
    materializes pack assets there), so every pack change to a check script
    was silently ignored. gc's formula parser rewrites only the
    `../assets/scripts/checks/<name>.sh` form to the highest-priority formula
    layer that ships the script, which follows every repin.
    """

    def test_no_pack_formula_or_prompt_references_materialized_check_scripts(self) -> None:
        offenders = []
        for pack_name, pack_dir in _repo_packs().items():
            for pattern in ("formulas/**/*.toml", "assets/**/*.md", "assets/**/*.toml"):
                for path in sorted(pack_dir.glob(pattern)):
                    for lineno, line in enumerate(
                        path.read_text(encoding="utf-8").splitlines(), start=1
                    ):
                        if MATERIALIZED_CHECK_PREFIX in line or ("cp -R" in line and ".gc/scripts" in line):
                            offenders.append(f"{path.relative_to(REPO_ROOT)}:{lineno}")
        self.assertEqual(
            offenders,
            [],
            "formula gates and prompts must use the layer-resolved "
            f"{PACK_CHECK_ASSET_PREFIX}<name>.sh form, not {MATERIALIZED_CHECK_PREFIX}",
        )

    def test_every_formula_check_path_resolves_to_a_shipped_executable_script(self) -> None:
        checked = 0
        for pack_name, pack_dir in _repo_packs().items():
            layers = _pack_layer_roots(pack_dir)
            for formula_path in sorted((pack_dir / "formulas").glob("*.toml")):
                formula = tomllib.loads(formula_path.read_text(encoding="utf-8"))
                paths: list[tuple[str, str]] = []
                _formula_check_paths(formula.get("steps") or [], paths)
                _formula_check_paths(formula.get("template") or [], paths)
                for step_id, raw in paths:
                    checked += 1
                    with self.subTest(pack=pack_name, formula=formula_path.name, step=step_id):
                        self.assertTrue(
                            raw.startswith(PACK_CHECK_ASSET_PREFIX),
                            f"check path {raw!r} is not layer-resolved",
                        )
                        rel = raw[len("../assets/"):]
                        shipped = [
                            layer / "assets" / rel
                            for layer in layers
                            if (layer / "assets" / rel).is_file()
                        ]
                        self.assertTrue(shipped, f"no layer ships {raw!r} (layers: {layers})")
                        self.assertTrue(
                            os.access(shipped[0], os.X_OK), f"{shipped[0]} is not executable"
                        )
        self.assertGreater(checked, 70)

    def test_build_artifact_check_from_pack_layer_resolves_relative_path_under_ralph_env(self) -> None:
        # Reproduces internal/dispatch/ralph.go runRalphCheck: the parser has
        # rewritten the check path to <pack-cache>/gascity/assets/scripts/checks,
        # cmd.Dir is the store root, and the env is the ConditionEnv whitelist
        # (GC_STORE_PATH / GC_CITY*; no GC_RIG_ROOT, GC_BEADS_SCOPE_ROOT or
        # GC_DIR; GC_WORK_DIR only when the bead inherits a work_dir).
        for label, with_work_dir in (("no-work-dir", False), ("per-bead-work-dir", True)):
            with self.subTest(case=label), tempfile.TemporaryDirectory() as td:
                result, artifact = self._run_pack_layer_build_artifact_check(
                    pathlib.Path(td), with_work_dir=with_work_dir
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(f"path={artifact}", result.stdout)

    def test_build_artifact_check_from_pack_layer_uses_pack_schemas(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            result, _ = self._run_pack_layer_build_artifact_check(
                pathlib.Path(td), with_work_dir=False, schema="gc.build.review.v1"
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("schema=gc.build.review.v1", result.stdout)

    def test_manual_check_command_resolves_last_layer_that_ships_the_script(self) -> None:
        # Mirrors formula.Parser.winningAssetPath: search paths are ordered
        # lowest -> highest priority and the last layer that ships the asset wins.
        with tempfile.TemporaryDirectory() as td:
            tmp = pathlib.Path(td)
            layers = []
            for name, ships in (("low", True), ("gascity", True), ("city-local", False)):
                formulas = tmp / name / "formulas"
                formulas.mkdir(parents=True)
                if ships:
                    script = tmp / name / "assets" / "scripts" / "checks" / "build-artifact-valid.sh"
                    script.parent.mkdir(parents=True)
                    script.write_text(f"#!/bin/sh\necho ran-{name} bead=$GC_BEAD_ID\n", encoding="utf-8")
                    script.chmod(0o755)
                layers.append(str(formulas))
            listing = tmp / "formula-list.json"
            listing.write_text(json.dumps({"search_paths": layers}), encoding="utf-8")
            bin_dir = tmp / "bin"
            bin_dir.mkdir()
            fake_gc = bin_dir / "gc"
            fake_gc.write_text(f"#!/bin/sh\ncat '{listing}'\n", encoding="utf-8")
            fake_gc.chmod(0o755)
            command = MANUAL_BUILD_ARTIFACT_CHECK_COMMAND.replace("<claimed-step-id>", "step-1")
            env = {
                **os.environ,
                "PATH": os.pathsep.join([str(bin_dir), str(pathlib.Path(sys.executable).parent), "/usr/bin", "/bin"]),
            }
            result = subprocess.run(
                ["bash", "-c", command], env=env, text=True, capture_output=True, check=False
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.strip(), "ran-gascity bead=step-1")

    def test_manual_check_prompts_use_the_layer_resolving_command(self) -> None:
        root = REPO_ROOT / "gascity" / "assets" / "workflows"
        for relative_path in (
            "do-work/implement.md",
            "do-work-item/implement-item.md",
            "implementation-base/implement.md",
            "implementation-item-base/implement-item.md",
            "implement/summarize.md",
            "build-base/summarize-implementation.md",
            "review/write-report.md",
        ):
            with self.subTest(asset=relative_path):
                self.assertIn(
                    MANUAL_BUILD_ARTIFACT_CHECK_COMMAND,
                    (root / relative_path).read_text(encoding="utf-8"),
                )

    def _run_pack_layer_build_artifact_check(
        self,
        tmp: pathlib.Path,
        *,
        with_work_dir: bool,
        schema: str = "gc.build.requirements.v1",
    ) -> tuple[subprocess.CompletedProcess, pathlib.Path]:
        source_pack = REPO_ROOT / "gascity"
        cached_pack = tmp / "gc-home" / "cache" / "repos" / "0123abcd" / "gascity"
        shutil.copytree(source_pack / "assets" / "scripts", cached_pack / "assets" / "scripts")
        shutil.copytree(source_pack / "schemas" / "build", cached_pack / "schemas" / "build")
        shutil.copy2(source_pack / "pack.toml", cached_pack / "pack.toml")
        check = cached_pack / "assets" / "scripts" / "checks" / "build-artifact-valid.sh"

        city = tmp / "city"
        store = tmp / "rig"
        (city / ".gc").mkdir(parents=True)
        (store / ".beads").mkdir(parents=True)
        if schema == "gc.build.review.v1":
            body, key = FormulaAssetTests._valid_review_artifact(), "gc.build.review_report_path"
        else:
            body, key = FormulaAssetTests._valid_requirements_artifact(), "gc.build.requirements_path"
        artifact = store / "plans" / "run-1" / "artifact.md"
        artifact.parent.mkdir(parents=True)
        artifact.write_text(body, encoding="utf-8")

        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        show_dir = tmp / "show"
        show_dir.mkdir()
        (show_dir / "loop.json").write_text(
            json.dumps([{"id": "loop", "metadata": {
                "gc.root_bead_id": "root",
                "gc.build.artifact_schema": schema,
                "gc.build.artifact_path_keys": key,
            }}]),
            encoding="utf-8",
        )
        (show_dir / "root.json").write_text(
            json.dumps([{"id": "root", "metadata": {key: "plans/run-1/artifact.md"}}]),
            encoding="utf-8",
        )
        fake_gc = bin_dir / "gc"
        fake_gc.write_text(
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            "if [ \"${1:-}\" = \"formula\" ]; then echo 'unexpected gc formula call' >&2; exit 3; fi\n"
            "while [ \"${1:-}\" != \"bd\" ]; do [ $# -gt 0 ] || exit 2; shift; done\n"
            "shift\n"
            "case \"$1\" in\n"
            "  show) cat \"" + str(show_dir) + "/$2.json\" ;;\n"
            "  *) exit 2 ;;\n"
            "esac\n",
            encoding="utf-8",
        )
        fake_gc.chmod(0o755)

        python_dir = pathlib.Path(sys.executable).parent
        env = {
            # convergence.ConditionEnv.Environ(): a whitelist, not os.environ.
            "PATH": os.pathsep.join([str(bin_dir), str(python_dir), "/usr/bin", "/bin"]),
            "HOME": str(city),
            "GC_HOME": str(tmp / "gc-home"),
            "TMPDIR": str(tmp),
            "BEADS_DIR": str(store / ".beads"),
            "GC_BEAD_ID": "loop",
            "GC_ITERATION": "1",
            "GC_WISP_ID": "",
            "GC_ITERATION_DURATION_MS": "0",
            "GC_CUMULATIVE_DURATION_MS": "0",
            "GC_MAX_ITERATIONS": "0",
            "GC_CITY": str(city),
            "GC_CITY_PATH": str(city),
            "GC_CITY_RUNTIME_DIR": str(city / ".gc" / "runtime"),
            "GC_STORE_PATH": str(store),
        }
        cwd = store
        if with_work_dir:
            work_dir = tmp / "worktrees" / "per-bead"
            work_dir.mkdir(parents=True)
            env["GC_WORK_DIR"] = str(work_dir)
            cwd = work_dir
        result = subprocess.run(
            [str(check)], cwd=cwd, env=env, text=True, capture_output=True, check=False
        )
        return result, artifact


if __name__ == "__main__":
    unittest.main()
