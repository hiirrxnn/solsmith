"""Every field of `ComparisonPolicy` must change the harness it is passed to.

`ComparisonPolicy` is built per round from the plan (`for_plan`), JSON-serialised into
`SOLSMITH_COMPARE_POLICY`, and handed to `forge test` as an environment variable. Nothing
read it. The generated harness never called `vm.envString`, `generate()` did not take a
policy, and no `.sol` file in the tree mentioned the variable -- so the object was
*write-only*, and the two flags `for_plan` exists to flip were the two that did nothing.

The failure is invisible from either end. Five of the six fields defaulted to `True` and
the harness compared those things unconditionally, so the policy and the harness agreed
by coincidence of defaults and every test of either half passed. Only a plan that flips a
flag can tell them apart, and the two patterns that flip one -- `gas.custom_errors` and
`gas.bitmap_role_packing` -- are absent from every committed artefact: the first requires
`solc_gte_0_8_4` on a corpus that is 142/143 Solidity 0.4.x, the second needs
`multiple_bool_mappings` and never matched. So this was latent, not live, and no reported
number moves. It would have gone live the first time the corpus included modern Solidity,
as a *false rejection* charged to the patcher: `gas.custom_errors` rewrites revert
payloads by construction, which is precisely why the policy switches that comparison off.

The meta-test at the bottom is the one that matters. Rather than pinning the two flags
that happen to be flipped today, it asserts that *every* boolean field changes the
rendered source -- which is the only check that stays true as fields are added, and the
generalisation of the defect class this repository keeps finding: a name that is declared,
displayed, and wired to nothing.
"""
from __future__ import annotations

import dataclasses

from solsmith.kg.schema import EquivalenceMode
from solsmith.verify.equivalence import ComparisonPolicy
from solsmith.verify.harness_gen import Entrypoint, generate


def _eps():
    return [Entrypoint(name="deposit", sig="deposit()", params=[], is_payable=True),
            Entrypoint(name="ratio", sig="ratio(uint256)", params=[("uint256", "a0")])]


def _render(mode=EquivalenceMode.STRICT, **kw) -> str:
    return generate("H", mode, "V", "V", "./o/V.sol", "./p/V.sol", _eps(), **kw)


# ------------------------------------------------------- the comparisons exist at all

def test_returndata_is_compared_by_default():
    assert "returndata divergence" in _render()


def test_revert_payloads_are_compared_by_default():
    """The half `compare_revert_data` named and the harness never performed.

    `retA`/`retB` were compared only under `if (okA)`, so two contracts that both revert
    were equivalent whatever they reverted *with*. A patch that changes a revert reason
    while leaving storage, logs and successful returndata identical passed as invisible.
    Off-chain consumers read those strings, which is why `no_offchain_revert_consumer`
    is a precondition of `gas.custom_errors` rather than an afterthought.
    """
    assert "revert payload divergence" in _render()


def test_storage_and_events_are_compared_by_default():
    src = _render()
    assert "_assertStorageEq();" in src
    assert "_assertLogsEq(logsA, logsB);" in src


def test_revert_status_is_compared_by_default():
    assert "revert status divergence" in _render()


# ------------------------------------------------------- the plan reaches the harness

def test_a_custom_errors_plan_stops_comparing_revert_payloads():
    """`for_plan` switches this off because the pattern rewrites payloads on purpose.

    Left unwired, every `gas.custom_errors` patch fails benign equivalence on the first
    fuzz input that reverts, and the rejection is recorded against the patcher.
    """
    src = _render(pattern_ids=["gas.custom_errors"])
    assert "revert payload divergence" not in src
    # The rest of the oracle is untouched: weakening one comparison must not weaken five.
    assert "returndata divergence" in src
    assert "_assertStorageEq();" in src
    assert "_assertLogsEq(logsA, logsB);" in src


def test_a_bitmap_packing_plan_stops_comparing_returndata():
    """The public getter's ABI changes by construction under this rewrite."""
    src = _render(pattern_ids=["gas.bitmap_role_packing"])
    assert "returndata divergence" not in src
    assert "_assertStorageEq();" in src


def test_an_ordinary_plan_weakens_nothing():
    """The control. A pattern with no policy consequence must leave all six comparisons
    standing -- otherwise the mechanism is a hole rather than a switch."""
    src = _render(pattern_ids=["gas.unchecked_increment", "vuln.checks_effects_interactions"])
    for marker in ("returndata divergence", "revert payload divergence",
                   "revert status divergence", "_assertStorageEq();",
                   "_assertLogsEq(logsA, logsB);"):
        assert marker in src, marker


def test_the_conditional_harness_honours_the_policy_too():
    """CONDITIONAL renders a different `testDiff_` template -- the narrowing one -- and
    it carried its own copy of the comparison lines. A fix applied to one template only
    is the same bug with a smaller blast radius."""
    src = _render(EquivalenceMode.CONDITIONAL, pattern_ids=["gas.bitmap_role_packing"],
                  findings=[{"detector": "reentrancy-eth", "fn": "withdraw"}])
    assert "returndata divergence" not in src
    assert "testAdv_withdraw" in src


def test_the_symbolic_twin_honours_the_policy_too():
    """T3 runs `check_Diff_*` from the same file. A policy the fuzzer respects and the
    solver does not means tier 3 can refute a round tier 2 was told to allow, and the
    report would attribute that to the solver being stronger."""
    src = _render(pattern_ids=["gas.bitmap_role_packing"])
    check = src.split("function check_Diff_")[1] if "function check_Diff_" in src else ""
    assert check, "no symbolic twin was rendered"
    assert "keccak256(retA)" not in check.split("function ")[0]


# ------------------------------------------------------------------------- meta-test

def test_every_policy_field_changes_the_rendered_harness():
    """The check that would have caught this, and catches the next one.

    A field that renders the same source whether it is True or False is not a policy --
    it is documentation of an intention. Either it gates something or it should not be a
    field, and this test refuses to let a third state exist.
    """
    baseline = _render()
    inert = []
    for f in dataclasses.fields(ComparisonPolicy):
        if not isinstance(getattr(ComparisonPolicy(), f.name), bool):
            continue
        flipped = ComparisonPolicy()
        setattr(flipped, f.name, not getattr(flipped, f.name))
        if generate("H", EquivalenceMode.STRICT, "V", "V", "./o/V.sol", "./p/V.sol",
                    _eps(), policy=flipped) == baseline:
            inert.append(f.name)
    assert not inert, (
        f"declared and wired to nothing: {inert}. Gate a comparison on each, or remove "
        "the field -- a flag whose False branch is unrepresentable is worse than absent, "
        "because `for_plan` can set it and the caller will believe it took effect.")
