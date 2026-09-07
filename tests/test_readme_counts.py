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
