"""Shared test setup: import paths, the golden meals and a scripted stand-in for Granite."""
import json
import os
import re
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path[:0] = [os.path.join(ROOT, "api"), os.path.join(ROOT, "scripts")]

import food_lookup  # noqa: E402

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "golden_meals.json"), encoding="utf-8") as f:
    GOLDEN_MEALS = json.load(f)["meals"]


def food_named(name):
    return next(f for f in food_lookup.FOODS if f["name"] == name)


def pick_prompt_candidates(prompt):
    """{item number: [candidate names]} from the pick prompt, skipping its worked example."""
    items, current = {}, None
    for line in prompt.split("Foods:", 1)[1].splitlines():
        header = re.match(r"(\d+)\. ", line)
        option = re.match(r"\s+([a-j])\) (.*) \[", line)
        if header:
            current = items.setdefault(int(header.group(1)), [])
        elif option and current is not None:
            current.append(option.group(2))
    return items


class ScriptedGranite:
    """Answers each pipeline prompt the way a correct (or deliberately bad) Granite would.

    parse:     the parse step's answer (list of items), or raw text when a string
    expect:    per item, the entry name to pick, or None to answer "none"
    estimates: the estimate step's answer
    pick:      raw text for the pick step, to simulate garbled answers; overrides expect
    """

    def __init__(self, parse, expect=None, estimates=None, pick=None):
        self.parse, self.expect, self.estimates, self.pick = parse, expect or [], estimates or [], pick
        self.prompts = []
        self.missing = []  # expected entries that weren't among the candidates: a retrieval bug

    def __call__(self, prompt):
        self.prompts.append(prompt)
        if prompt.startswith("You turn a meal"):
            return self.parse if isinstance(self.parse, str) else json.dumps(self.parse)
        if prompt.startswith("For each food that was eaten, choose"):
            if self.pick is not None:
                return self.pick
            answer = {}
            for n, names in pick_prompt_candidates(prompt).items():
                want = self.expect[n - 1] if n <= len(self.expect) else None
                if want is None:
                    answer[str(n)] = "none"
                elif want in names:
                    answer[str(n)] = "abcdefghij"[names.index(want)]
                else:
                    self.missing.append(want)
                    answer[str(n)] = "none"
            return json.dumps(answer)
        if prompt.startswith("Estimate the nutrition"):
            return json.dumps(self.estimates)
        return "A balanced meal."
