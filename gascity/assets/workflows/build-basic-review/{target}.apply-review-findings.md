Apply build-basic starter review findings.

Use implementation target {{implementation_target}} for any code changes. Read
the starter review synthesis. If all four review lanes approve, write a no-op
review summary. If required fixes or missing evidence remain, make the smallest
focused changes, run the relevant proof commands, and write the review-fix
summary under the build artifact root. For a preflight iterate specifically,
the fix is whatever `make preflight`/`make preflight-fast` reported failing —
fix the code, then re-run it yourself in the worktree before writing the
summary; do not just describe the failure back.

**A finding is fixed with its own test (owner's rule, Jon 2026-12-29, gc-7rxern: "fix the issue, test to make sure the issue is fixed - that should be no more than 5-10 minutes").**
The proof of a fix is sized by `review_verification_scope` = `{{review_verification_scope}}` (`scoped` is the default before launch).
At `scoped` it is: one test per finding that fails without the fix and passes with it; the test modules of the files the fix touches, as jobs where the rig has a job runner (ascent: `jobctl submit --kind test-module --module <dotted test module> --bead <your claimed bead>`, then `jobctl wait <job id>` until it ends); the repository's source-scanning guard tests (tests that read the source tree instead of running it) of the apps whose models, signals, receivers or settings the fix names (gcas-0cgk2h2: a new receiver broke such a test in another app, and only GitHub's run showed it, 20 minutes); and the linter the rig's CI runs on a push (ascent: `make semgrep`).
Do not run the whole suite, the fast gate or a browser gate again for a fix
commit: the passes recorded on the reviewed commit cover what the fix does not
touch, and GitHub's run on the pull request is the one full gate. The one
exception is a preflight iterate: its fix is proved by the stage that failed,
or by the gate itself as a job when that stage cannot be run alone. At `full`,
run the rig's fast gate and the tests of the changed code.

Before writing the review-fix summary, run the implementation self-check and
record it there. It fails closed: the checks the plan lists were run (command
and exit code); every cited commit sha passes
`git merge-base --is-ancestor <sha> HEAD`; summary metadata matches its own
text; regenerated baselines/snapshots were opened and show the intended
change; required gates (e.g. preflight) were run with exit codes recorded.

Wording-only findings touch only prose (docs, reply drafts, reports, code
comments) and change no code or test behaviour. Fix them in the same pass as
the code findings. When the synthesis's only remaining findings are
wording-only, fix them, re-read each result against its finding, confirm this
pass's diff changes only prose, record that validation in the review-fix
summary, and set `code_review.verdict=done` instead of starting another review
loop. A pass that changes code or test behaviour always sets `iterate` so the
lanes re-review it; this rule never skips that.

The wording-only `done` moves the branch head past the commit the synthesis
judged, and the finalize step has to be able to see that the move is harmless
(gc-14ie59: a docs-only fix commit after an approval made the final report
`changes_required` and the publish fail closed on an approved 51-file change).
So after committing, write two lines in the review-fix summary:
`Subject: <git rev-parse HEAD> on <branch>` and
`Delta since the approved subject: <git diff --name-only <synthesis subject>..HEAD>`.
The `done` stands only when every file in that delta is a documentation file
(`*.md`, `*.rst`, `*.txt`, or a path under `docs/` or `plans/`). When any other
file changed (a code comment counts), set `iterate` instead, so a lane
re-approves the new head.

A fix for an intermittent or timing failure needs the pre-fix code failing
and the post-fix code passing under the same reproduction method. If a finding
is marked `cannot_reproduce`, or you cannot make the pre-fix code fail, do not
guess-fix: record `blocked` and the evidence in the review-fix summary, then
close with `gc.outcome=fail`, `gc.failure_class=hard` (terminal; it stops the
loop) and `gc.failure_reason=cannot_reproduce`. The mayor owns the next step.

