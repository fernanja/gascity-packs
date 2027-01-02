This is the `build-from-review-base` publish stage.

Read push {{push}}, open_pr {{open_pr}}, and the finalized continuation outcome
from the workflow root metadata. If neither publishing action is explicitly
authorized, no-op and record `not_published`.

Publishing disabled or no-op status must never convert a blocked, failed, or
repairable finalization into a passing workflow outcome. Preserve
`gc.outcome=fail`, `gc.build.status=blocked`, `gc.failure_class`, and
`gc.restart.*` metadata when finalize recorded them.

This step is the workflow's terminal step for outcome purposes: whether the
whole workflow reads as pass or fail is derived from THIS step's own claimed
bead outcome, not just from the workflow root's metadata. Completing this
step without an internal error (a correct no-op when publishing is disabled,
or a correctly-skipped publish because finalize recorded a block) is not the
same thing as the reviewed work being approved -- do not close THIS step's
own claimed bead with `gc.outcome=pass` just because the step itself ran
cleanly. When finalize recorded a blocked, failed, or repairable state, close
THIS step's own claimed bead with the same outcome: `gc bd update
"<claimed-step-id>" --set-metadata "gc.outcome=fail"`, then `gc bd close
"<claimed-step-id>" --reason "<concise reason, e.g. publish correctly
skipped -- workflow blocked upstream>"`. Only set `gc.outcome=pass` on this
step when finalize recorded an approved, passing continuation.

Read that state from the workflow root (`gc.build.status`, `gc.outcome`,
`gc.failure_class`), not from the finalize step's bead: finalize closes its own
bead with `gc.outcome=pass` once a valid report is written, including a
`status: blocked` report. When the root carries `gc.build.status=blocked`, do
not push and do not open or mark ready a pull request.

If publishing is authorized, publish only after the continuation finalized
successfully and the review stage approved or explicitly allowed publication.
Record push status, PR status, or a blocked publish reason on the workflow root
and publish step before closing.

**Resolving the approved commit and deciding whether to push (gc-ajt3i).**
Never decide "already pushed" from local push/PR metadata carried over from
an earlier run or continuation, and never assume the branch is already at the
right commit without checking. Follow this protocol exactly:

1. Read `gc.build.review_subject_commit` on the workflow root. This is the
   ONLY source of truth for the approved commit -- it is the sha the review
   or repair-review stage most recently recorded against an `approved`
   verdict. If it is missing, fail closed (`gc.outcome=fail`,
   `gc.failure_class=hard`, reason `missing review_subject_commit`) rather
   than guessing from `implementation_summary_path` or any other artifact.
   Before any push, also read the review report at `gc.build.review_report_path`
   (a Markdown file; read the `subject_commit` key in its front matter). When
   the report carries `subject_commit` and it differs from
   `gc.build.review_subject_commit`, fail closed and never pick one:
   `gc.outcome=fail`, `gc.failure_class=hard`, `gc.failure_reason=review subject
   mismatch: root review_subject_commit <sha> vs report subject_commit <sha>`
   naming both shas (gc-185gyl: a fix pass advanced the branch and the root kept
   the older commit). A report without `subject_commit` is not a mismatch.
2. Resolve the actual remote state with `git ls-remote origin <branch>` --
   not a locally cached ref, not a "was pushed" flag from a previous
   publish attempt. Compare its commit to `gc.build.review_subject_commit`.
3. If they already match, no push is needed ONLY when both of these hold; this
   is the no-change hand-off case (a fix loop that approved the existing head
   with no new commit, so the remote already equals the approved commit) and it
   is the case that shipped `fernanja/ascent_app#2786` ready with zero CI runs
   (gc-zb2a13). Check both, with these commands, and quote their output in the
   close reason; "already equals review_subject_commit" alone is never enough:
   - the commit's message carries no skip-CI tag: `git log -1 --format=%B <sha>`
     (subject AND body) has none of `[skip ci]`, `[ci skip]`, `[no ci]`,
     `[skip actions]`, `[actions skip]`. Every earlier push of this branch was a
     `[skip ci]` checkpoint, so a hand-off head that was never changed IS tagged
     more often than not;
   - at least one workflow run exists for that sha:
     `gh run list --commit <sha> --json databaseId,event,status,conclusion --limit 10`
     is not empty. When it is empty, check `gh api repos/<owner>/<repo>/actions/workflows --jq .total_count`:
     a repository with no workflows at all has nothing to wait for (the gate
     script in the judge step reports that itself); any other repository has
     CI that never ran on this head (zero runs).
   When both hold, proceed straight to PR handling (if `open_pr` is authorized).
   When the tag is present or the head has zero runs, a push is still needed:
   take step 4's empty-commit path. GitHub runs no CI for a tagged commit, and a
   head with no runs has no checks to turn the pull request ready on.
