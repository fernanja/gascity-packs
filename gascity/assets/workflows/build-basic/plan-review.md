Use the built-in Gas City `design-review` flow.

Run a plan review against the implementation plan. Treat required changes as blockers for decomposition; update the plan or capture the unresolved findings before closing this step.

Include a lightweight implementation readiness pass before decomposition:

- requirements traceability: every major plan task maps to acceptance criteria
- task boundaries: each task can become a clear implementation bead
- test commands: the plan names the focused proof commands or test strategy
- risk: risky files, migrations, public interfaces, and rollback concerns are
  explicit enough for an implementer

Check the requirements and the plan against the rig's product invariants
(gc-4asa1t; R19 shipped `isAccountType = row.level === 0` because a design
prompt said so and nothing checked it). Before the verdict, read the section
titled "Product Invariants" in the rig root `CLAUDE.md`. When the file or the
section is absent, say so in the review. Check both the requirements and the
plan against each invariant. A requirement or plan step that contradicts an
invariant is a `must-address` note naming the invariant and the conflicting
text, and the plan is corrected to follow the invariant: the invariant wins
over requirements text, design prompts and boards. When the conflict cannot be
resolved inside the plan (the requirements demand the violation), the verdict
is `changes_required` and you mail the mayor at once with both texts.

Reject an unmarked command (gc-pan2mo). Every shell command or local step
sequence the plan prescribes must carry a pointer to where it already runs or the
marker `[unrun]`. A command with neither is `changes_required`: name it and quote
the plan line. A plan whose `[unrun]` sequence an acceptance criterion depends on
and that first runs it in the last work item is a `must-address` note.

A decomposition or plan decision that overrides a per-item rule (the head commit
carries `[skip ci]`, one push per item) must name every gate that enforces that
rule, and whether the override passes it. An override with an unnamed gate is a
`must-address` note (gc-7ecy9q).

Treat a deferred requirement as a blocking finding. Go through every
requirement and acceptance criterion in the requirements artifact and find
where the plan delivers it. If the plan marks one as deferred, out of scope,
report-only, "later", or to be done by another stage, the verdict is
`changes_required` unless the requirements artifact itself permits that
deferral in so many words. Name the criterion and quote the plan sentence. A
criterion the plan never mentions is the same finding (gc-gdyaz: a plan
postponed a required check, the plan review approved it, and the code review
found the gap three hours later).

Check scope reachability: confirm every acceptance criterion can be met along
the plan's traced call path without breaking the requirements' scope
constraints (e.g. "no edits under X"). If a scope ban makes a criterion
unreachable, record a blocking finding naming the criterion, the ban, and the
call-path hop that needs the edit. Never approve around the conflict.

Treat an acceptance criterion with no observation method, or one the test
environment cannot observe with no stated alternative verification, as a
blocking finding.

A check, test or probe in the plan that cannot fail when the mechanism it
verifies is wrong is `must-address`, never `advisory`. It cannot fail when it
exercises only the path the mechanism itself implements (a checksum loop that
prints ok for a swapped archive; a crash-sweep probe that only runs when no
crash happened). Name the counter-case to add in the note: the input or state
for which the mechanism is wrong and the check must fail. Plan review rated
these advisory twice and both reached review as defects (native-verification
checksum loop, gcas-8kiek63 implementation-plan.md:247-251; test-slot crash
sweep probe, gcas-fip716u :270-273 and :401-404).

Re-run the plan's consumer searches. The plan lists, for every changed
interface, test id, selector, helper, CLI flag, file path or config key, all of
its consumers with the exact search command and its hit count. Re-run at least
one of those searches yourself, on the current base branch, and compare the hit
count. A count that differs, or a changed item that has no listed search, is a
`must-address` note that names the search and both counts.

