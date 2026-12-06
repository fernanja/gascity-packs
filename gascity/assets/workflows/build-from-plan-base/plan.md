This is the `build-from-plan-base` plan stage.

Produce or reuse the implementation plan using approved requirements from
`{{requirements_path}}`. Write the plan to `{{plan_path}}` when provided;
otherwise write the default implementation-plan artifact under
`{{artifact_root}}`.

Budget (gc-e1dl0). Plan writing is bounded: 45 minutes of wall-clock from
the claim, or the equivalent in turns. A claim in the requirements tagged
`[source]`, `[source, mayor-verified]` or `[verified]` was checked on
`origin/main` by the mayor when the requirements were written: cite it and
plan from it, do not re-derive it (one discovery turn re-verifying such
claims took 2 hours, against 23 minutes for the whole previous plan). Read a
file only to settle something the requirements leave open. When the budget
is spent, write the plan with what you have, list each unverified assumption
under a `## Unverified` heading with what would settle it, and close: a plan
with named gaps is reviewable, a plan still in discovery is not.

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

Name how each acceptance criterion is observed: the test, command, or
measurement that proves it, and confirm the test environment can actually
observe it (e.g. headless Chromium never draws classic scrollbars, so a
scrollbar-gutter width can only be modelled there). If it cannot, say so and
name the real verification instead (another environment or tool, a headed
run, or a documented manual check with evidence). Never fall back silently to
modelling, and never skip verification.

Account for every requirement. List each requirement and acceptance-criterion
id of the requirements artifact under that artifact's `trace.upstream[].ids`,
and give each a `trace.coverage` entry. The gate reads the ids from
`{{requirements_path}}` itself: labels such as `AC-1`, `SCOPE-2`, `REQ-3` that
lead a list item, a heading or a paragraph, except under a heading that says
out of scope, non-goals, open questions, background or verified. An `AC-`,
`SCOPE-` or `REQ-` id left out of both lists is rejected, not overlooked;
other labels (`OQ-`, `OOS-`, `CON-`) need an entry only if you list them.
`covered` means this plan
delivers it and names how it is observed. Any other status (`deferred`,
`blocked`, `out_of_scope`, `not_applicable`, `superseded`) needs, beside its
`rationale`, a `permit`: the sentence in the requirements artifact that hands
the requirement off, quoted word for word, at least 20 characters:

```yaml
- id: AC-3
  status: out_of_scope
  rationale: The alerts close only after merge; the plan lists them for the mayor.
  permit: "The mayor checks this post-merge; it is not a worker AC."
```

The gate checks each quote against `{{requirements_path}}` (ignoring line
wrapping, letter case and Markdown marks) and rejects the plan when a permit is
missing, its text is not there, or the quoted text hands nothing off (gc-gdyaz:
a plan postponed a required check with a footnote, was approved, and the gap
cost a three-hour fix loop). The quote must itself say the requirement is for
later, for someone else, or not for this work: "post-merge", "after merge",
"next round", "follow-up bead", "out of scope", "not in this work", "do not
touch", "mayor-owned", "the mayor checks", "Jon's decision", "deferred",
"blocked on". A requirement's own statement is in the requirements too, and it
is not a permit.

- A criterion the requirements give to someone else or to a later moment (a
  post-merge check the mayor owns, a step the publish stage performs) is
  permitted by the sentence that says so. Quote it.
- An exclusion the requirements state is `out_of_scope`, with the exclusion
  sentence as its permit.
- A requirement already satisfied on the base branch, or one that asks for no
  change, is `covered`, with the commit or the check as its evidence. It is
  not a deferral.
- A conditional requirement ("If only the test is wrong: ...") whose condition
  does not hold is `not_applicable`. Its `permit` quotes the requirement's own
  conditional clause (the "if", "when" or "unless" part) and its `rationale`
  says why the condition is false. This is the one case where a requirement's
  own words are its permit.
