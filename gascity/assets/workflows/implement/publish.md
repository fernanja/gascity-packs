
If push {{push}} or open_pr {{open_pr}} are explicit opt-ins, publish only
after the direct implementation summary has completed successfully. Resolve the
publish report from summary_path {{summary_path}} when set; otherwise read the
`gc.implementation.summary_path` value recorded by the summarize step in
workflow root metadata. Fail closed if no absolute summary report path is
available.

Direct implement does not run gap-analysis or review loops. Treat this as an
explicit caller authorization to publish the direct implementation result, and
use the same protected-branch, lease-safe push, sanitized PR title/body, and
collision checks as the pack publish helper. When push and open_pr are both
opt-ins, the implementation step has made only a `[skip ci]` checkpoint push and
opened no pull request (reviewer-first, gc-gef2p8): this step runs CI, once.
Push the commit being published WITHOUT the skip tag (an empty commit
`chore: run CI` on top is acceptable when it carries the tag), open the pull
request as a draft with the source bead id in the title, wait for every
required check on the head sha with one bounded command (gc-v6a1t4), run from
the launcher rig root:
`perl -e '$t=shift; $p=fork; exec @ARGV unless $p; $SIG{ALRM}=sub{kill "TERM",$p; exit 124}; alarm $t; waitpid $p,0; exit($? & 127 ? 128+($? & 127) : $?>>8)' 1500 gh pr checks <number> --watch --interval 30`
(exit 0: all checks green, 1: a check failed, 124: the 25-minute bound ended,
so judge and wait again, three waits at most, 128 or more: `gh` was ended by a
signal, run it again). Run that command itself as a harness-tracked background
task, whose end wakes the session; never start it with `&` or inside a nested
`( ... ) &` and then end the turn, because nothing wakes the session when that
ends (2026-12-06: a publisher sat 35 minutes on a green pull request). Then judge the head sha
(`pr-ci-green.sh --repo <owner>/<repo> --pr <n> --commit <sha>` in manual mode
must print `PASS`), and mark it ready
(`gh pr ready <number>`) on green. A red required check is reported, not
retried: record the failing check names on the workflow root as
`gc.build.publish_ci_failures`, leave the draft a draft and close this step
`gc.outcome=fail`, `gc.failure_class=hard`. When the remote branch already
holds the commit being published, push is still required if that commit
carries a skip-CI tag or has zero workflow runs (`gh run list --commit <sha>`);
never mark ready on "no failures", only on `PASS` for the PR's current head
sha (gc-zb2a13). In a rig whose CI tests a draft less (ascent), the pull request is opened ready instead of as a draft: the rule and its two conditions are under "A rig whose CI tests a draft less" in `assets/workflows/build-from-review-base/publish.md`. If neither push nor open_pr is an
explicit opt-in, close with `gc.outcome=pass` without mutating remotes.