Mark every specific, actionable note (e.g. "measure first", "X is the page's
responsibility") as `advisory` or `must-address`, and list the must-address
notes under `## Must-Address Notes` in the plan-review artifact (below).
Decomposition copies each one into its owning work item as a checklist item.

Always write the plan-review artifact, whatever the verdict: `plan-review.md`
under `{{artifact_root}}` (gc-4yvjm7: this step had no artifact gate, and a
plan review without its `## Requirement traceability` section failed the build
at finalize, after implementation and review had passed). Its YAML front
matter opens with `schema: gc.build.plan_review.v1` and carries `workflow`
(`id`: the workflow root bead id, `formula`), `producer` (`formula: build-basic`,
`stage: plan-review`, `attempt: <n>`), `reviewer` (`stage: plan-review`,
`bead_id`: this step bead), `plan` and `requirements` (each `path` and
`sha256`), `base` (`branch`, `commit`), `verdict`, `status` equal
to the verdict (`approved`, `questions`, `changes_required`, or `blocked`), and
`trace` with `upstream` (the plan and the requirements, each as `path` and
`hash: sha256:<sha256>`) and `coverage` (one `{id, status}` per requirement id
the requirements artifact defines: `covered` when the plan covers it, otherwise
`blocked` or `deferred` with a `rationale`). The body has the sections
`## Verdict`, `## Requirement traceability`, `## Coverage`, `## Findings`,
`## Must-Address Notes`, and `## Fix Handoff`, in that order; a section with
nothing to report says so and stays. `## Coverage` is the Markdown coverage
matrix the validator pairs with `trace.coverage`: a table whose header row has
an `id` and a `status` column, then one row per `trace.coverage` entry with the
same id and the same status string, none missing and none added.

Record the artifact path on the workflow root (resolve it from
`gc.root_bead_id` on this step bead; not on this step bead's own metadata):
`gc bd update "<workflow-root-id>" --set-metadata "gc.build.plan_review_report_path=<absolute path>"`.
The gate below and the decompose step both read that key.
Do not write or overwrite
`gc.build.review_report_path`; that key is reserved for the later
implementation review artifact. Then run the gate yourself before closing,
from the launcher rig root, with the same script the controller runs when this
step closes:
`GC_BEAD_ID=<claimed-step-id> "$(gc formula list --json | python3 -c 'import json,os,sys; c=[os.path.join(os.path.dirname(p),"assets/scripts/checks/build-artifact-valid.sh") for p in json.load(sys.stdin)["search_paths"]]; print([p for p in c if os.path.isfile(p)][-1])')"`.
Fix every reported error in the artifact until it prints `build artifact
valid`: the validator's failures belong in this step's log, never in a
consumer's.

Before closing this step, set the claimed step outcome with
`gc bd update "<claimed-step-id>" --set-metadata "gc.outcome=pass"`, then close
with `gc bd close "<claimed-step-id>" --reason "<concise reason>"`. Do not pass
`--metadata` or `--set-metadata` to `gc bd close`.

Artifact validation: this stage is gated by `../assets/scripts/checks/build-artifact-valid.sh`, which validates the artifact recorded at `gc.build.plan_review_report_path` (fallbacks `gc.build.plan_review_path`, `gc.var.plan_review_path`) on the workflow root against schema `gc.build.plan_review.v1`, whatever the verdict. On repair attempts (`gc.attempt` greater than 1), read the validator errors from `gc.attempt_log` on the validation loop control bead (the dependent of this step bead) and repair the artifact in place instead of rewriting it. Two bounded repair attempts follow the first failure; exhausting them closes this stage with `gc.outcome=fail` and machine-readable validation errors that block downstream stages. Never ask questions in headless mode; record unresolved ambiguity inside the artifact. The schema id of this artifact is `gc.build.plan_review.v1` (never the file name), and the validator's one entrypoint is its command line, run from the launcher rig root: `uv run --with pyyaml python3 "$(gc formula list --json | python3 -c 'import json,os,sys; c=[os.path.join(os.path.dirname(p),"assets/scripts/validate_build_artifact.py") for p in json.load(sys.stdin)["search_paths"]]; print([p for p in c if os.path.isfile(p)][-1])')" --schema gc.build.plan_review.v1 --path <artifact file>`; it exits 0 with `{"ok": true}` or 1 with one `error:` line to fix. The file-to-schema-id table for every build artifact is `assets/workflows/artifact-validation.md` in the same pack layer as that script (gc-0dbwj9: operators guessed a `validate_artifact_text` entrypoint and a `plan-review` schema id; neither exists).
