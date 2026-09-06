"""Compiler-version gating: three patterns depend on it and nothing tested it.

`gas.unchecked_increment` is only meaningful from 0.8.0, where the compiler inserts the
overflow check the rewrite removes. `vuln.explicit_overflow_check` is only *needed*
before 0.8.0, where it does not. `gas.custom_errors` needs 0.8.4. So the version decides
which half of the arithmetic library is applicable, and the corpus is 142/143 Solidity
0.4.x -- the side the boundary falls on is not a detail.

`FunctionFacts.solc_version` came from a detector that returned `"0.8.0"` when it could
not tell. On this corpus that is the worst available guess: it makes every legacy
contract look modern, offers it a rewrite that predates its compiler, and denies it the
only repair its class has. The fix is to say "unknown" and satisfy no range.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.kg.patterns import load_patterns, load_preconditions
from solsmith.retrieval.constraints import FunctionFacts, active_preconditions
from solsmith.retrieval.retriever import ConstrainedRetriever

PRECONDS = load_preconditions()
MODERN_ONLY = "gas.unchecked_increment"      # requires solc_gte_0_8_0
LEGACY_ONLY = "vuln.explicit_overflow_check"  # requires solc_lt_0_8_0


def _active(version: str) -> set[str]:
    return active_preconditions(PRECONDS, FunctionFacts("f", "f()", "public", version))


def test_a_legacy_compiler_is_below_the_boundary_and_not_above_it():
    a = _active("0.4.26")
    assert "solc_lt_0_8_0" in a
    assert "solc_gte_0_8_0" not in a
    assert "solc_gte_0_8_4" not in a


def test_a_modern_compiler_is_above_the_boundary_and_not_below_it():
    a = _active("0.8.20")
    assert "solc_gte_0_8_0" in a
    assert "solc_gte_0_8_4" in a
    assert "solc_lt_0_8_0" not in a


def test_the_boundary_itself_is_inclusive_below_and_exclusive_above():
    """0.8.0 has the checks, so it is `gte` and not `lt`."""
    a = _active("0.8.0")
    assert "solc_gte_0_8_0" in a
    assert "solc_lt_0_8_0" not in a
    assert "solc_gte_0_8_4" not in a


def test_an_unknown_version_satisfies_no_range():
    """Refusing to guess is the point: both wrong guesses cost something.

    Guessing high offers `unchecked` arithmetic to a compiler with no built-in check.
    Guessing low proposes a guard the compiler already inserts. Neither precondition
    holds when the version is unknown, and the exclusion reason then names them.
    """
    a = _active("")
    assert "solc_gte_0_8_0" not in a
    assert "solc_lt_0_8_0" not in a
    assert "solc_gte_0_8_4" not in a


def test_a_malformed_version_excludes_rather_than_raising():
    """A ValueError here would abort retrieval for the whole function."""
    for junk in ("unknown", "v0.8", "0.x.1", "..."):
        assert "solc_gte_0_8_0" not in _active(junk), junk


def test_a_build_metadata_suffix_still_parses():
    """solc reports `0.8.20+commit.a1b79de6`, and that is a known version."""
    assert "solc_gte_0_8_0" in _active("0.8.20+commit.a1b79de6")


# ------------------------------------------------------------------ through retrieval

def _retrieve(version: str):
    facts = FunctionFacts("f", "f()", "public", version)
    r = ConstrainedRetriever(None, load_patterns(), PRECONDS).retrieve(facts)
    return {c.pattern.id for c in r.candidates}, r.excluded


def test_a_legacy_contract_is_never_offered_a_modern_rewrite():
    """The consequence, named as a pattern rather than as a precondition id."""
    cands, excluded = _retrieve("0.4.26")
    assert MODERN_ONLY not in cands
    assert "solc_gte_0_8_0" in excluded[MODERN_ONLY]


def test_an_unknown_version_is_offered_neither_side():
    """And the reason says which precondition was missing, so the gap is diagnosable."""
    cands, excluded = _retrieve("")
    assert MODERN_ONLY not in cands
    assert LEGACY_ONLY not in cands
    assert "solc_gte_0_8_0" in excluded[MODERN_ONLY]
    assert "solc_lt_0_8_0" in excluded[LEGACY_ONLY]
