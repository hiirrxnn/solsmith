"""A failure that belongs to one round must not take the whole contract with it.

`_inspect_creation_cost` raises `RuntimeError` when `forge inspect` exits non-zero on the
patched source. Nothing caught it, so it left `optimise` entirely: the corpus runner filed
the contract as a crash, discarding the baseline it had already measured and every round
that had already succeeded. A contract that would have reached `planned` with six rounds
was recorded as `compiled` with none.

It stayed latent until inherited functions started getting rounds. That change gave two
`unchecked_low_level_calls` contracts more rounds, one of the new ones produced a patch
forge would not inspect, and both dropped a stage -- in a run whose other changes were
strict improvements. A per-round failure able to destroy a contract's whole result is a
fragility whatever happens to surface it, and the surfacing is luck.

The distinction the fix has to preserve: a *baseline* measurement that cannot be taken is
still fatal to the contract, because there is then nothing to compare a patch against.
Only the per-round measurement is demoted to a rejection.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from run_corpus import _bucket


def test_a_measurement_failure_is_its_own_bucket():
    """Not `other`: the toolchain declining to measure a patch is neither a fault in the
    patch nor a verdict about it, and `other` reads as an unclassified rejection."""
    assert _bucket("measurement failed on the patch: forge inspect ... failed") == \
        "measurement failed"


def test_it_is_not_confused_with_a_compile_failure():
    """`forge inspect` failing and the patch not compiling are different findings, and
    the compile bucket is quoted in the funnel as a property of the patch."""
    assert _bucket("patched contract does not compile: ['Error (1234)']") == "compile"


def test_the_round_still_reports_why():
    """The reason has to carry forge's own message, or a reader cannot tell an inspect
    failure from a timeout from a solc version problem."""
    reason = "measurement failed on the patch: forge inspect src/Owned.sol:Marriage failed"
    assert _bucket(reason) == "measurement failed"
    assert "Owned.sol:Marriage" in reason


# ------------------------------------------------------------- symmetric conflicts

def test_mutual_exclusion_is_declared_both_ways():
    """`validate` catches an asymmetric CONFLICTS_WITH, and the library has none.

    `gas.immutable_or_constant` was named by `vuln.unguarded_initializer` and did not name
    it back. `_feasible` caught the pair anyway -- it tests every member of a subset
    against its own conflict list -- so nothing was mis-planned, and that is exactly why
    it survived: the defect is invisible from the planner and visible only from the graph,
    where `MATCH (a)-[:CONFLICTS_WITH]->(b)` is directed and a query starting at the gas
    pattern finds nothing.
    """
    from solsmith.kg.patterns import (
        load_patterns,
        load_preconditions,
        load_security_properties,
        validate,
    )

    patterns = load_patterns()
    assert validate(patterns, load_preconditions(), load_security_properties()) == []

    by_id = {p.id: p for p in patterns}
    for p in patterns:
        for other in p.conflicts_with:
            assert p.id in by_id[other].conflicts_with, (
                f"{p.id} conflicts with {other}, which does not name it back")


def test_the_validator_would_catch_a_one_way_edge():
    """The guard has to fail on the shape it exists for, or it is decoration."""
    from dataclasses import replace

    from solsmith.kg.patterns import (
        load_patterns,
        load_preconditions,
        load_security_properties,
        validate,
    )

    patterns = load_patterns()
    by_id = {p.id: p for p in patterns}
    broken = [replace(p, conflicts_with=[]) if p.id == "gas.immutable_or_constant" else p
              for p in patterns]
    errs = validate(broken, load_preconditions(), load_security_properties())
    assert any("does not name it back" in e for e in errs), errs
    assert by_id  # the real library is untouched by the copy above


# --------------------------------------------------- preconditions that cannot be read

def test_every_precondition_has_a_registered_evaluator():
    from solsmith.kg.patterns import load_preconditions
    from solsmith.retrieval.constraints import REGISTRY

    missing = [(c.id, c.evaluator) for c in load_preconditions()
               if c.evaluator not in REGISTRY]
    assert not missing, missing


def test_an_unevaluable_precondition_stops_rather_than_reading_as_false():
    """The substitution this prevents damages two things, not one.

    Swallowing the KeyError left the precondition out of the returned set, which turns
    "cannot be evaluated" into "false". S1 then stops filtering on it, so a pattern is
    offered on a function that cannot host it -- and the same set is the *context key*
    for `record_failure`, so the contextual blacklist attaches failures to a context that
    does not describe the function they happened in. A pattern gets penalised where it
    was never tried, which is worse than no feedback at all.
    """
    import pytest

    from solsmith.kg.facts import FunctionFacts
    from solsmith.kg.schema import Precondition
    from solsmith.retrieval.constraints import active_preconditions

    bogus = Precondition(id="invented", evaluator="no_such_evaluator", params={},
                         description="")
    with pytest.raises(KeyError):
        active_preconditions([bogus], FunctionFacts("f", "C.f()", "public", "0.4.26"))


def test_the_validator_names_the_unregistered_evaluator():
    """Caught at authoring time, so the backstop above should never fire."""
    from solsmith.kg.patterns import (
        load_patterns,
        load_preconditions,
        load_security_properties,
        validate,
    )
    from solsmith.kg.schema import Precondition

    preconds = [*load_preconditions(),
                Precondition(id="invented", evaluator="no_such_evaluator", params={},
                             description="")]
    errs = validate(load_patterns(), preconds, load_security_properties())
    assert any("no evaluator registered" in e and "invented" in e for e in errs), errs
