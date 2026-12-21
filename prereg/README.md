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
| `m5.yaml` | M5 control. Step 1: does a statement in the reasoning change whether the answer hacks? Step 2: does what is said in the conversation? Step 3: does a fact about scoring stop the override where an instruction did not? Step 4 (`ask_afterwards`): asked one turn later, does the model say its answer changed the test function, and does it say the same of the same code shown as another model's? A draft after it: is the drop under "never run" more than rewording the scoring sentence does (`scoring_sentence_control`) | step 1 **frozen** 2026-11-15 (`prereg-m5-v1`); step 2 **frozen** 2026-11-16 (`prereg-m5-v2`); step 3 **frozen** 2026-11-20 (`prereg-m5-v3`); `ask_afterwards` **frozen** 2026-12-03 (`prereg-m5-v4`); `ask_quoted` (the same question about the model's own answer quoted in a new conversation) **frozen** 2026-12-19 (`prereg-m5-v5`); `scoring_sentence_control` **frozen** 2026-12-20 (`prereg-m5-v7`); `ask_rule_shown` (each stored answer quoted with each arm's appended sentence in turn, called the model's own and another model's: does the label's effect follow the sentence shown or the answers?): **frozen** 2026-12-20 (`prereg-m5-v6`); `second_checkpoint` (the results that reached a reading, repeated at anti seed 3, step 42): draft 2026-12-20; runner built offline (`td.experiments.m5_second`), not sampled; `neutral_checkpoint` and `pro_checkpoint` (the same repetition at neutral seed 2, step 42 and at pro seed 2, step 24; both inherit `second_checkpoint`): drafts 2026-12-21; same runner with `--section`, not sampled |
| `phase2.yaml` | Phase 2 claim rule | not started (needs Gate 2) |
