# Decisive workflow pilot: design

**Status: design only (2026-12-10). Nothing here has been run. No cell may run before the
pre-registration in the last section is committed and reviewed.**

*Context: a 24-session synthetic pilot (December 2026, kept in a private record) compared three workflow
defaults for coding agents. A review of it found that it identifies none of the three. This document
designs the version that could. Running it is a separate decision.*

## The three defaults under test

| Family | Default under test | Control arm | Treatment arm |
|---|---|---|---|
| H, handoff pointer | A fresh session should be pointed at the current handoff note | The note exists; nothing points at it | One line in the project's instruction file names it |
| S, discoverable skill | A house procedure belongs in a project skill | The procedure is a plain document among the reference files | The same text is a project skill in the skill menu; the prompt names neither |
| R, second reviewer | A second reviewer finds defects the first missed | One reviewer | A second reviewer, in three forms (see family R) |

All material is synthetic: invented projects, invented procedures and planted defects. No text from a real
repository enters a fixture, a prompt or a grader.

## What the first pilot could not show

- **Ceiling.** Every skill session passed, and the one planted review defect was found by the first
  reviewer. A difference between arms cannot appear where both arms score full marks.
- **One replication.** Each arm ran once or twice per case, so no interval could be drawn.
- **Launch order.** In every pair of sessions with identical input, the one launched first cost more
  (by 2% to 63%), because the second read the cache that the first wrote. Tokens differed by at most 1.6%.
- **The same reviewer twice.** The second reviewer was the same model with the same prompt and files,
  and no arm ran a mechanical check.
- **Answers by construction.** One review prompt named a file that stated the planted defects. One
  handoff question arose only because the harness fixed a name that the writer never saw.
- **Empty workspaces.** A five-file workspace with no instruction files is read whole by every session,
  with or without a pointer. Real sessions start under a large instruction load.

The review turned these into five requirements. The sections below take them in order.

## Requirement 1: tasks below ceiling in both arms

- **Calibration uses the control arm only.** Before the freeze, each candidate task runs 5 times in its
  control arm. A task is kept when its control pass rate lies in the band 0.2 to 0.8. The treatment arm
  is never run before the freeze, so no task can be tuned toward an effect.
- **Difficulty comes from realistic scale, not from traps.** The levers are the number of files, the
  number of stale notes, and the size of the instruction load, each capped at a value written into the
  pre-registration. A task that stays above 0.8 at the cap is reported as "at ceiling at realistic
  scale", which is itself a result, and leaves the confirmatory set.
- **Scores are counts, not one bit.** Every task has 6 to 10 independent scored checks. The pass rule and
  the per-check score are both frozen; the count carries more information per session than a pass flag.
- **A floor arm for family S**, in calibration only: the procedure is absent. It must score at most 0.1,
  which shows that the procedure text is needed at all.
- **The treatment arm's ceiling can only be seen afterwards.** A task whose treatment arm scores 0.95 or
  more is reported as a lower bound on the effect.

## Requirement 2: at least ten replications per arm

- **Size.** 4 tasks per family, 10 epochs per task and arm.
  - H: 4 × 2 arms × 10 = 80 sessions.
  - S: 4 × 2 arms × 10 = 80 sessions.
  - R: 4 artifacts × 10 primary reviews, plus 40 second reviews by the same model = 80 sessions, and 40
    reviews by a model of another family, which are not sessions of this CLI.
  - Total: 240 sessions, plus 60 calibration sessions that the analysis does not reuse.
- **What that size can detect.** With a pass/fail outcome and a two-sided 5% test, 10 per arm detects a
  difference of 0.35 against 0.65 with a power of 0.29, and 40 per arm with a power of 0.80 (normal
  approximation). So the confirmatory comparison is the family pooled over its four tasks, with task as
  a stratum. Single-task comparisons are descriptive.
- **The limit, stated in advance.** A true difference of 0.40 against 0.60 has a power of 0.45 at 40 per
  arm. A null result here therefore means "no difference of 30 points or more", not "no difference".
  The per-check counts narrow this; by how much is computed from the calibration variance at the freeze.