4. Otherwise fast-forward push `gc.build.review_subject_commit` to `<branch>`
   on `origin`, **without a skip-CI tag** (reviewer-first, gc-gef2p8:
   every earlier push of this branch was a `[skip ci]` checkpoint, and this is
   the push that runs CI, once, on the commit the reviewer approved). When the
   commit's own message carries a skip-CI tag, put an empty commit on top of
   it first, in the scratch worktree below:
   `git commit --allow-empty -m "chore: run CI (<source-bead-id>)"`, and push that. The same empty
   commit is the remedy when step 3 found zero workflow runs for an untagged
   head that the remote already holds (then the tag condition does not apply,
   and the commit message stays untagged). Put at most ONE such commit on the
   branch per publish: if the pushed tip still shows no run after the wait
   below, fail (hard) rather than adding another. The tree of
   the pushed tip must equal the approved commit's tree
   (`git diff --quiet <approved> <tip>`). If the push cannot be fast-forwarded
   (rejected, diverged, or the local worktree doesn't have that commit), fail
   loudly: do NOT open a PR, do NOT report `not_published`/`noop`, record
   `gc.outcome=fail`, `gc.failure_class=hard`, and a reason naming both the
   approved sha and the actual remote sha. A stale-head PR pointing at the
   wrong commit is worse than a blocked publish step.
5. Only after the remote branch tip is confirmed to be
   `gc.build.review_subject_commit` or that commit plus the one empty
   `chore: run CI` commit (whether by matching already, with the step 3 checks
   passed, or by a push that just succeeded) may a PR be opened. Record the sha that is now actually at the
   branch tip as `gc.build.publish_pushed_commit` on the workflow root before
   closing -- this is the sha a PR title/body may truthfully claim as
   published and the sha CI runs on.

**How to push: an API commit when the remote already holds the approved
head, a detached `git push` otherwise (gc-20q5b1).** A push through the
pre-push hook takes 7 to 30 minutes, and a publisher session restart kills a
session-bound push mid-hook: the publish for gcas-3v4jtrk lost five pushes
that way (the hook's contract check ended with SIGTERM, exit 143) while the
approved commit was already on the remote and only the empty run-CI commit
was missing.

- When `git ls-remote origin <branch>` already equals
  `gc.build.review_subject_commit` and step 3 found that only the empty
  run-CI commit is needed, make that commit through the GitHub API with the
  approved commit's tree, and move the branch to it. No local `git push`, no
  scratch worktree, no pre-push hook (the tree is the one review approved):

  ```sh
  HEAD=$(gh api repos/<owner>/<repo>/git/ref/heads/<branch> --jq .object.sha); TREE=$(gh api repos/<owner>/<repo>/git/commits/$HEAD --jq .tree.sha)
  NEW=$(gh api repos/<owner>/<repo>/git/commits -f message="chore: run CI (<source-bead-id>)" -f tree="$TREE" -f "parents[]=$HEAD" --jq .sha)
  gh api -X PATCH repos/<owner>/<repo>/git/refs/heads/<branch> -f sha="$NEW"
  ```

  `$HEAD` must equal `gc.build.review_subject_commit`; stop if it does not.
  The message is exactly `chore: run CI (<source-bead-id>)`: never write a
  skip-CI tag anywhere in it, not even quoted or negated, because GitHub
  matches the text wherever it appears. Never add `force=true` to the PATCH:
  without it GitHub accepts only a fast-forward. Confirm with
  `git ls-remote origin <branch>` that the tip is `$NEW`, record it as
  `gc.build.publish_pushed_commit`, and say in the close reason that no
  pre-push hook ran because the commit was made through the API.
- Every other push is a local `git push` from the scratch worktree below, and
  it must outlive your session. Where the rig has a job runner, the push is a
  job (gc-yceqbf, gc-vdv5xs; ascent: the runner gives the pre-push gate the
  host's test slots, and since ascent PR #3444 a push started outside it gets 2
  test processes and can wait 20 minutes for the host's load):

  ```bash
  cd "$GC_CITY/.gc/worktrees/$GC_RIG-scratch/publish-<claimed-step-id>"   # the detached worktree of the approved commit
  jobctl submit --kind push --branch <branch> --bead "<claimed-step-id>"  # prints the job id
  jobctl wait <job-id> --max 40        # one call at a time; exit 2 = still running, call it again
  ```

  Exit 0 means the push job passed. Exit 1: read `jobctl tail <job-id> -n 60`;
  a red hook is a result to report, never something to push around. Exit 3
  (the job was lost): read `git ls-remote origin <branch>` first and submit
  once more only if the remote does not hold the commit. A push job is never
  reused: after ANY session restart read
  `jobctl list --bead "<claimed-step-id>" --json` and the remote before you
  submit again, and wait on a job that is still `running`. Put the job id and
  its log path in the close reason, never log contents.
- Exit 75 from `jobctl` (the runner does not answer), or a rig with no job
  runner: run the push detached from the session so a restart cannot kill the
  hook. Use the implementation worker's recipe, with the log at a fixed path a
  restarted session can find:

  ```bash
  export LOG="$GC_CITY/.gc/worktrees/$GC_RIG-scratch/publish-<claimed-step-id>.log"
  nohup bash -c 'trap "" HUP; git push origin HEAD:refs/heads/<branch> > "$LOG" 2>&1; echo "rc=$?" >> "$LOG"' > /dev/null 2>&1 & disown
  sleep 2; head -1 "$LOG"            # assert it started; then poll the log, never the process
  ```

  Poll the log until its last line is `rc=<n>`; `rc=0` means the push
  landed. Never `launchctl submit`, never a harness background task for a
  push, never `git push --no-verify`. After ANY session restart, never retry
  blind: read the log first (no `rc=` line yet means the push is still
  running), then re-verify from the remote with `git ls-remote origin
  <branch>` and `gh run list --commit <sha>`, because the earlier attempt may
  have landed. If the remote now holds the approved head and only the run-CI
  commit is missing, take the API path above. Remove the log with the
  worktree before closing.

Where to push from (gc-mpaqx): never the implementation worktree. It belongs
to a closed bead and the engine may already have removed it; the approved
commit is still in the repository. When step 4 needs a push, make your own
detached worktree of `gc.build.review_subject_commit` at
`$GC_CITY/.gc/worktrees/$GC_RIG-scratch/publish-<claimed-step-id>`, as
"Where to work" in `review.md` beside this file describes, push from there so
the pre-push hooks test that commit, and remove it before closing this step.

A fresh scratch worktree has no installed dependencies, and the pre-push hooks
fail in one without them (gc-ogmkzd: three pushes on 2026-10-21/22 died with
`eslint: command not found`, exit 127, and each cost a ~10-minute pre-push gate
run). Before any push, provision the publish worktree the way review does
(`make review-worktree SHA=<sha> DIR=<path>` already includes it), or run the
rig's `worktree-deps` target in it, with one retry after 30 seconds:

```sh
cd "$WT"
if make -n worktree-deps >/dev/null 2>&1; then
  make worktree-deps; DEPS_RC=$?
  if [ "$DEPS_RC" != 0 ]; then sleep 30; make worktree-deps; DEPS_RC=$?; fi
else
  DEPS_RC=skipped   # the rig defines no worktree-deps target
fi
```

When the target exists and still exits non-zero after the retry, do not push:
fail this step with `gc.outcome=fail`, `gc.failure_class=hard` and a
`gc.failure_reason` naming `make worktree-deps` and its exit code. A rig with
no such target is not a failure.

**This step runs CI, once (reviewer-first, gc-gef2p8).** No pull request
exists yet on a first publish: the implementation and fix passes made only
`[skip ci]` checkpoint pushes and opened none. Only after steps 1-5 above have
confirmed the remote branch tip, look for one:
`gh pr list --head <branch> --state open --json number,isDraft,headRefOid,url`.

- No open pull request: open one as a **draft** against the default branch,
  with the source bead id in the title (the bead this build was dispatched
  for) and the sanitized body from the final report. Sanitized means the title
  and the body carry none of the skip tags (`[skip ci]`, `[ci skip]`,
  `[no ci]`, `[skip actions]`, `[actions skip]`): the repository squashes with
  the pull request title and body, so a tag there would reach the default
  branch's squash commit and skip its push workflows, deploy included
  (gc-zb2a13):
  `gh pr create --draft --base <default-branch> --head <branch> --title "<what changed> (<source-bead-id>)" --body-file <file>`.
  Never open it ready: a merge sweep merges any clean non-draft pull request,
  and it must not be merged before its checks are green.
- One open pull request (a second publish, after a red check): do not open a
  second. Confirm its `headRefOid` equals the tip you just pushed, bring its
  title (it must contain the source bead id) and body up to date, and leave it
  a draft.
- More than one: fail closed and name them; do not guess which one carries
  the approved commit.
- If `open_pr` is not authorized, or finalize recorded a blocked, failed or
  repairable outcome, open nothing and leave an existing draft exactly as it
  is: do not mark it ready and do not close it. A draft is what keeps
  unapproved work from being merged.

**A rig whose CI tests a draft less (owner's rule, Jon 2026-12-29, gc-7rxern: the pull request opens at approval, and
GitHub's run on it is the one full gate).** Check once, from the launcher rig
root: `grep -l 'pull_request.draft' .github/workflows/*.yml`, and
`gh api repos/<owner>/<repo>/branches/<default-branch>/protection --jq '.required_status_checks.contexts | length'`.
When a workflow that carries required checks reads the draft state to run less
(ascent: `tests.yml` gives a draft the `draft` tier, which runs no test suite)
AND the second command prints a number above 0, a draft's green run is not the
full gate, and `gh pr ready` afterwards starts a second, full run. In such a rig
this step works with a ready pull request instead: open it with the same
command without `--draft`; on a second publish, mark the build's existing draft
ready (`gh pr ready <number>`) BEFORE the push (steps 1-5 above), so that the run of
the new head is the full one and no cancelled run is left on it. Its required
checks are pending from the first second and the branch protection keeps it
unmerged until they are green, so the wait, the judge and step 3's checks are
unchanged (`gh pr ready` there changes nothing). Every instruction in this file
to leave the pull request a draft still holds for a result that is not
approved or not green: on a red or conflicting result, convert it back first
(`gh pr ready <number> --undo`). Say in the close reason that the pull request
was opened ready under this rule. When either condition fails, the draft rules
above apply unchanged.

**A pull request that conflicts with its base never enters the wait
(reviewer-first, gc-gef2p8).** Right after you open (or confirm) the pull
request, read its merge state: `gh pr view <number> --json mergeable,mergeStateStatus`.
`UNKNOWN` means GitHub is still computing it: wait 10 seconds and read again,
up to six times. On `mergeStateStatus` `DIRTY` or `mergeable` `CONFLICTING`,
CI cannot run on the merge commit, and the wait below would end in "no checks
reported". Do not enter it. Instead:

- if `gc.build.publish_status` on the workflow root is already `conflicting`,
  fail this step: `gc.outcome=fail`, `gc.failure_class=hard`,
  `gc.build.publish_status=failed`, `gc.build.publish_reason=conflicting_unresolved`,
  and leave the pull request a draft;
- otherwise record `gc bd update "<workflow-root-id>" --set-metadata "gc.build.publish_status=conflicting"`
  and hand the build back to the fix loop for one local round, exactly as step 4
  below describes (findings report, `gc.build.fix_loop_root_id`, block on the
  loop root, release the claim). The report has one finding, a merge finding:
  the fix pass merges the default branch into the work branch, resolves the
  conflicts, re-runs its local checks, commits the merge with the `[skip ci]`
  tag and re-hands it off (`gc.build.handoff_commit`). When the loop closes and
  its re-review approved, run this protocol again from step 1.

Then wait for CI on the head sha, with a bound, and judge it with the pinned
gate script in manual mode, which reads check runs and commit statuses in both
shapes GitHub returns (never parse `statusCheckRollup` by hand):

1. Wait: `perl -e '$t=shift; $p=fork; exec @ARGV unless $p; $SIG{ALRM}=sub{kill "TERM",$p; exit 124}; alarm $t; waitpid $p,0; exit($? & 127 ? 128+($? & 127) : $?>>8)' 1500 gh pr checks <number> --watch --interval 30`.
   This `perl` wrapper is the time limit that works on macOS and Linux alike
   (GNU `timeout` is not installed on macOS, and a bare `alarm` before `exec`
   does not stop `gh`). It returns by itself when the checks finish (0: green,
   1: a check failed) and ends after 25 minutes (status 124), so it is not a
   blocking command of the kind the shell rules forbid. Status 128 or more
   means `gh` was ended by a signal: run it again. "No checks reported" means
   CI has not registered: wait a minute and run it again. If the judge in step 2
   prints `FAIL ZERO-RUNS` (the head has no check run and no workflow run: CI was
   never triggered, gc-1wa00k), send ONE more event, then wait and judge again;
   waiting alone never starts CI. Order of tries: (1) the branch is behind the
   default branch: `gh pr update-branch <number>` (a server-side merge commit,
   runs start within a minute); (2) the pull request is a draft, its review
   approved and the head tree equals the reviewed tree: `gh pr ready <number>`
   (it starts the `pull_request` runs, and step 3's ready gate is met only after
   a `PASS`: on a head with no run `gh pr ready --undo <number>` follows at once if
   the judge does not pass); (3) otherwise a second empty commit pushed now that
   the pull request exists (the first one can land before the pull request does
   and start nothing). Record the try as `gc.build.publish_zero_runs_event=<1|2|3>`
   on the workflow root: a value already there means the event was spent, so a
   head that still has no run fails this step hard (`gc.build.publish_reason=ci_never_registered`).
   A check that is
   running after the wrapper ends gets another bounded wait, three waits at
   most; a check that sat `queued` or `waiting` through a whole wait is stuck
   (gc-cs86us): rerun it ONCE, then wait once more. Find the run:
   `gh run list --commit <gc.build.publish_pushed_commit> --json databaseId,name,status,url --jq '.[] | select(.status=="queued" or .status=="waiting")'`;
   then `gh run cancel <run-id>`, wait until `gh run view <run-id> --json status --jq .status`
   prints `completed`, then `gh run rerun <run-id>`. Record the run id and URL
   in this step's notes and on the workflow root as `gc.build.publish_ci_rerun_run_id`
   (a run id already recorded there means the rerun was spent: do not rerun
   again). If the rerun's check sits `queued` or `waiting` through its whole
   wait too, fail this step as a hard failure naming the check and the run id,
   do not wait again.
2. Judge: `"$(gc formula list --json | python3 -c 'import json,os,sys; c=[os.path.join(os.path.dirname(p),"assets/scripts/checks/pr-ci-green.sh") for p in json.load(sys.stdin)["search_paths"]]; print([p for p in c if os.path.isfile(p)][-1])')" --repo <owner>/<repo> --pr <number> --commit <gc.build.publish_pushed_commit>`.
   Run from the launcher rig root. `PASS` means every required check on that
   head is complete and green (a failure the base branch also has passes with a
   `WARNING`; copy each `WARNING` line, with its URLs, into this step's close
   reason). Anything else, with exit 1, is a red or unfinished check.
3. On `PASS`: mark the pull request ready, `gh pr ready <number>`, record the
   PR URL, the pushed sha and the `PASS` line on the workflow root and this
   step, and close `gc.outcome=pass`.
   **Ready gate (gc-zb2a13).** Run `gh pr ready` only after the judge printed
   `PASS` for the sha that is the pull request's head right now, on every path
   through this step including the one where step 3 above found nothing to push.
   Before the command, read `gh pr view <number> --json headRefOid` and confirm
   it equals `gc.build.publish_pushed_commit`, and confirm
   `gh run list --commit <gc.build.publish_pushed_commit> --json databaseId --limit 1`
   is not empty. "No failures", "no checks reported", a branch with zero
   workflow runs, or a judge that was not run at all are not green: a pull
   request with zero check runs is never ready (its required contexts stay
   pending forever and the merge state stays BLOCKED). The one exception is the
   judge's own `Skip` for a repository that has no workflows at all; name it in
   the close reason. A pull request opened ready is a defect to repair now:
   `gh pr ready <number> --undo`, then run this protocol again. (Not one opened ready under "A rig whose CI tests a draft less" above.)
4. On a red required check, never retry CI blind (no `gh run rerun` of a
   failed required check unless the log shows CI's own machinery died, and
   then once, recording the run URL). Leave the PR a draft. (One opened ready under "A rig whose CI tests a draft less": `gh pr ready <number> --undo` now.)
   **Hand back to the fix loop ONCE.** Read `gc.build.publish_status` on the
   workflow root first. If it is already `ci_red`, this is the second red
   result: do not launch a second loop. Fail this step with reason
   `ci_red_unresolved` and the failing check names: `gc.outcome=fail`,
   `gc.failure_class=hard`, `gc.build.publish_status=failed`,
   `gc.build.publish_reason=ci_red_unresolved`,
   `gc.build.publish_ci_failures=<name>: <url>; ...`, and close with the check
   names in the reason. Otherwise (first red result), record the failing
   check names with their URLs on the workflow root:
   `gc bd update "<workflow-root-id>" --set-metadata "gc.build.publish_ci_failures=<name>: <url>; <name>: <url>" --set-metadata "gc.build.publish_status=ci_red"`.
   Then hand the build back to the fix loop for one more LOCAL round: write a
   findings report for the red checks (schema `gc.build.review.v1`, verdict
   `changes_required`, one finding per failing check with the job, the failing
   step and the decisive log lines from `gh run view <run-id> --log-failed`),
   record it as `gc.build.review_report_path`, and launch the fix loop exactly
   as `repair-review.md` step 2 shows, with this report as `findings_path`
   and `max_iterations` reduced by the attempts already made. Record the new
   loop root as `gc.build.fix_loop_root_id`, block THIS step on it
   (`gc bd dep add "<claimed-step-id>" "<loop-root-id>"`, confirmed with
   `gc bd dep list`), and release your claim with `gc bd --rig "<rig>" unclaim "<claimed-step-id>" --if-assignee "<assignee>"`
   instead of closing, as `decide-repair.md` does for a replacement loop. The
   engine readies this step again when the loop root closes. When it is
   readied again, read the loop's final re-review: if it approved, record the
   commit it reviewed as `gc.build.review_subject_commit` and
   `gc.build.review_verdict=approved` as `decide-repair.md` prescribes, then
   run this protocol again from step 1 (push without the skip tag, wait,
   judge). If it did not approve or `max_iterations` is spent, fail: record
   `gc.outcome=fail`, `gc.failure_class=hard`, `gc.build.publish_status=failed`
   and `gc.build.publish_reason=ci_red_unresolved`, leave the PR a draft.
   Publishing is the only step that runs CI, so a second red result after the
   local round (`gc.build.publish_status` already `ci_red`) is a result to
   report, never a reason to launch a second loop: CI must not become an
   open-ended loop.

**Report what the pre-push checks actually said (gc-4kgy1).** When a push runs
the repo's pre-push hooks, keep their output and quote the decisive lines in
this step's close reason: each hook's pass/fail line and, for a test run, the
test count and the final `OK` or `FAILED` line. Do not write that the checks
passed without that quote. If a hook fails, the push did not happen: fix the
cause or fail this step with the hook's output; never skip or bypass a hook to
get the push through. A failure in a test the branch itself adds or changes is
not a flake and is not resolved by resetting databases or retrying.

This is exactly the gap that shipped fernanja/ascent_app#2462 on continuation
root gcas-p0g3rr: the publish step reported "branch was already pushed at
approved commit 00c89571d" -- the previous blocked run's pre-repair head --
while the real approved commit (88bc1992f, three repair commits later) was
never pushed. The remote was never actually checked against the latest
approving review's own subject commit.
