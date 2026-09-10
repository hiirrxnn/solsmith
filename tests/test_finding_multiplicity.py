"""Two findings of one kind in one function are two findings.

`_key` is `(check, enclosing function)` and carries no line numbers on purpose -- the
patch shifts those. `security_delta` then built `{_key(f): f for f in findings}`, so every
finding after the first with a given key was silently discarded. Measured over five corpus
contracts, **55 of 216 findings (25%)** collapsed: `BECToken.sol` lost 13 of 27, and
`king_of_the_ether_throne.sol` folded three distinct `unchecked-send` findings in
`claimThrone` -- on `msg.sender.send(valuePaid)`, `msg.sender.send(excessPaid)` and
`currentMonarch.etherAddress.send(compensation)` -- into one.

The unsound half is `introduced`. A patch that adds a second `unchecked-send` to a
function that already has one produces a key already present in `before`, so it lands in
`unchanged`, `has_regression` stays False, and tier 1 passes a patch that introduced the
class of bug it exists to catch.
"""
from __future__ import annotations

from solsmith.verify.slither_delta import repair_confirmed, security_delta


def _f(check: str, where: str, node: str = "", impact: str = "High") -> dict:
    els = [{"type": "function", "name": where}]
    if node:
        els.append({"type": "node", "name": node})
    return {"check": check, "impact": impact, "elements": els}


UNCHECKED = [
    _f("unchecked-send", "claimThrone", "msg.sender.send(valuePaid)"),
    _f("unchecked-send", "claimThrone", "msg.sender.send(excessPaid)"),
    _f("unchecked-send", "claimThrone", "currentMonarch.etherAddress.send(comp)"),
]


def test_three_co_located_findings_are_three():
    delta = security_delta(UNCHECKED, UNCHECKED)
    assert len(delta.unchanged) == 3
    assert not delta.introduced and not delta.resolved


def test_resolving_one_of_three_reports_one_resolved():
    delta = security_delta(UNCHECKED, UNCHECKED[:2])
    assert len(delta.resolved) == 1
    assert len(delta.unchanged) == 2
    assert not delta.introduced


def test_resolving_all_three_reports_three():
    delta = security_delta(UNCHECKED, [])
    assert len(delta.resolved) == 3


def test_adding_a_second_finding_to_a_function_that_has_one_is_a_regression():
    """The unsound case. Under the old key this was `unchanged` and shipped."""
    delta = security_delta(UNCHECKED[:1], UNCHECKED[:2])
    assert len(delta.introduced) == 1
    assert delta.has_regression, "tier 1 would have passed a patch that added a finding"


def test_a_line_shift_alone_is_not_a_change():
    """The property the original key was built for, and which must survive the fix:
    the patch moves code, and moved code is not new code."""
    before = [_f("reentrancy-eth", "withdraw", "x.call.value(a)()")]
    after = [dict(before[0])]
    after[0]["elements"] = [{"type": "function", "name": "withdraw",
                             "source_mapping": {"lines": [400]}},
                            {"type": "node", "name": "x.call.value(a)()"}]
    delta = security_delta(before, after)
    assert not delta.introduced and not delta.resolved


def test_renaming_a_local_is_not_a_repair():
    """Why the occurrence index beats the node expression, which is line-free but
    patch-sensitive: keying on the text reports a rename as resolved-plus-introduced,
    a repair that did not happen."""
    before = [_f("unchecked-send", "pay", "msg.sender.send(valuePaid)")]
    after = [_f("unchecked-send", "pay", "msg.sender.send(amount)")]
    delta = security_delta(before, after)
    assert not delta.resolved and not delta.introduced
    assert len(delta.unchanged) == 1


def test_repair_confirmed_sees_every_remaining_occurrence():
    """`repair_confirmed` reads `unchanged`. If two of three survive collapse into one,
    a partially repaired function can look fully repaired."""
    delta = security_delta(UNCHECKED, UNCHECKED[1:])
    assert not repair_confirmed(delta, ["unchecked-send"]), (
        "two occurrences still fire; the repair is not confirmed")


def test_a_finding_with_no_elements_still_has_an_identity():
    """`deprecated-standards` reports with an empty element list, five times on
    rubixi.sol. They must not all be one finding."""
    bare = [{"check": "deprecated-standards", "impact": "Informational", "elements": []}
            for _ in range(5)]
    assert len(security_delta(bare, bare).unchanged) == 5
    assert len(security_delta(bare, bare[:2]).resolved) == 3
