This is the `build-from-decompose-base` decompose handoff step.

Concrete rule: concrete methodology packs extend this base rather than copying the suffix graph.

Validate the prerequisite inputs before any side effects:

- artifact_root: {{artifact_root}}
- context_path: {{context_path}}
- requirements_path: {{requirements_path}}
- plan_path: {{plan_path}}
- plan_review_path: {{plan_review_path}}
- decomposition_path: {{decomposition_path}}
- decomposition_formula: {{decomposition_formula}}
- drain_policy: {{drain_policy}}
- interaction_mode: {{interaction_mode}}
- review_mode: {{review_mode}}

Do not rerun requirements, plan, or plan-review. This continuation is valid
only when the supplied requirements, implementation plan, and plan-review
artifacts exist and the plan-review artifact records approval or an equivalent
pass verdict.

**Input gate.** "Exist and approved" is not enough: each of the three must
validate against its schema (`requirements.md` → `gc.build.requirements.v1`,
`implementation-plan.md` → `gc.build.plan.v1`, `plan-review.md` →
`gc.build.plan_review.v1`; the command is under "Validating inputs"). Run the
validator on all three before anything else. A non-zero exit is a stop, not a
warning (gcas-6ut42h: approved requirements missing `W6H` and a plan review
carrying the wrong schema id were consumed and the gap surfaced a day later).
The controller re-checks the plan itself when this step closes (the artifact
gate below). Do not edit an approved artifact to make it pass: a corrected
file needs a new path from the launcher. Record the validator's `error:` line
verbatim in `gc.restart.reason`.

Record `gc.build.continuation_entrypoint=decompose` when this suffix is
launched directly. Close only after the decompose stage can create or reuse the
decomposition artifact and implementation convoy.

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

## Closing this gate

This step is a gate in the build's planning scope and carries
`gc.on_fail=abort_scope`. Its own `gc.outcome` decides whether the build
continues, so always set it before closing. A bead closed with no
`gc.outcome`, or with any value other than `pass`, counts as a failure and
stops the build.

**Validation passed.** Run
`gc bd update "<claimed-step-id>" --set-metadata "gc.outcome=pass"`, then
`gc bd close "<claimed-step-id>" --reason "<what was validated>"`.

**Validation failed.** Do not pass, and do not start or repair the work this
gate guards. Record the stop on the workflow root first. The root id is
`gc.root_bead_id` on this step bead:

```bash
gc bd update "<workflow-root-id>" \
  --set-metadata "gc.build.status=blocked" \
  --set-metadata "gc.build.blocked_step=prepare-decompose" \
  --set-metadata "gc.failure_class=<class from the table>" \
  --set-metadata "gc.restart.entrypoint=<entrypoint from the table>" \
  --set-metadata "gc.restart.reason=<one machine-readable clause>"
```

| What failed | `gc.failure_class` | `gc.restart.entrypoint` |
| --- | --- | --- |
| The plan-review verdict is `changes_required`, `blocked`, or `questions` | `plan_review_not_approved` | `build-from-plan` |
| The plan or plan-review artifact is missing, or the review is of a different plan | `plan_artifacts_missing` | `build-from-plan` |
| The plan or plan-review artifact does not validate against its schema (the validator names the first missing field or section) | `plan_artifact_invalid` | `build-from-plan` |
| The requirements artifact does not validate against `gc.build.requirements.v1` | `requirements_artifact_invalid` | `build-from-plan` |
| A downstream decompose selector is missing | `decompose_inputs_invalid` | `build-from-decompose` |

A plan that was not approved has to be written again, so the restart is
`build-from-plan`, never a later entrypoint. Put the review verdict and the
plan-review artifact path in `gc.restart.reason` and the close reason.

Then close this step as failed:
`gc bd update "<claimed-step-id>" --set-metadata "gc.outcome=fail"`, then
`gc bd close "<claimed-step-id>" --reason "<what failed and where to restart>"`.
The engine skips the planning steps that have not run, and the implementation
drain closes without dispatching any work. `prepare-review` then ends the
build without a review, and `finalize` runs once. Finalize writes the blocked
report from what this step recorded, so the values above are what the next
person restarts from.

Artifact validation: this gate is checked by `../assets/scripts/checks/build-artifact-valid.sh`, which validates the artifact recorded at `gc.var.plan_path` (fallback `gc.build.plan_path`) on the workflow root against schema `gc.build.plan.v1` when this step closes. It is an input gate with one attempt: a failed check closes this step `gc.outcome=fail` and stops the planning scope, exactly as a validation failure you record yourself does, so run the validator on every input first and record the stop (table above) rather than letting the check find it. A step carries one check, so only the plan is checked by the controller; the requirements and the plan review are yours to validate above. There is no second attempt; the launcher restarts `build-from-plan` with corrected paths. The schema id of this artifact is `gc.build.plan.v1` (never the file name), and the validator's one entrypoint is its command line, run from the launcher rig root: `uv run --with pyyaml python3 "$(gc formula list --json | python3 -c 'import json,os,sys; c=[os.path.join(os.path.dirname(p),"assets/scripts/validate_build_artifact.py") for p in json.load(sys.stdin)["search_paths"]]; print([p for p in c if os.path.isfile(p)][-1])')" --schema gc.build.plan.v1 --path <artifact file>`; it exits 0 with `{"ok": true}` or 1 with one `error:` line to fix. The file-to-schema-id table for every build artifact is `assets/workflows/artifact-validation.md` in the same pack layer as that script (gc-0dbwj9: operators guessed a `validate_artifact_text` entrypoint and a `plan-review` schema id; neither exists).
