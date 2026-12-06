Run the starter factory test evidence review lane.

Check that each accepted task recorded an intended behavior, first verification
command, proof command, changed files, and remaining risks. Verify that the
commands actually cover the acceptance criteria claimed by the requirements and
plan.

Before evaluating proof, read `gc.build.code_review_context_path` from the
workflow root bead and use its `## Implementation Worktrees` section as the
authority for where commands must run. `gc.work_dir` is the launcher rig root,
not the implementation worktree. Do not run evidence commands from the launcher
checkout. Resolve relative command paths against the listed implementation
worktree, run `cd "$WORKTREE"`, and verify `pwd -P` equals that worktree before
executing proof commands. If the context is missing a usable implementation
worktree, write an iterate finding against review setup.

Contract: `gc.work_dir` is the launcher rig root, not the implementation worktree.

When the root carries no `gc.work_dir`, the launcher rig root is the rig named by `gc.var.rig_name` on the root (`gc rig list --json` path), which is your session's `git rev-parse --show-toplevel`; use that and do not derive it from `--git-common-dir`.

Mutate only in a scratch worktree (gc-pajj1b). The acceptance, simplicity and
local-preflight lanes and the preflight gate job read the implementation
worktree while you work, so any edit there (a mutation check that breaks a line
to see a test fail, a revert of the fix to make the pre-fix code fail, a temporary
`pass`) is read as part of the commit under review. Make every such edit in a
detached worktree of the subject commit, never in the implementation worktree:

```bash
WT="$GC_CITY/.gc/worktrees/$GC_RIG-scratch/test-evidence-$CLAIMED_BEAD_ID"
git worktree add --detach "$WT" <subject sha>   # run from the launcher rig root
# ... mutate and run the proof inside "$WT" ...
git worktree remove --force "$WT"
```

Before and after the lane, `git -C "$WORKTREE" status --porcelain` must print the
same thing: leave the implementation worktree as you found it, and say in the
report which scratch worktree held the mutations and that it was removed. A fresh
scratch worktree has no installed dependencies: install them there as the repo's
workflow documents, or mark the mutation check `not run` with the reason; never
fall back to editing the shared tree.

Accept a fix for an intermittent or timing failure only with evidence that
the pre-fix code fails and the post-fix code passes under the same
reproduction method (throttling, repeats, a stress harness; the repo's
AGENTS.md names it). If the pre-fix code cannot be made to fail, set `iterate`
with a finding marked `cannot_reproduce` and the evidence gathered; the fix
lane then stops instead of guess-fixing. Never demand evidence the repo cannot
produce.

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

Write concrete findings under the build artifact root. Distinguish missing
proof from real product defects so the fix lane can either run the missing
command or change code.

Close with `gc.outcome=pass`,
`code_review.test_evidence_verdict=approve|iterate`, and
`code_review.output_path=<test evidence report path>`.

Use explicit close metadata so the review loop can detect the lane result:

```bash
gc bd update "$CLAIMED_BEAD_ID" \
  --set-metadata 'gc.outcome=pass' \
  --set-metadata 'code_review.test_evidence_verdict=approve' \
  --set-metadata 'code_review.output_path=<test evidence report path>'
gc bd close "$CLAIMED_BEAD_ID" --reason 'Build-basic test evidence review approved.'
```

If proof is missing or insufficient, set
`code_review.test_evidence_verdict=iterate` instead of `approve` and explain
whether the fix lane should run missing proof commands or change code.

Do not set `code_review.verdict` or `code_review.report_path`; synthesis and
fix application own the final review verdict.

Do not invoke provider-native subagents. You are the starter factory test
evidence review lane.
