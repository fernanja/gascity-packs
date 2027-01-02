This is the `build-base` publish stage. Treat it as a virtual contract that concrete formulas may override.

If `push` or `open_pr` is enabled, publish the finalized build result according to the workflow metadata. If publishing is disabled, record the exact reason and leave the artifacts ready for a later publisher.

Write a publish result artifact under the workflow artifact root when one is
available. Record the same publish outcome on the workflow root bead and this
publish step before closing.

Reviewer-first (gc-gef2p8): this is the only stage that runs CI. Implementation
and fix passes made only `[skip ci]` checkpoint pushes and opened no pull
request. Publish runs after `review` approved and `finalize` passed, and it:

1. pushes the approved branch head WITHOUT a skip-CI tag (an empty commit
   `chore: run CI` on top is acceptable when the head commit itself carries the
   tag);
2. opens the pull request as a draft, with the source bead id in the title;
3. waits for every required check on the head sha with one bounded command, then
   judges it (`pr-ci-green.sh` in manual mode: `--repo <owner>/<repo> --pr <n>
   --commit <sha>`). The wait (gc-v6a1t4), run from the launcher rig root:
   `perl -e '$t=shift; $p=fork; exec @ARGV unless $p; $SIG{ALRM}=sub{kill "TERM",$p; exit 124}; alarm $t; waitpid $p,0; exit($? & 127 ? 128+($? & 127) : $?>>8)' 1500 gh pr checks <number> --watch --interval 30`.
   Its result is its exit code: 0 all checks green, 1 a check failed, 124 the
   25-minute bound ended (judge, then wait again, three waits at most), 128 or
   more `gh` was ended by a signal (run it again). It is a bounded command, not
   a blocking one. `pr-ci-green.sh` prefixes every line it prints with
   `pr-ci-green:`; the verdict is `PASS` or a `FAIL` line with exit 1. A check
   that sat `queued` or `waiting` through a whole wait is rerun once (cancel the
   run, then `gh run rerun <run-id>`, run id recorded), then waited on once
   more, then the step fails hard naming the run id (gc-cs86us; commands in the
   full protocol);
4. marks the pull request ready on green;
5. on a red required check, records the failing check names on the workflow
   root as `gc.build.publish_ci_failures`, leaves the pull request a draft and
   hands the build back to the fix loop for one more local round, then
   publishes again. It never retries CI blind.

No-change hand-off (gc-zb2a13): when the remote branch already equals the
approved commit, "no push needed" holds only if that commit carries no skip-CI
tag and has at least one workflow run; otherwise push the empty `chore: run CI`
commit. The pull request is marked ready only on `PASS` for its current head
sha, never on "no failures": zero check runs is not ready. A head with zero
runs is reported by the judge as `FAIL ZERO-RUNS` (gc-1wa00k): send one more
event (`gh pr update-branch` when behind, else `gh pr ready` on an approved
draft, else a second empty commit), judge again, and fail hard only if the head
still has no run; the full protocol has the order and the metadata key. In a rig whose CI tests a draft less (ascent), the pull request is opened ready instead of as a draft: the rule and its two conditions are under "A rig whose CI tests a draft less" in `assets/workflows/build-from-review-base/publish.md`.

The full protocol is in `assets/workflows/build-from-review-base/publish.md`.

Required workflow root metadata:

- `gc.build.publish_status=published|noop|failed` (`ci_red` while a red-check
  hand-back to the fix loop is in flight)
- `gc.build.publish_action=push|pr|push_pr|noop|failed`
- `gc.build.publish_recorded_at=<UTC timestamp>`
- `gc.build.publish_artifact_path=<publish result artifact path>`
- `gc.build.publish_reason=<short machine-readable reason>`
- `gc.build.publish_ci_failures=<failing required check names with URLs>`, only
  after a red required check

For disabled publishing, use `gc.build.publish_status=noop`,
`gc.build.publish_action=noop`, and a reason such as
`push=false_open_pr=false`. Also record whether remotes were present with
`gc.build.publish_remote_status`.

Close this step only after the publish action or explicit no-op is recorded on
both the workflow root and the publish step.
