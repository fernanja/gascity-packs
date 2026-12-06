Use the built-in Gas City design authoring flow.

Create the implementation plan at the path recorded on the workflow root bead
as `gc.build.plan_path` (fallback `gc.var.plan_path`). The artifact must be
Markdown with YAML front matter, not JSON. Its front matter must declare
`schema: gc.build.plan.v1`, the workflow id/formula, the methodology pack/name,
the producer formula/stage/attempt, `status`, and `trace` with upstream and
coverage entries. Include a Markdown coverage table whose ID/status pairs
exactly match `trace.coverage`.
The validator only recognizes a Markdown table with an `ID` column and a
`Status` column. Use this shape:

| ID | Status |
| --- | --- |
| REQ-001 | covered |

Use mapping objects for front matter; do not use scalar shortcuts such as
`workflow: build-basic`. The top-level YAML shape must be:

- `schema: gc.build.plan.v1`
- `workflow: {id: <workflow-root-id>, formula: build-basic}`
- `methodology: {pack: gascity, name: build-basic}`
- `producer: {formula: build-basic, stage: plan, attempt: <positive integer>}`
- `status: approved` or another schema-allowed status
- `trace: {upstream: [...], coverage: [...]}`

Trace front matter must use the validator shape exactly:

- `trace.upstream[]` entries must include `path` and `hash`; do not use
  `id`/`title`/`type` entries as the upstream shape.
- For the requirements artifact, use its recorded path and a scheme-qualified
  hash such as `sha256:<digest>` or `git:<revision>`.
- If an upstream entry lists `ids`, every listed id must appear exactly once in
  `trace.coverage` and in the Markdown coverage table with the same status.
- Coverage statuses are not artifact statuses. Use `covered` for satisfied
  requirements; do not use `approved` in `trace.coverage[].status` or the
  Markdown coverage table.

Ground the plan in the generated requirements and repository conventions.
Include the required schema sections:

- Summary
- Current System
- Proposed Implementation
- Non-Goals
- Verification

Read the rig's product invariants before planning (gc-4asa1t). Read the
section titled "Product Invariants" in the rig root `CLAUDE.md` (when absent,
say so in the plan). When a requirement conflicts with an invariant, plan to
the invariant and record the conflict under a `## Invariant conflicts` heading
in the plan: the invariant wins over requirements text, design prompts and
boards.

Trace consumer call paths. When the requirements or design source name a
component or API that a page or other consumer will use (especially one an
earlier or sibling part delivered), record the exact call path (design
reference -> page/consumer -> wrapper -> primitive) and plan at least one test
at the consumer-facing layer, not only on the primitive. When this build is one
part of a multi-part effort, list each dependency on an earlier part's
deliverable with its concrete call path.

List the consumers of every change. For every changed interface, test id,
selector, helper, CLI flag, file path or config key, the plan lists all of its
consumers and states the exact search command that found them and its hit
count (for example `rg -n 'data-testid="sheet-close"' --glob '!node_modules'`:
14 hits in 6 files). A consumer found by reading is not listed without the
search. Plan review re-runs at least one of these searches, and a mismatch is
a `must-address` note.

A search finds where a literal is written; it does not find a test that pins a
value the change derives (a tool count, a response body, a migration state, a
mock of the object you now read). For each such value, run the tests of the
affected apps before the plan is final (the command and its result go in the
plan) and list every test file the run names under the consumers, marked `found
by run`. A consumers list built from searches alone is incomplete (gc-rj3y7l: a
new tool moved count assertions in three test files that no search listed, and
a push job found them).

Name how each acceptance criterion is observed: the test, command, or
measurement that proves it, and confirm the test environment can actually
observe it (e.g. headless Chromium never draws classic scrollbars, so a
scrollbar-gutter width can only be modelled there). If it cannot, say so and
name the real verification instead (another environment or tool, a headed
run, or a documented manual check with evidence). Never fall back silently to
modelling, and never skip verification.

Mark every prescribed command (gc-pan2mo). Each shell command or local step
sequence the plan prescribes carries one of two marks: a pointer to where it
already runs (a Makefile target, a merged script, or a log, with its path), or
the marker `[unrun]`. A plan with an `[unrun]` sequence that an acceptance
criterion depends on schedules its first run in the first work item that can
run it, never the last. A command whose output goes into evidence says what must
not be quoted (for example the other servers' lines of `claude mcp list`, one of
which carries a token in its URL).

Spec deltas (gc-4ej42j). When the change rewrites a requirement of an openspec
spec, the plan says per requirement which delta form it takes: a requirement
whose scenarios are no longer true is REMOVED and ADDED under a new name;
MODIFIED only when every scenario name the current spec has stays, because
`openspec validate --strict` refuses a MODIFIED block that omits a scenario the
current spec still has (two builds lost 27 minutes to it).

Stale bundled items are blocking. Re-check each bundled bead, bug report, or
cited `file:line`: `gc bd show <id>`, and the cited lines on the current base
branch. One closed with a fixing commit, or whose cited code changed since the
failure was recorded, is a blocking finding, never a non-blocking note: drop
it citing that evidence, or set `status: blocked` and stop for a decision.
Never relabel an earlier fix "partial" without evidence that it failed.

Record the implementation plan path on the workflow root bead before closing.
Use `gc bd update "<workflow-root-id>" --set-metadata "gc.build.plan_path=<absolute path>"`.
Do not use `gc bd update --metadata 'key=value'`; `--metadata` only accepts a JSON
object.
Before closing this step, set the claimed step outcome with
`gc bd update "<claimed-step-id>" --set-metadata "gc.outcome=pass"`, then close
with `gc bd close "<claimed-step-id>" --reason "<concise reason>"`. Do not pass
`--metadata` or `--set-metadata` to `gc bd close`.

Artifact validation: this stage is gated by `../assets/scripts/checks/build-artifact-valid.sh`, which validates the artifact recorded at `gc.build.plan_path` (fallback `gc.var.plan_path`) against schema `gc.build.plan.v1`. On repair attempts (`gc.attempt` greater than 1), read the validator errors from `gc.attempt_log` on the validation loop control bead (the dependent of this step bead) and repair the artifact in place instead of rewriting it. Two bounded repair attempts follow the first failure; exhausting them closes this stage with `gc.outcome=fail` and machine-readable validation errors that block downstream stages. Never ask questions in headless mode; record unresolved ambiguity inside the artifact. The schema id of this artifact is `gc.build.plan.v1` (never the file name), and the validator's one entrypoint is its command line, run from the launcher rig root: `uv run --with pyyaml python3 "$(gc formula list --json | python3 -c 'import json,os,sys; c=[os.path.join(os.path.dirname(p),"assets/scripts/validate_build_artifact.py") for p in json.load(sys.stdin)["search_paths"]]; print([p for p in c if os.path.isfile(p)][-1])')" --schema gc.build.plan.v1 --path <artifact file>`; it exits 0 with `{"ok": true}` or 1 with one `error:` line to fix. The file-to-schema-id table for every build artifact is `assets/workflows/artifact-validation.md` in the same pack layer as that script (gc-0dbwj9: operators guessed a `validate_artifact_text` entrypoint and a `plan-review` schema id; neither exists).