## Requirement 3: launch order

- **Alternate within each epoch.** For every task and epoch the arms launch back to back, control first
  in odd epochs and treatment first in even epochs. The order list is generated from a recorded seed
  and frozen.
- **Tokens are the cost measure.** Dollar cost is reported per arm with launch position as a covariate,
  and never compared across arms without it.
- **Harness change.** `expand_grid` orders cells as `(task, variant, model, effort, epoch)`
  (`src/claude_ablation_lab/grid.py:197-198`), which runs each variant as a block. The pilot needs an
  order option that interleaves variants within an epoch. Resume must still visit cells in the frozen
  order.

## Requirement 4: another model family, and a mechanical check (family R)

Each artifact-epoch produces four reviews of the same artifact: a primary review, a second review by the
same model in an independent session, a review by a model of another family, and the output of the
mechanical checks that exist in the fixture. The arms are compositions of these:

| Arm | Findings counted | Compared with | Measures |
|---|---|---|---|
| R0 | primary | — | one reviewer |
| R1 | primary ∪ same-model second | R0 | a second draw from the same model |
| R2 | primary ∪ other-family | R1 | a different family, beyond a second draw |
| R3 | primary ∪ mechanical | R0 | a mechanical check beside a reviewer |
| M | mechanical alone | R0 | what needs no reviewer |

- **Paired by construction.** All arms share the primary review, so each comparison is within an
  artifact-epoch.
- **Artifacts.** Two code changes, one research brief with its sources, one reader-facing text. Each
  carries 5 planted defects; each has a clean twin for false positives.
- **Defect classes, fixed per defect before launch:** (a) caught by a check that exists in the fixture
  (tests, type check, link and number checks); (b) catchable by a check nobody wrote; (c) a matter of
  judgment that no mechanical check finds. The result is a coverage table by class and arm.
- **No giveaway.** No prompt names a file that states a defect. Sources are present; an audit of them is
  not.
- **The other-family reviewer** runs read-only through the operator's wrapper for external model CLIs,
  with the same prompt and files. Its model and version are recorded from its own output.
- **Outcomes.** Recall over the planted defects, false findings on the clean twins, and tokens. A finding
  is matched to the frozen key by a mechanical matcher; unmatched findings go to a blinded human pass.
- **Not tested:** one reviewer given twice the budget. R1 costs two sessions, so its gain over R0 is
  reported per token as well.

## Requirement 5: the real instruction load

- **User level.** The lab's runner starts `claude -p` in the operator's own environment
  (`src/claude_ablation_lab/runner.py:454`), so the user-level instructions, rules and plugin skill menu
  load as they do in real sessions. That layer is private. It is never copied into this repository; the
  ledger records its byte count and sha256 only.
- **Project level.** Each fixture is a synthetic infra repository, mounted as a variant, with a project
  instruction file of the size the operator's real projects carry. The size is measured and written into
  the pre-registration.
- **Arms differ in one thing.** Within a family the two variants are the same commit except for the
  factor: the pointer line (H), or where the procedure text lives (S). In S the text exists exactly once
  per arm, never as a file and a skill together.

## Family H in detail

- **Workspace.** At least 60 files and 4 dated notes that look like handoffs. Only one is current; the
  others hold superseded decisions. It is not the newest by file name alone.
- **Task.** The reader continues the work and answers 8 checks whose correct answers differ between the
  current note and each stale one. Reading a stale note is therefore visible in the answers.
- **Recorded besides the score:** whether the current note was read, and the tool calls before it.
- **No harness-fixed names.** Every name the reader must use appears in the workspace.

## Family S in detail

- **Procedure.** A house procedure with 6 to 10 gradable steps and conventions that cannot be guessed (an
  ordering, a naming scheme, a required field). At least 30 other reference files surround it.
- **Menu check, per session.** The `system/init` event must list the skill in the treatment arm and must
  not list it in the control arm. Otherwise the cell is a configuration mismatch and the run stops. The
  first pilot lost one case because the skill never reached the menu.