Apply fixes to the implementation source anchor/worktree named in the review
context, not to the launcher rig root. An unchanged root checkout is not itself
a required fix for build-basic; publish owns propagation beyond the source
anchor. If the only reported issue is "implementation exists in the worktree but
not the root checkout" and the source anchor/worktree passes the requirements,
record a no-op fix summary and set `code_review.verdict=done`.

Before editing or running proof commands, read `gc.build.code_review_context_path`
from the workflow root bead and use its `## Implementation Worktrees` section as
the authority for writable code. `gc.work_dir` is the launcher rig root, not the
implementation worktree. Do not inspect or edit the launcher checkout. Select
the implementation worktree for each finding from the source anchor/worktree
recorded in the review context, run `cd "$WORKTREE"`, and verify `pwd -P` equals
that worktree before making changes. Resolve all relative paths in synthesis
findings against the selected worktree. If a required fix cannot be tied to an
implementation worktree, write an iterate summary explaining the missing
worktree evidence and do not patch the launcher root. If multiple worktrees are
listed and a finding is ambiguous, leave it as iterate until the owning worktree
is explicit.

Contract: `gc.work_dir` is the launcher rig root, not the implementation worktree.

When the root carries no `gc.work_dir`, the launcher rig root is the rig named by `gc.var.rig_name` on the root (`gc rig list --json` path), which is your session's `git rev-parse --show-toplevel`; use that and do not derive it from `--git-common-dir`.

When this pass changes code or tests, hand the result to the next review and to
publish by local commit (gc-185gyl: a fix pass advanced the branch while the
workflow root kept the pre-fix commit, and publish named the wrong one). A
no-op pass records nothing here. In the implementation worktree:

1. Commit on the branch under repair. The subject carries the tag `[skip ci]`,
   for example `fix: keep row taps on phones [skip ci]`; CI runs once, on the
   approved commit, in the publish step.
2. Record the commit on the workflow root (resolve it from `gc.root_bead_id`
   on this step bead):
   `gc bd update "<workflow-root-id>" --set-metadata "gc.build.handoff_commit=$(git rev-parse HEAD)" --set-metadata "gc.build.handoff_branch=<branch>"`.
3. When the root's `gc.var.push` is `true`, make exactly one checkpoint push,
   for durability: `git push origin <branch>`, fast-forward only, pre-push
   hooks running. At `scoped`, when the rig's pre-push hook runs its whole local gate (ascent: the fast gate, and the whole Django suite when the commit has no recorded suite pass; one fix push spent 21 minutes in the hook, gc-7rxern), push the fix commit with `git push --no-verify origin <branch>`: the fix's own tests were its local pass, the tagged head starts no CI, and the pull request's run is the full gate. Do not run `gh pr create` and do not touch an existing pull
   request; opening it, waiting for its checks and marking it ready belong
   exclusively to the publish step.

Set `code_review.verdict=done` only when acceptance, test evidence,
simplicity, and preflight all approve after this pass, or under the
wording-only rule above. Set `code_review.verdict=iterate` when required fixes
remain.

Except for the `cannot_reproduce` stop above, always close with
`gc.outcome=pass`,
`code_review.verdict=done|iterate`,
`code_review.report_path=<starter review summary path>`, and
`code_review.output_path=<starter review summary path>`.

Use the exact claimed bead id when updating metadata. Do not pass freeform notes
or additional positional arguments to `gc bd update`; unquoted words can resolve to
unrelated beads. Use this command shape:

```bash
gc bd update "$CLAIMED_BEAD_ID" \
  --set-metadata 'gc.outcome=pass' \
  --set-metadata 'code_review.verdict=done' \
  --set-metadata 'code_review.report_path=<starter review summary path>' \
  --set-metadata 'code_review.output_path=<starter review summary path>'
gc bd close "$CLAIMED_BEAD_ID" --reason 'Build-basic starter review approved.'
```

Do not invoke provider-native subagents. This starter factory graph lane is the
fix delegation mechanism.