- Your own notes, discoveries and non-goals are not requirements. Keep them
  out of `ids` and coverage; they belong under `## Non-Goals` and the risks.
- If the requirements do not allow leaving something out and the plan cannot
  deliver it, do not approve the plan around it. Set `status: blocked` (or
  `questions`), state the decision needed, and stop. A plan that is not
  approved needs no permits.
- A plan with `status: questions` is not a finished plan (gc-lznew2). Mail the
  mayor each question (`gc mail send mayor -s "plan questions: <workflow-root-id>"
  -m "<question ids and text>"`), record `gc.build.plan_questions=<the plan path>`
  on the workflow root, and close this step `gc.outcome=fail` with
  `gc.failure_class=hard` and `gc.failure_reason=plan_questions: <ids>`. Never
  close it `pass`: a pass lets plan review and decomposition run on a plan that
  still waits for an answer (gcas-c9kiaql, 2026-10-27: the answer amended the
  requirements, the plan stayed `questions`, and the mayor killed the root). The
  plan step runs again with the reply when the build restarts at `build-from-plan`
  on the amended requirements; the old plan is not reused.

Stale bundled items are blocking. Re-check each bundled bead, bug report, or
cited `file:line`: `gc bd show <id>`, and the cited lines on the current base
branch. One closed with a fixing commit, or whose cited code changed since the
failure was recorded, is a blocking finding, never a non-blocking note: drop
it citing that evidence, or set `status: blocked` and stop for a decision.
Never relabel an earlier fix "partial" without evidence that it failed.

The plan must preserve requirement traceability, upstream hashes, assumptions,
risks, out-of-scope work, and verification strategy. Before closing this step,
resolve the workflow root bead id from `gc.root_bead_id` on this step bead, then
update THAT root bead's metadata (not this step bead's own metadata) with:
- `gc.build.plan_path=<the resolved plan artifact path>`
- `gc.var.plan_path=<the same resolved plan artifact path>`
- `gc.build.plan_sha256=<sha256 content hash of the artifact>`

The inherited `build-from-decompose-base` suffix reads `plan_path` as a required
var from workflow root metadata, and the artifact-validation gate below also
resolves the path from workflow root metadata — recording these values on this
step bead instead of the root satisfies neither and fails the run.

Artifact validation: this stage is gated by `../assets/scripts/checks/build-artifact-valid.sh`, which validates the artifact recorded on the WORKFLOW ROOT at `gc.build.plan_path` (fallback `gc.var.plan_path`) against schema `gc.build.plan.v1` and checks every coverage permit against the requirements artifact the workflow root records (`gc.build.requirements_path`, fallback `gc.var.requirements_path`). On repair attempts (`gc.attempt` greater than 1), read the validator errors from `gc.attempt_log` on the validation loop control bead (the dependent of this step bead) and repair the artifact in place instead of rewriting it. Two bounded repair attempts follow the first failure; exhausting them closes this stage with `gc.outcome=fail` and machine-readable validation errors that block downstream stages. Never ask questions in headless mode; record unresolved ambiguity inside the artifact. The schema id of this artifact is `gc.build.plan.v1` (never the file name), and the validator's one entrypoint is its command line, run from the launcher rig root: `uv run --with pyyaml python3 "$(gc formula list --json | python3 -c 'import json,os,sys; c=[os.path.join(os.path.dirname(p),"assets/scripts/validate_build_artifact.py") for p in json.load(sys.stdin)["search_paths"]]; print([p for p in c if os.path.isfile(p)][-1])')" --schema gc.build.plan.v1 --path <artifact file>`; it exits 0 with `{"ok": true}` or 1 with one `error:` line to fix. The file-to-schema-id table for every build artifact is `assets/workflows/artifact-validation.md` in the same pack layer as that script (gc-0dbwj9: operators guessed a `validate_artifact_text` entrypoint and a `plan-review` schema id; neither exists).
