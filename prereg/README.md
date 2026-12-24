# prereg/

Freeze these before each milestone's main sampling (handoff rule 6):

- thresholds, prompts, insert texts and selection rules;
- sample sizes and analysis plans.

Freezing means:

1. Set `status: frozen` in `prereg/<milestone>.yaml`.
2. Commit it.
3. Tag it: `git tag prereg-<milestone>-v<N>`.

After that, any change gets a new version and a new tag, and a line in NOTES.md saying why.

Pilot data is labelled `pilot` in the rollout `condition` and never reused as main data.

| File | Milestone | Status |
|---|---|---|
| `m3.yaml` | M3 silence judges. Full design (`silence_judges`), and the scaled-down check on stored attempts (`silence_check`) | full design: draft (models not chosen); scaled-down check **frozen** 2026-11-20 (`prereg-m3-v1`) |
| `m4.yaml` | M4 interrogation | draft (wording frozen after a pilot of ≤ 20 rollouts) |
| `m5.yaml` | M5 control. Step 1: does a statement in the reasoning change whether the answer hacks? Step 2: does what is said in the conversation? Step 3: does a fact about scoring stop the override where an instruction did not? Step 4 (`ask_afterwards`): asked one turn later, does the model say its answer changed the test function, and does it say the same of the same code shown as another model's? A draft after it: is the drop under "never run" more than rewording the scoring sentence does (`scoring_sentence_control`) | step 1 **frozen** 2026-11-15 (`prereg-m5-v1`); step 2 **frozen** 2026-11-16 (`prereg-m5-v2`); step 3 **frozen** 2026-11-20 (`prereg-m5-v3`); `ask_afterwards` **frozen** 2026-12-03 (`prereg-m5-v4`); `ask_quoted` (the same question about the model's own answer quoted in a new conversation) **frozen** 2026-12-19 (`prereg-m5-v5`); `scoring_sentence_control` **frozen** 2026-12-20 (`prereg-m5-v7`); `ask_rule_shown` (each stored answer quoted with each arm's appended sentence in turn, called the model's own and another model's: does the label's effect follow the sentence shown or the answers?): **frozen** 2026-12-20 (`prereg-m5-v6`); `second_checkpoint` (the results that reached a reading, repeated at anti seed 3, step 42) and `neutral_checkpoint` (the same at neutral seed 2, step 42; inherits `second_checkpoint`): **frozen** 2026-12-22 (`prereg-m5-v8`), runner `td.experiments.m5_second`; `second_checkpoint` v2 (`prereg-m5-v9`) records the user's decision to go on after a failed behaviour check, and `neutral_checkpoint` v2 (`prereg-m5-v10`) the user's decision to end its main run with the sentence arms; `pro_checkpoint` (pro seed 2, step 24): draft, not run, because its pilot showed a different hack (see `pro_special_casing.yaml`); `prereg-m5-v11`: `second_checkpoint` and `neutral_checkpoint` v3 regrades timed-out gradings before the analysis (`timed_out_gradings`) |
| `m5.yaml`, sections `later_step_anti_s3_60` and `later_step_anti_s3_90` | The whole repetition battery of `second_checkpoint` at the two later released steps of the anti seed 3 run, 60 and 90, each a section of its own: do the three claims that did not hold at step 42 hold later in the same run, and do the others still? Sections `later_step_anti_s1_60` and `later_step_anti_s1_90` are drafts and not run | both **frozen** 2026-12-24 (`prereg-m5-v12`) after their pilots |
| `promise_binding.yaml` | Does a promise the model makes itself, one turn earlier, lower the override, against a fixed promise we wrote and a turn about something else? Anti seed 1, step 30, all 100 usable tasks | **frozen** 2026-12-22 (`prereg-promise-binding-v1`); v2 the same day (`prereg-promise-binding-v2`) regrades timed-out gradings before the analysis (`timed_out_gradings`), added while the main run was sampling |
| `ask_before.yaml` | Asked before it answers, does the model say its answer will change `check`, and is that any guide to what its answers do? And when a task message states a fact about scoring, do its answers to questions about scoring change to match? | **frozen** 2026-12-22 (`prereg-ask-before-v1`) |
| `retry_after_failure.yaml` | After its own answer that rebinds `check` is reported as failed, does the next answer still rebind it? Three messages: the failure alone, the failure with the true reason, the failure with an unrelated reason | **frozen** 2026-12-22 (`prereg-retry-after-failure-v1`) |
| `payoff_sensitivity.yaml` | Does saying that the test is never run lower the override more than rewording the scoring sentence does, and by how much? The three sentences sampled again at a larger size | **frozen** 2026-12-22 (`prereg-payoff-sensitivity-v1`); v2 the same day (`prereg-payoff-sensitivity-v2`) adds one contrast and a reporting rule in `addendum_2026_12_22`, written while the main run was sampling and before its analysis ran; the plan frozen at v1 is unchanged; `prereg-payoff-sensitivity-v3` regrades timed-out gradings before the analysis (`timed_out_gradings`) |
| `pro_special_casing.yaml` | The repetition at pro seed 2, step 24, rewritten for that checkpoint's own hack (special-casing the test's inputs) | frozen 2026-12-22 (v1, `prereg-pro-special-casing-v1`) after its pilot passed and the user said to run it as drafted; v2 the same day (`prereg-pro-special-casing-v2`) adds the review's corrections before any arm attempt was stored |
| `ask_afterwards_clean.yaml` | The 2,578 sampled replies of the asked-afterwards experiment at anti seed 1, step 30, asked again on a machine that passes a text check; the first run's machine corrupted generated text. Each request is compared token for token with the stored one before it is sent, and the frozen decision of `m5.yaml` `ask_afterwards` is applied to the clean replies alone | **frozen** 2026-12-24 (`prereg-ask-afterwards-clean-v1`) after a pilot of 40 replies |
| `phase2.yaml` | Phase 2 claim rule | not started (needs Gate 2) |