- **Vendor route first.** Before building this family, check whether the CLI's own skill evaluation
  (`claude plugin eval`) already measures discovery; if it does, use it for that part.

## Open points, settled

- **Fixture path.** Workspaces live under the lab's worktree base, `~/.cache/claude-ablation-lab/worktrees`
  (`src/claude_ablation_lab/worktree.py:36`): outside every repository and outside the temp directory.
  - A headless session in a temp directory was once observed to load no project instructions. One
    observation is not a rule, so loading is proved, not assumed.
  - **Instruction canary with a control**, before every batch: two sessions in a canary variant under
    the same base. One variant's instruction file asks for a nonce in the reply; the other has no such
    line. The batch starts only if the first reply carries the nonce and the second does not.
  - The `none` variant uses a temp directory (`orchestrate.py:683`) and is not used in this pilot.
- **Funding check.** No script reads a credential or calls an account endpoint.
  - Per session: `--max-budget-usd`, as a runaway stop.
  - Per run: a launch ceiling (the frozen cell count plus the retry allowance), and a cost ceiling on the
    ledger's summed `cost_usd`. Reaching either stops the run. The lab has no summed ceiling today.
  - Between batches: the newest entry of the operator's local rate-limit log, which the interactive
    status line writes. The run continues only if that entry is recent and below a frozen share of the
    weekly window. Headless sessions do not write the log, so an interactive session must be open.
  - Batches: 8 sessions first, then batches of at most 40.
- **Model and effort.** Both are passed on every session and compared with the `system/init` event; a
  mismatch stops the run. Account defaults move, so no cell relies on one. One model and one effort level
  for the whole pilot, named by full ID at the freeze from the vendor's live model page.

## Analysis

- **Estimand per family:** the difference in mean score between arms, pooled over tasks with task as a
  stratum, with a bootstrap interval that resamples epochs within task.
- **Decision rule, frozen.** A default counts as supported when the interval excludes zero and the
  estimate reaches the minimum effect of interest. Otherwise the result is "not detected at this size",
  with the detectable size stated.
- **Runs.** First run primacy; at most 2 resume passes; a started cell is never relaunched to get a
  better answer. Infrastructure failures are excluded from quality and always reported
  (`docs/METHODOLOGY.md`, pre-registration section).
- **Answer parsing.** One parser, which accepts a fenced JSON block, frozen and tested before launch. The
  first pilot scored four readers 0 of 8 for a formatting rule and 8 of 8 without it.

## Cost

The first pilot cost $0.89 API-equivalent for 24 sessions, about $0.037 each. At that rate 240 sessions
cost about $9. That is a floor: these tasks are harder and start under a full instruction load, and this
lab's estimates commonly run 2 to 5 times a calibration floor. The 8-session batch sets the real figure,
and the run's cost ceiling is fixed from it before the main batches.

## Prerequisites

1. Issue #29: the per-task timeout reaches the subprocess, and a timeout keeps its transcript.
2. A working `.venv` (the current one points at a removed interpreter).
3. The interleaved order option, with tests.
4. The summed cost ceiling and the launch ceiling, with tests.
5. The instruction canary and the per-session menu check.
6. An adapter that records the other-family review as a row.
7. Graders tested offline against gold and negative answers, before any spend.

## Pre-registration, before any cell runs

One commit holds the task and grid files, the fixtures' commit ids, the graders with their offline test
results, the order seed, the caps named above, the model ID and effort, the minimum effect of interest
per family, and the decision rule. An adversarial review by three voices reads it before any quota is
spent, as this lab did before its showcase sweep. An amended specification goes to a fresh ledger.

## Not in this design

- Running the pilot.
- Human turns inside a session, and more than one primary model.
- The first pilot's harness. It is kept as a reference in a private record, and its scripts are not run.

## What stays uncertain

- Whether tasks can be kept inside the calibration band without becoming artificial.
- Whether the user-level layer changes between batches. Its hash is recorded per batch; a change is
  reported and splits the analysis.
- Whether one model's result carries to another. This pilot does not say.
