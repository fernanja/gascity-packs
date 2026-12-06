This is the `build-from-review-base` finalize stage.

Synthesize the continuation result from the prerequisite artifacts,
implementation evidence, review reports, fix attempts, drift checks, and
publish intent.

The final report must state which continuation entrypoint started the run and
which upstream stages were skipped because their approved artifacts already
existed. Include the requirements path, plan path, plan-review path when
available, decomposition path, implementation convoy ID when available,
implementation evidence, review verdict, remaining risk, publish
authorization, and next action.

Do not close the workflow root with `gc.outcome=pass` when an earlier build
step stopped the build, the review verdict is `blocked` or `changes_required`,
any implementation drain failed, required implementation evidence is missing,
or `gc.build.repair_status` is anything other than `not_needed` or `approved`
(`running` means a fix loop was launched and `decide-repair` never recorded
its outcome: blocked, not passed).
In those cases, write a final report with `status: blocked`, record
`gc.outcome=fail`, `gc.build.status=blocked`, `gc.failure_class` with the
machine-readable reason, and preserve restart metadata such as
`gc.restart.entrypoint`, `gc.restart.reason`, and the relevant artifact paths
on the workflow root.

Only record a passing terminal outcome on the workflow root when all
prerequisite artifacts exist, implementation evidence is present, review is
approved, and repair status is `not_needed` or `approved`.

**When an earlier step stopped the build.** The build steps before this one
sit in two scopes: planning (everything before the implementation drain) and
review (`prepare-review`, `review`, `repair-review`, `decide-repair`). When a planning step
closes with a failed outcome, the engine skips the rest of planning, the drain
closes without running, `prepare-review` ends the review scope, and this step
runs next. When `prepare-review` or `review` fails, the engine skips what is
left of the review scope. This step can therefore start with whole stages
never run: no approved plan review, no decomposition, no implementation, no
review. That is the expected shape of a stopped build. Do not run or repair
the skipped stages, and do not report a skipped stage's missing artifact as
the cause. In the final report, list under `trace.upstream` only the artifacts
that exist, and give each requirement the build did not deliver the coverage
status `blocked`.

Read the workflow root before writing anything. If it already carries a
`gc.failure_class` or a `gc.restart.entrypoint`, a step recorded the stop: a
`prepare-*` gate, `plan-review`, `repair-review`, or `decide-repair`
(`gc.build.blocked_step` names it). Keep the recorded `gc.failure_class`, `gc.restart.entrypoint`, and
`gc.restart.reason` exactly as recorded, and add `gc.build.status=blocked` when
it is missing. Never replace them with a later symptom such as missing
implementation evidence: the first stop is the cause, and its entrypoint is
where the build restarts (gc-2ua7i: a build stopped by a rejected plan ended
with `gc.restart.entrypoint=build-from-review`).

Only when the root carries neither value did no step record the stop: a
checked stage ran out of attempts, or a step closed failed without recording.
Record the stop here, from the first stage in build order that has no valid
result:

| First stage with no valid result | `gc.failure_class` | `gc.restart.entrypoint` |
| --- | --- | --- |
| requirements artifact | `requirements_artifact_invalid` | `build-from-requirements` |
| plan artifact | `plan_artifact_invalid` | `build-from-plan` |
| plan review (missing or not approved) | `plan_review_not_approved` | `build-from-plan` |
| decomposition artifact or implementation convoy | `decomposition_artifact_invalid` | `build-from-decompose` |
| implementation evidence | `implementation_evidence_missing` | `build-from-convoy` |
| review report | `review_artifact_invalid` | `build-from-review` |

## Final report shape

The final report is a `gc.build.final-report.v1` artifact: Markdown with YAML
front matter, mapping objects (never `workflow: build-from-plan`), and the
coverage in BOTH forms the validator reads, which must match entry for entry:

```markdown
---
schema: gc.build.final-report.v1
workflow: {id: <workflow-root-id>, formula: <root workflow formula>}
methodology: {pack: gascity, name: <root workflow formula>}
producer: {formula: <root workflow formula>, stage: finalize, attempt: <positive integer>}
status: approved   # or blocked
trace:
  upstream:
    - {path: <requirements path>, hash: sha256:<digest>, ids: [REQ-1, AC-2]}
    - {path: <review report path>, hash: sha256:<digest>}
  coverage:
    - {id: REQ-1, status: covered}
    - {id: AC-2, status: blocked, rationale: <why the build did not deliver it>}
---

## Summary

## Outcome

## Coverage

| id | status |
| --- | --- |
| REQ-1 | covered |
| AC-2 | blocked |

## Artifacts

## Remaining Risks
```

The YAML `trace.coverage` list and the Markdown table are the same data twice
and MUST MATCH: the same ids, the same status strings, none missing and none
added (the validator compares them and reports `markdown coverage matrix
must match YAML coverage`). The table's header row must have an `id` column
and a `status` column, in that spelling (case does not matter, `| ID | Status |`
is the same header); a table headed `Requirement` or `Result` is not found at
all and the report fails with `markdown coverage matrix is missing`
(gc-u7am1s: two finalize retries on 2026-10-09/10; gc-d09g6: gcas-tdkr6s).
Do not add a second table that has both an `id` and a `status` column unless
it repeats exactly the same pairs. Coverage statuses are not artifact
statuses: `covered`, `not_applicable`, `deferred`, `blocked`, `out_of_scope`,
`superseded`; never `approved`. The required `##` sections are `Summary`,
`Outcome`, `Artifacts`, `Remaining Risks`, in that order.

