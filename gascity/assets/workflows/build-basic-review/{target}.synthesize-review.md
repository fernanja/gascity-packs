Synthesize the build-basic starter factory review.

Read the acceptance, test evidence, simplicity, and local-preflight review
reports. Deduplicate findings, preserve the source review lane for each
finding, and classify each item as required fix, missing evidence, or
residual risk. Treat a preflight iterate as a required fix, not missing
evidence — the lane ran the command itself, so a failure is a real defect.

A required fix is a defect of this change (owner's rule, Jon 2026-12-29, gc-7rxern): it names the
file and line, what is wrong, the smallest fix, and the one test that shows it.
A defect this change did not cause and does not touch is residual risk: file a
bead for it (`gc bd create`) and name the bead, so the fix lane is not sent
after it.

Also read `gc.build.code_review_context_path` from the workflow root bead. When
you carry a finding forward, include the source anchor and implementation
worktree from the context's `## Implementation Worktrees` section. If a finding
cites only a relative filename, resolve that filename relative to the
implementation worktree, never the launcher checkout. Required fixes must be
specific enough for the fix lane to act without guessing which worktree owns the
file.

Contract: `gc.work_dir` is the launcher rig root, not the implementation worktree.

When the root carries no `gc.work_dir`, the launcher rig root is the rig named by `gc.var.rig_name` on the root (`gc rig list --json` path), which is your session's `git rev-parse --show-toplevel`; use that and do not derive it from `--git-common-dir`.

Name the subject the synthesis judged, on one line, `Subject: <sha> on
<branch>`: the sha is `git -C <implementation worktree> rev-parse HEAD`,
resolved when you write the synthesis, and the finalize step compares it with
the worktree head before it records the approved subject (gc-185gyl).

Verify load-bearing facts before any wording concern: the SHAs, what actually
failed, and the failing code's content at the failure SHA. Correct or drop a
finding whose facts are wrong before carrying it forward.

Write one starter review synthesis under the build artifact root. The synthesis
must be short enough for a first-time factory user to scan, but concrete enough
for the fix lane to act without another planning pass.

Close with `gc.outcome=pass`,
`code_review.synthesis_path=<starter review synthesis path>`, and
`code_review.output_path=<starter review synthesis path>`.

Do not invoke provider-native subagents. Synthesis happens in this Gas City
fan-in lane.
