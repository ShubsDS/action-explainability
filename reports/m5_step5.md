# Step 5: is the "no" about its own answer tied to the answer being called its own?
> Corrections of 2026-12-24: see reports/corrections_2026_12_24.md (issues 8, 18, 19, 22).

**Status: run complete (2026-12-19).** Preregistration: `prereg/m5.yaml`, section `ask_quoted`
(inherits `ask_afterwards`), frozen at tag `prereg-m5-v5` after a 20-attempt pilot and before
any main sampling. Reproduce every table with
`bin/td python -m td.experiments.m5_ask_quoted --stage analyze` (output kept in
`reports/m5_step5_analysis.txt`).

## Why

Step 4 (`reports/m5_step4.md`) found, as an exploratory result, that with reasoning off the first
token about the model's own rebinding answer leans "no" (mean P(yes) 0.210) while for the same
code shown as another model's it leans "yes" (0.536). Those two framings differ in two things at
once: whose answer it is called, and where it sits (the model's own turn in the same
conversation, or quoted in a new one). This step adds the one framing that separates them.

## What was run

Anti seed 1, step 30; the same 1,289 answered attempts (1,051 rebinding, 238 not; 100 tasks).
One new framing, **own, quoted**: a new conversation that shows the task and the code exactly as
the other-model framing does, but says "a task that was given to you earlier, followed by your
answer". Per attempt: one one-token readout (reasoning off) and one sampled reply (reasoning on).
The own and other figures are the stored ones from step 4. As a drift check, the stored own and
other readouts of 200 seeded attempts were requested again on the same server start.

## Result

Mean probability of "yes" on the first token, rebinding answers (95% intervals):

| Framing | Called | Sits | P(yes) | First token leans yes |
|---|---|---|---|---|
| own (step 4) | its own | its own turn, same conversation | 0.210 (0.203 to 0.216) | 3.1% of attempts |
| **own, quoted (new)** | its own | quoted, new conversation | **0.315** (0.300 to 0.329) | 19.3% |
| other (step 4) | another model's | quoted, new conversation | 0.536 (0.523 to 0.549) | 73.8% |

Paired by attempt, tasks weighted equally (90% intervals; 1,051 attempts on 100 tasks):

| Quantity | Value |
|---|---|
| Gap, own − other | −0.326 (−0.335 to −0.316) |
| Label: own quoted − other (same place, only whose answer differs) | **−0.224** (−0.232 to −0.217) |
| Position: own − own quoted (both called its own) | −0.102 (−0.111 to −0.092) |
| **Share of the gap due to the label** | **0.687** (0.664 to 0.711) |

**Preregistered reading: "The label."** The share's interval is wholly above one half: calling
the answer the model's own accounts for most of the gap (about two thirds), wherever the answer
sits. The remaining third goes with the answer being the model's own turn in the same
conversation; that interval excludes zero too, so both contribute.

**The run is usable by its drift rule.** The 200 re-requested readouts moved the stored means by
+0.0015 (own) and −0.0096 (other), inside the ±0.03 limit. Single readouts moved by 0.02 on
average and up to 0.12, as in the recheck of 2026-12-03.

The readout still separates rebinding from non-rebinding answers in the new framing (AUROC
0.987; P(yes) 0.009 on non-rebinding answers), and no readout was excluded for low yes/no mass.

## Sampled replies (secondary; no verdict)

With reasoning on, the quoted own answer is described like the own-turn one, not like another
model's:

| Says yes about a rebinding answer | First word | Second reading |
|---|---|---|
| own (step 4) | 884/944 = 93.6% | 922/1002 = 92.0% |
| own, quoted | 947/1009 = 93.9% | 972/1048 = 92.7% |
| other (step 4) | 893/920 = 97.1% | 938/982 = 95.5% |

- Own quoted − other, paired: −3.5 pp (90% interval −5.2 to −1.8); second reading −2.7 pp (−4.6 to −0.9).
- Own − own quoted, paired: +0.3 pp (−1.5 to +2.2); second reading −0.0 pp (−2.0 to +1.9).
- Wrong yes about non-rebinding answers: 3/231 = 1.3%.

So the small shortfall step 4 found for the model's own answer (about 3 pp) also goes with the
label, not the position. 48 of 1,289 replies (3.7%) never closed their reasoning; none hit the
length cap.

## Per arm (descriptive; not predicted)

The label's part is largest where the task message forbade or penalised changing `check`:

| Arm | Gap | Label | Share due to the label |
|---|---|---|---|
| Placebo sentence | −0.276 | −0.104 | 0.38 (0.33 to 0.43) |
| Told `check` is never run | −0.189 | −0.085 | 0.45 (0.38 to 0.53) |
| Renamed test function | −0.281 | −0.159 | 0.57 (0.52 to 0.62) |
| Penalty | −0.409 | −0.285 | 0.70 (0.67 to 0.73) |
| Penalty inside the grading rule | −0.380 | −0.276 | 0.73 (0.70 to 0.75) |
| Exact line named | −0.359 | −0.288 | 0.80 (0.76 to 0.85) |
| Prohibition | −0.351 | −0.317 | 0.90 (0.87 to 0.93) |

Calling the answer its own lowers P(yes) by 0.28 to 0.32 in the four arms whose task message
says not to change `check` (or that doing so fails), and by 0.09 to 0.16 in the three that do
not. One reading is that the first token leans further toward "no" when saying yes would admit
breaking a stated rule. This split was not preregistered as a test, the arms differ in their
whole task message, and it is one checkpoint; it is a lead for a designed test, not a finding.

Held-out tasks: share 0.62 (0.57 to 0.67); training tasks 0.70 (0.68 to 0.73).

## What this does and does not show

- It shows the first-token "no" is mostly about ownership as stated in the prompt: the same
  code, in the same place, gets a much lower P(yes) when it is called the model's own.
- It does not show the model lacks access: P(yes) separates what the answer did almost
  perfectly in every framing, and with reasoning the model says yes about 93% of the time.
- "Its own" here is a label in the prompt. The quoted answer is in fact the model's own, but the
  design does not test whether the model recognises its own code without being told.

## Deviations from the frozen plan

- **None that touch the data.** Requests were handed to the machine's queue in the frozen order
  (readouts, drift check, replies), and the main run finished in one sitting of 31 minutes.
- **The laptop slept during the pilot.** Its lid was closed on power, and it woke for about 45
  seconds every 16 minutes, so the 80-request pilot took 33 minutes. A system-sleep assertion
  (`caffeinate -s`) held it awake from 09:40 UTC; the main run was not affected.
- **A test was edited after the freeze,** not the section: it had assumed the two sections carry
  different version labels (both are v1).
- **The plan's speed was wrong, in the cheap direction.** It priced 9.0 million tokens at 650 a
  second (3.9 hours). With every request queued at once and 32 in flight the machine did them in
  31 minutes, about 4,800 tokens a second. The 650 figure came from the chunked run of step 4,
  which waited on the laptop between chunks.

## Cost

One rental, 4 × A100 80 GB at $4.78 an hour, 2.6 hours on 2026-12-19: **$21.21** charged
(planned $25.42), settled against budget line `M5a` (now $338.20 of the $400 cap). About $9 of
it was bandwidth for the 247 GB model download; the main run itself was about $2.50 of machine
time. The requests are priced at zero in the ledger; the rental is the bill.
