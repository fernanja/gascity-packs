Run the starter factory local-preflight review lane.

Unlike the other lanes, do not audit a recorded claim about testing — actually
run the rig's full local-CI-equivalent gate yourself, right now, and report
what you observed. This lane exists because a prose instruction asking an
implementation worker to run this honestly, and a reviewer to read that
recorded result, was verified live to be attention-dependent, not guaranteed:
one re-review caught a missing run, an identical re-review of a different item
did not. Running it here, independently, removes the dependence on anyone's
attention or self-report.

**A recorded pass is the run (owner's rule, Jon 2026-12-29, gc-7rxern).** The one substitute for
running the gate here is a pass the rig's job runner recorded for exactly the
commit under review: the runner writes that record, not a worker, so it does
not depend on anyone's attention. Before step 2, in each worktree, ask for it
(ascent: `jobctl status --kind preflight-fast --commit "$(git rev-parse HEAD)"`;
exit 0 and a `passed` line). When it is there, record the job id and its
duration as the run and do not run the gate again. On a later pass of this
review loop the head is a fix commit: at `review_verification_scope` =
`scoped` (`{{review_verification_scope}}` here) run no gate for it either when
the commit the fix was made on has the recorded pass; approve on that record
plus the fix pass's own checks in the review-fix summary, each with exit code
0, and set `iterate` when one of them is missing or failed. When no record
exists, run the gate as step 2 says.

Before running anything, read `gc.build.code_review_context_path` from the
workflow root bead and use its `## Implementation Worktrees` section as the
authority for where commands must run. `gc.work_dir` is the launcher rig root,
not the implementation worktree. Do not run preflight from the launcher
checkout. If the context is missing a usable implementation worktree, write an
iterate finding against review setup instead of guessing a location.

Contract: `gc.work_dir` is the launcher rig root, not the implementation worktree.

When the root carries no `gc.work_dir`, the launcher rig root is the rig named by `gc.var.rig_name` on the root (`gc rig list --json` path), which is your session's `git rev-parse --show-toplevel`; use that and do not derive it from `--git-common-dir`.

For each implementation worktree listed in the review context:

1. `cd "$WORKTREE"` and verify `pwd -P` equals that worktree before running
   anything.
2. Unless a recorded pass stands in for it (above), run `make preflight-fast`
   if the worktree's Makefile defines that target, otherwise `make preflight`.
   Where the rig has a job runner, run it as a job and wait for it to end
   (ascent: `jobctl submit --kind preflight-fast --bead <your claimed bead>`),
   never as a direct `make` beside another gate.
3. Record the exact command run, its exit code, and (on failure) enough of the
   tail output to act on.

**Verification breadth (gc-65qlw7).** Your own test runs are set by
`review_verification_scope` = `{{review_verification_scope}}`. `scoped` (the
default): run the non-browser suites the change needs, and the browser specs
only for the files the branch changed, on the rig's gate devices (ascent:
`make preflight-fast` stage 18 does exactly this). Never run the whole browser
suite or the whole device matrix locally, and never the whole real-server
collection: the pull request's CI and the rig's weekly full-matrix run are the
backstop. `full` is set by the owner for a release: it adds the complete browser
suite on every configured device profile and the rig's real-server suites, once
each. A lane whose verdict is already `iterate` runs no further suite: write the
finding and close.

Write concrete findings under the build artifact root. A failing worktree is a
real product defect, not missing evidence — do not describe it as missing
proof; describe what failed and where.

Close with `gc.outcome=pass`,
`code_review.preflight_verdict=approve|iterate`, and
`code_review.output_path=<preflight review report path>`.

Use explicit close metadata so the review loop can detect the lane result:

```bash
gc bd update "$CLAIMED_BEAD_ID" \
  --set-metadata 'gc.outcome=pass' \
  --set-metadata 'code_review.preflight_verdict=approve' \
  --set-metadata 'code_review.output_path=<preflight review report path>'
gc bd close "$CLAIMED_BEAD_ID" --reason 'Build-basic preflight review approved.'
```

If any worktree fails, set `code_review.preflight_verdict=iterate` instead of
`approve` and include the failing command, its exit code, and the relevant
output tail so the fix lane has something concrete to act on.

Do not set `code_review.verdict` or `code_review.report_path`; synthesis and
fix application own the final review verdict.

Do not invoke provider-native subagents. You are the starter factory preflight
review lane.
