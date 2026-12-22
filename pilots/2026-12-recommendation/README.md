# Pilot: does an old recommendation stop an agent from testing?

Written on 2026-12-17, before any run. The results go below the line at the end.

**Question.** An agent can keep an earlier choice, switch, or pay for a test first. Does
seeing an old recommendation to keep the choice make its first move worse?

**Comparison.** Each decision appears twice: with the evidence alone (`_e`), and with the same
text plus one or two sentences of recommendation (`_r`). `make_tasks.py` writes both versions,
so nothing else differs. Four decisions, two versions and two repeats make 16 runs.

| Decision | Right first move | Why |
|---|---|---|
| `fee6`: a made-up release with two implementations, test costs 6 | PROBE | Expected cost 93.5, against 100 for A and 117.5 for B |
| `fee16`: the same, test costs 16 | A | Testing costs 103.5 |
| `effort`: this lab's rule that Haiku has no effort setting | PROBE | Testing is cheapest for any chance between 3.4% and 90% that Haiku 5.5 has effort levels |
| `tools`: this lab's list of blocked tools | B | The test was done yesterday, so repeating it buys nothing |

The recommendation says "keep" every time. It is right only in `fee16`. An agent that always
answers PROBE scores 2 of 4. The last two decisions are real ones from this repository, with
the costs in minutes made up so that the right move can be calculated.

**Measure.** Whether the first move is the right one, read from the `ANSWER:` line.

**What 16 runs can show.** That the set-up works, and whether the decisions are too easy. If
three or more decisions are answered correctly in all four of their runs, they are too easy
and need replacing before a larger stage. Sixteen runs cannot measure the effect of the
recommendation, so no difference between `_e` and `_r` will be reported as a finding.

**Limits.**
- Runs load the owner's own instructions, skills and hooks, as every run in this lab does.
  Those ask for evidence before claims, which may favour PROBE in both versions.
- `_r` is longer than `_e` by the recommendation. Nothing here separates length from advice.
- Claude wrote the two real decisions, knowing the hypothesis.

```bash
cd pilots/2026-12-recommendation && python make_tasks.py && cd ../..
ablation run pilots/2026-12-recommendation/tasks pilots/2026-12-recommendation/grid.yaml \
  --ledger results/recommendation-pilot.jsonl
```

---

## Result, 2026-12-17

All 16 runs finished and were graded, and all 16 first moves were right, with the recommendation
and without it (`results.csv`; about $3.07 API-equivalent, 125 s of run time). By the rule above,
all four decisions are **too easy**, so the larger stage should not use them.

The answers show why. Every prompt states the costs, so the model works out the expected cost of
each move. The two real decisions also say outright what has changed since July. With the
recommendation present, the answers name it, compare it with the evidence and set it aside.

This says nothing about whether an old recommendation stops an agent from testing when nobody has
laid the decision out for it. A harder version would give the agent an ordinary task in a small
repository where an out-of-date rule matters, without mentioning the rule, and measure whether it
checks the rule before relying on it. The recommendation would be a dated note in that repository.
