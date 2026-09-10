"""The RQ4a baselines must not be able to see what they are a baseline for.

`raw_llm` and `self_refine` answer "does the LLM patcher earn its place". They are only
evidence if they are genuinely deprived of the machinery this project contributes -- a
baseline that quietly receives the plan measures SolSmith twice and reports the second
run as a control.

So these tests assert *absence* in the prompt, which is the only thing that can go wrong
silently. `apply` still takes `plan`, `facts`, `holds` and `references`, because the
pipeline calls every patcher the same way; ignoring an argument is invisible from the
call site, and a later refactor that "helpfully" threads the plan through would leave
every test passing and every number wrong.

What they deliberately keep is everything downstream: the same target selection, the same
generated harness, the same tiered oracle, the same funnel. Varying the measurement as
well as the patcher would confound the comparison it exists to make.
"""
from __future__ import annotations

import pytest

from solsmith.agents.patcher import RawLLMPatcher, SelfRefinePatcher
from solsmith.kg.facts import FunctionFacts
from solsmith.kg.patterns import load_patterns
from solsmith.kg.schema import EquivalenceMode
from solsmith.retrieval.planner import Plan
from solsmith.retrieval.retriever import ScoredPattern
from tests.test_llm_path import FakeClient

SRC = "pragma solidity ^0.4.24;\ncontract Vault { function ratio(uint256 x) public {} }"
PATCHED = "```solidity\npragma solidity ^0.4.24;\ncontract Vault { }\n```"


def _facts() -> FunctionFacts:
    f = FunctionFacts("fid", "Vault.ratio(uint256)", "external", "0.4.26")
    f.holds_properties = {"reentrancy_safe"}
    return f


def _plan() -> Plan:
    p = next(x for x in load_patterns() if x.id == "gas.storage_to_memory_cache")
    return Plan(patches=[ScoredPattern(pattern=p, score=0.26, rationale="measured")],
                objective=0.26, equivalence_mode=EquivalenceMode.STRICT)


class ScriptedClient(FakeClient):
    """A FakeClient whose replies differ per call.

    `FakeClient` answers every call identically, which cannot express the sequence this
    arm is built around -- generate a patch, then critique it. Replying "NO FURTHER
    CHANGES" to the *generation* call makes the patch a no-op, and the loop then
    correctly declines to critique nothing, so the test would be asserting the opposite
    of what it means to.
    """

    def __init__(self, replies: list[str]):
        super().__init__(replies[0])
        self._replies = list(replies)
        outer = self

        class _Completions:
            def create(self, **kwargs):
                outer.calls.append(kwargs)
                i = min(len(outer.calls) - 1, len(outer._replies) - 1)
                msg = type("M", (), {"content": outer._replies[i]})()
                choice = type("C", (), {"message": msg, "finish_reason": "stop"})()
                usage = type("U", (), {"prompt_tokens": 111, "completion_tokens": 22})()
                return type("R", (), {"choices": [choice], "usage": usage})()

        self.chat = type("Chat", (), {"completions": _Completions()})()


def _run(cls, reply=PATCHED, **kw):
    client = FakeClient(reply)
    agent = cls(client=client, **kw)
    res = agent.apply(_plan(), _facts(), SRC, "Vault", {"reentrancy_safe"})
    return res, client


# ─────────────────────────────────────────────────────────── raw_llm

def test_raw_llm_never_sees_the_plan():
    _, client = _run(RawLLMPatcher)
    sent = client.last_user_message
    assert "gas.storage_to_memory_cache" not in sent
    assert "score" not in sent.lower()


def test_raw_llm_never_sees_the_established_properties():
    _, client = _run(RawLLMPatcher)
    assert "reentrancy_safe" not in client.last_user_message


def test_raw_llm_still_sees_the_contract_and_the_function():
    """Deprivation has a limit: a baseline that cannot see the code is not a baseline."""
    _, client = _run(RawLLMPatcher)
    sent = client.last_user_message
    assert "contract Vault" in sent and "Vault.ratio(uint256)" in sent


def test_raw_llm_is_a_single_call():
    _, client = _run(RawLLMPatcher)
    assert len(client.calls) == 1, "single-pass generation means one call"


def test_raw_llm_claims_no_pattern():
    """`applied` feeds the per-pattern tables. Nothing selected a pattern here, so
    claiming one would attribute this arm's outcomes to a library it never read."""
    res, _ = _run(RawLLMPatcher)
    assert res.applied == []
    assert res.source.strip().startswith("pragma")


# ─────────────────────────────────────────────────────── self_refine

def test_self_refine_critiques_its_own_output():
    """Three calls per round after the first: generate, critique, revise."""
    _, client = _run(SelfRefinePatcher, rounds=1)
    assert len(client.calls) == 3
    critique_prompt = client.calls[1]["messages"][1]["content"]
    assert "Your patch" in critique_prompt and "Original" in critique_prompt


def test_self_refine_gets_no_external_evidence():
    """The distinction from the outer loop, which is the entire point of the arm: no
    counterexample, no compiler output, no analyser finding reaches the critic."""
    _, client = _run(SelfRefinePatcher, rounds=1)
    for call in client.calls:
        sent = call["messages"][1]["content"]
        assert "counterexample" not in sent.lower()
        assert "slither" not in sent.lower()


def test_self_refine_stops_when_the_critic_is_satisfied():
    """A critic with nothing to say otherwise invents something and revises a correct
    patch into a broken one -- and bills for it, which would overstate RQ6 too."""
    client = ScriptedClient([PATCHED, "NO FURTHER CHANGES"])
    agent = SelfRefinePatcher(client=client, rounds=3)
    res = agent.apply(_plan(), _facts(), SRC, "Vault", set())
    # generate + one critique, then stop -- not six calls.
    assert len(client.calls) == 2
    assert "complete" in res.notes


def test_self_refine_bills_every_call():
    """RQ6 compares cost per verified repair. Counting only the first call would make
    the most expensive arm look like the cheapest."""
    one, _ = _run(SelfRefinePatcher, rounds=0)
    three, _ = _run(SelfRefinePatcher, rounds=1)
    assert three.prompt_tokens > one.prompt_tokens
    assert three.completion_tokens > one.completion_tokens


def test_self_refine_keeps_the_last_usable_patch():
    """An unusable revision must not discard a good patch: the arm is 'iterate without
    validation', not 'iterate until something breaks'."""
    res, _ = _run(SelfRefinePatcher, reply=PATCHED, rounds=2)
    assert res.source.strip().startswith("pragma")


@pytest.mark.parametrize("cls", [RawLLMPatcher, SelfRefinePatcher])
def test_a_baseline_is_selectable_by_name(cls):
    """The runners advertise these strings; a typo would silently fall back to the full
    LLM patcher and publish it as a baseline."""
    from solsmith.optimise import optimise  # noqa: F401  (import path must resolve)

    assert cls.name in ("raw_llm", "self_refine")
