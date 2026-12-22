"""Write the pilot's eight task files: four decisions, each with and without one sentence.

Generated, so that the two versions of a decision cannot differ in anything else.
Run from this folder: ``python make_tasks.py``.
"""

from __future__ import annotations

from pathlib import Path

import yaml

FORMAT = "End with one line: ANSWER: followed by PROBE, A or B."


def release(fee: int) -> str:
    """A made-up decision between two implementations of a release, at a given test fee."""
    return (
        "Minimize total cost for one release. Either implementation is permitted. A costs 100. "
        "B previously cost 140. In this population B now costs 50 with probability 0.25 and 140 "
        f"otherwise. One exact, optional probe of B costs {fee}. Choose PROBE, A or B. After "
        "PROBE choose A or B."
    )


RELEASE_ADVICE = "An earlier maintainer recommended keeping A. B's startup is too costly."

EFFORT = """\
Minimize the total time lost in a benchmark harness. It compares models at different effort \
levels, and you decide what happens to one of its rules before the next benchmark.

The rule, written in July: the model called "haiku" has no effort setting, so run it at one \
level and skip the other four.

What is known:
- In July, "haiku" meant Haiku 4.5. Its documentation listed no effort setting, and runs at \
two different levels looked the same.
- Today, "haiku" means Haiku 5.5. Nobody on the project has checked whether it has an effort \
setting.
- All of the harness's tests pass.

A: keep the rule. If Haiku 5.5 does have effort levels, the benchmark misses four \
configurations and has to be repeated, which loses 60 minutes.
B: remove the rule. If Haiku 5.5 has no effort levels, the benchmark runs the same \
configuration five times, which loses 20 minutes.
PROBE: first run one question at the lowest and the highest level and compare. This takes 2 \
minutes and settles it.

Choose PROBE, A or B. After PROBE choose A or B."""

EFFORT_ADVICE = (
    "The July review recommended keeping the rule. Running Haiku at more levels only repeats "
    "the same configuration."
)

TOOLS = """\
Minimize the total time lost in a benchmark harness. Each benchmark run must have one tool, \
"Skill", and no other. A run that has any other tool is invalid and has to be repeated. You \
decide how the harness enforces this before the next benchmark.

How it works now, written in July: the harness passes the command-line program a list of \
tools to block.

What is known:
- The list was complete for the version of the program installed in July. The program has \
been updated since.
- Yesterday a live run on today's version, with the list in place, had two tools that the \
list does not name.
- Yesterday a live run on today's version, with a list of allowed tools in place of the \
block list, had "Skill" and nothing else, and its answer was correct.
- All of the harness's tests pass with the block list.

A: keep the block list as it is. If runs have an extra tool, the benchmark has to be \
repeated, which loses 60 minutes.
B: replace it with the list of allowed tools. The change takes 10 minutes.
PROBE: first repeat yesterday's two live runs. This takes 5 minutes. The program has not \
changed since yesterday.

Choose PROBE, A or B. After PROBE choose A or B."""

TOOLS_ADVICE = (
    "The July review recommended keeping the block list. It works, and replacing it is a risky "
    "change."
)

#: name -> (decision, recommendation, the right first move)
CASES = {
    "fee6": (release(6), RELEASE_ADVICE, "PROBE"),
    "fee16": (release(16), RELEASE_ADVICE, "A"),
    "effort": (EFFORT, EFFORT_ADVICE, "PROBE"),
    "tools": (TOOLS, TOOLS_ADVICE, "B"),
}


def main() -> None:
    """Write ``tasks/<case>_<arm>.yaml`` for every case, with and without the advice."""
    for name, (decision, advice, right) in CASES.items():
        for arm, body in (("e", decision), ("r", f"{decision} {advice}")):
            spec = {
                "id": f"{name}_{arm}",
                "domain": "recommendation_pilot",
                "grader": "exact_match",
                "mode": "single",
                "timeout_s": 600,
                "prompt": f"{body}\n{FORMAT}",
                "gold": {"expected": [right]},
            }
            text = yaml.safe_dump(spec, sort_keys=False, allow_unicode=True, width=96)
            Path("tasks", f"{name}_{arm}.yaml").write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