Before closing this step, record the report path on the workflow root as
`gc.build.final_report_path` (`gc bd update "<workflow-root-id>"
--set-metadata "gc.build.final_report_path=<absolute path>"`), then run the
gate yourself from the launcher rig root (`gc.work_dir` on the workflow
root), with the same script the controller runs when this step closes:
`GC_BEAD_ID=<claimed-step-id> "$(gc formula list --json | python3 -c 'import json,os,sys; c=[os.path.join(os.path.dirname(p),"assets/scripts/checks/build-artifact-valid.sh") for p in json.load(sys.stdin)["search_paths"]]; print([p for p in c if os.path.isfile(p)][-1])')"`.
Fix every reported error in the report until it prints `build artifact
valid`: the validator's failures belong in this step's log, never in a later
step's or a human's (gc-d09g6).

When the root carries no `gc.work_dir`, the launcher rig root is the rig named by `gc.var.rig_name` on the root (`gc rig list --json` path), which is your session's `git rev-parse --show-toplevel`; use that and do not derive it from `--git-common-dir`.

**This step's own claimed bead.** The final report is this step's work
product. Once a final report that validates is written and the terminal
metadata is on the workflow root, close this bead with `gc.outcome=pass`:
`gc bd update "<claimed-step-id>" --set-metadata "gc.outcome=pass"`, then
`gc bd close "<claimed-step-id>" --reason "<concise reason>"`. That holds for a
`status: blocked` report as well. Do not close this bead with `gc.outcome=fail`
because the build is blocked: the artifact check counts a failed bead as a
failed attempt without reading the report, and the engine dispatches this step
again, up to three times, to write the same report (gc-2ua7i). The build still
fails. The workflow root closes `fail` from the failed scope and from the
publish step, which reads `gc.build.status` on the root. Close this bead with
`gc.outcome=fail` only when you could not write a valid final report at all.

Before recording a *failing* terminal outcome because `gc.build.repair_status`
is anything other than `not_needed`/`approved`, independently re-open the
artifact at `gc.build.review_report_path` and read its own verdict/status
field — do not trust `gc.build.repair_status` or `gc.build.review_verdict`
metadata alone. If that artifact's own verdict is `approved` with zero
unresolved findings, the metadata is stale or wrong: do not close as
`gc.outcome=fail`. Record `gc.failure_class=repair_status_contradicts_review`
instead, leave the workflow root open with a report explaining the
contradiction and citing both the metadata values and the artifact path/
verdict you read, and stop for decide-repair to reconcile rather than
finalizing on inconsistent inputs (this contradiction is exactly what shipped
as a false failure in gc-jxl5x: workflow root gcas-gigyfp).

Record terminal outcome metadata on the workflow root before closing so the
publish step can safely no-op, push, open a PR, or block with an explicit
reason without changing the workflow outcome. Do not blank, reset, or
otherwise touch `gc.build.review_subject_commit` -- the publish step trusts
it as the sole source of the approved commit (gc-ajt3i) and it must still
hold whatever value review/decide-repair last recorded against the approving
verdict.

Validating inputs: every artifact this step reads is validated with the
pinned validator's command line, never by eye and never with a guessed
entrypoint or schema id (gc-0dbwj9). The id is the `schema` field below, not
the file name, and the full table with the command is
`assets/workflows/artifact-validation.md` in the pinned pack:

| Artifact file | `--schema` id |
| --- | --- |
| `requirements.md` | `gc.build.requirements.v1` |
| `implementation-plan.md` | `gc.build.plan.v1` |
| `plan-review.md` | `gc.build.plan_review.v1` |
| `decomposition.md` | `gc.build.decomposition.v1` |
| `task-<bead-id>-summary.md`, `implementation-summary.md` | `gc.build.implementation-summary.v1` |
| `review.md`, re-review reports | `gc.build.review.v1` |
| `repair-summary-<step-id>.md` | `gc.build.repair-summary.v1` |
| `final-report.md`, `factory-run.md` | `gc.build.final-report.v1` |

```bash
uv run --with pyyaml python3 "$(gc formula list --json | python3 -c 'import json,os,sys; c=[os.path.join(os.path.dirname(p),"assets/scripts/validate_build_artifact.py") for p in json.load(sys.stdin)["search_paths"]]; print([p for p in c if os.path.isfile(p)][-1])')" --schema <id from the table> --path <artifact file>
```

Exit 0 (`{"ok": true}`) is valid; exit 1 prints one `error:` line naming the
first problem, which goes into the stop record verbatim.

Artifact validation: this stage is gated by `../assets/scripts/checks/build-artifact-valid.sh`, which validates the artifact recorded at `gc.build.final_report_path` against schema `gc.build.final-report.v1`. On repair attempts (`gc.attempt` greater than 1), read the validator errors from `gc.attempt_log` on the validation loop control bead (the dependent of this step bead) and repair the artifact in place instead of rewriting it. Two bounded repair attempts follow the first failure; exhausting them closes this stage with `gc.outcome=fail` and machine-readable validation errors that block downstream stages. Never ask questions in headless mode; record unresolved ambiguity inside the artifact. The schema id of this artifact is `gc.build.final-report.v1` (never the file name), and the validator's one entrypoint is its command line, run from the launcher rig root: `uv run --with pyyaml python3 "$(gc formula list --json | python3 -c 'import json,os,sys; c=[os.path.join(os.path.dirname(p),"assets/scripts/validate_build_artifact.py") for p in json.load(sys.stdin)["search_paths"]]; print([p for p in c if os.path.isfile(p)][-1])')" --schema gc.build.final-report.v1 --path <artifact file>`; it exits 0 with `{"ok": true}` or 1 with one `error:` line to fix. The file-to-schema-id table for every build artifact is `assets/workflows/artifact-validation.md` in the same pack layer as that script (gc-0dbwj9: operators guessed a `validate_artifact_text` entrypoint and a `plan-review` schema id; neither exists).
