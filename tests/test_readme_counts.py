"""The README states the size of the pattern library, so adding a pattern must update it.

Small, and the same class of drift as the results tables: a number written in prose once
and then left behind by the thing it describes. "9 gas + 7 vuln patterns, 21
preconditions, 6 properties" is the first concrete claim a reader meets about the seed
library, and nothing checked it.

This does not make the counts generated -- they change rarely and a marker would be
heavier than the problem. It makes adding a pattern fail until the sentence is corrected,
which is the cheap half of the same mechanism.
"""
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from solsmith.kg.patterns import (
    load_patterns,
    load_preconditions,
    load_security_properties,
)
from solsmith.kg.schema import PatternFamily

CLAIM = re.compile(
    r"(\d+)\s+gas\s*\+\s*(\d+)\s+vuln patterns,\s*(\d+)\s+preconditions,\s*(\d+)\s+propert")


def test_the_readme_states_the_library_it_ships():
    m = CLAIM.search((ROOT / "README.md").read_text())
    assert m, "README no longer states the pattern-library counts in the expected shape"
    gas, vuln, preconds, props = (int(g) for g in m.groups())

    patterns = load_patterns()
    assert gas == sum(p.family is PatternFamily.GAS for p in patterns)
    assert vuln == sum(p.family is PatternFamily.VULN for p in patterns)
    assert preconds == len(load_preconditions())
    assert props == len(load_security_properties())


# ------------------------------------------------- headline figures quoted in prose

def _arm_figures() -> dict[str, dict]:
    """Verified, attempts, survival and benign divergence, per arm, from the artefacts."""
    import json
    import sys

    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root / "scripts"))
    from results_table import arm_stats, blindness

    out = {}
    for name, fname in (("rules", "rq1-smartbugs-deterministic.json"),
                        ("llm", "rq1-smartbugs-llm.json")):
        path = root / fname
        if not path.exists():                                   # pragma: no cover
            continue
        d = json.loads(path.read_text())
        out[name] = {**arm_stats(d), "benign": blindness(d)["benign divergence"]}
    return out


def test_the_readme_headline_comparison_matches_the_artefacts():
    """The one paragraph a reader takes the result from, checked against the data.

    `results_table.py --check` guards the *generated* blocks, and this paragraph is not
    one -- it is hand-written prose quoting the same figures. So it drifts silently, and
    it had: a re-measurement took the rule arm from 176 attempts to 186 and its benign
    divergences from 6 to 9, the generated tables followed, and this sentence still said
    "63 of 176 (36%)" and "the rule-based patcher's 6".

    Numbers rather than a sentence pattern, so the prose can be rewritten freely and only
    a genuine disagreement fails. Stated as "what must appear somewhere in the README",
    which is the weakest check that still catches the drift.
    """
    figures = _arm_figures()
    if "rules" not in figures or "llm" not in figures:           # pragma: no cover
        import pytest
        pytest.skip("corpus artefacts not present in this checkout")

    text = (ROOT / "README.md").read_text()
    missing = []
    for arm, f in figures.items():
        claim = f"{f['verified']} of {f['attempts']}"
        if claim not in text:
            missing.append(f"{arm}: expected {claim!r} (survival {f['survival']:.0%}, "
                           f"benign divergence {f['benign']})")
    assert not missing, (
        "the README's headline comparison disagrees with the committed artefacts:\n  "
        + "\n  ".join(missing)
        + "\n\nThese are hand-written prose, so `results_table.py --write` does not fix "
          "them. Update the sentence, or re-check the arm."
    )


PROVISIONAL = "The attempt ratio is provisional"


def test_the_provisional_caveat_matches_whether_the_arms_actually_match():
    """A hand-written caveat must not outlive the condition it describes.

    The README's headline compares two arms. When they were last measured with different
    settings -- the rule arm at a 900s per-contract limit, the LLM arm still at 300s -- the
    cross-arm ratio is not a like-for-like figure, and the paragraph says so. The generated
    tables get that warning from `provenance_warning`, which disappears on its own; this
    sentence does not, and would sit there claiming a mismatch long after the arms agreed.

    So the same source decides both. If the arms match and the caveat is still present it
    is stale; if they do not match and it is missing, the README states a comparison it
    has no right to. Either way this fails and names which.
    """
    import json
    import sys
    from pathlib import Path as _P

    sys.path.insert(0, str(_P(__file__).resolve().parents[1] / "scripts"))
    import results_table as rt

    arms = {name: json.loads(p.read_text()) if p.exists() else None
            for name, p in rt.ARMS.items()}
    if not all(arms.values()):                                  # pragma: no cover
        pytest.skip("both corpus arms are needed to judge this")

    mismatched = bool(rt.provenance_warning(arms))
    present = PROVISIONAL in (ROOT / "README.md").read_text()

    if mismatched and not present:
        raise AssertionError(
            "the arms were measured differently and the README's headline compares them "
            "anyway:\n" + rt.provenance_warning(arms))
    if present and not mismatched:
        raise AssertionError(
            f"the arms now match, so {PROVISIONAL!r} is stale -- remove that sentence "
            "from README.md")
