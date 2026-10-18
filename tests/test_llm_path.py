"""The LLM patcher path, exercised without an API key.

Every other component has been run against real infrastructure; `PatcherAgent` is the one
that has not, because it needs a paid endpoint. That makes it the most likely thing to
fail the first time a key is added, and the failure would land at the worst moment. These
tests inject a fake client so the whole path -- prompt assembly, reference rendering,
Solidity extraction, token accounting, refinement -- is exercised for real.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.agents.patcher import PatcherAgent, _extract_solidity
from solsmith.kg.corpus import FunctionDoc
from solsmith.kg.patterns import load_patterns
from solsmith.kg.schema import EquivalenceMode
from solsmith.retrieval.constraints import FunctionFacts
from solsmith.retrieval.rag import Reference
from solsmith.retrieval.retriever import ScoredPattern


class FakeClient:
    """Stands in for `openai.OpenAI`, capturing what would have been sent."""

    def __init__(self, reply: str = "```solidity\ncontract C { }\n```",
                 prompt_tokens: int = 111, completion_tokens: int = 22,
                 finish_reason: str = "stop"):
        self.reply = reply
        self.calls: list[dict] = []
        self._pt, self._ct = prompt_tokens, completion_tokens
        self._finish = finish_reason
        outer = self

        class _Completions:
            def create(self, **kwargs):
                outer.calls.append(kwargs)
                msg = type("M", (), {"content": outer.reply})()
                # Real responses carry `finish_reason`, and "length" is the one that
                # matters: it marks a truncated reply, which used to reach disk as a
                # half-written contract.
                choice = type("C", (), {"message": msg,
                                        "finish_reason": outer._finish})()
                usage = type("U", (), {"prompt_tokens": outer._pt,
                                       "completion_tokens": outer._ct})()
                return type("R", (), {"choices": [choice], "usage": usage})()

        self.chat = type("Chat", (), {"completions": _Completions()})()

    @property
    def last_user_message(self) -> str:
        return self.calls[-1]["messages"][1]["content"]

    @property
    def last_system_message(self) -> str:
        return self.calls[-1]["messages"][0]["content"]


class _Plan:
    def __init__(self, patches, mode=EquivalenceMode.STRICT):
        self.patches = patches
        self.pattern_ids = [p.pattern.id for p in patches]
        self.equivalence_mode = mode
        self.objective = 0.42


def _facts() -> FunctionFacts:
    f = FunctionFacts("fid", "Vault.ratio(uint256)", "external", "0.8.20")
    f.repeated_state_reads = {"totalDeposits": 3}
    f.holds_properties = {"reentrancy_safe"}
    return f


def _plan():
    p = next(x for x in load_patterns() if x.id == "gas.storage_to_memory_cache")
    return _Plan([ScoredPattern(pattern=p, score=0.26, rationale="measured")])


def _references():
    doc = FunctionDoc(id="d1", file="corpus/smartbugs/reentrancy/dao.sol",
                      contract="SimpleDAO", name="withdraw", signature="withdraw(uint256)",
                      visibility="public", source="function withdraw(uint256 a) public {}",
                      guf=5, label="reentrancy")
    return [Reference(doc=doc, s_sem=1.02, s_final=0.57, trust="Med")]


def _agent(reply: str | None = None) -> tuple[PatcherAgent, FakeClient]:
    client = FakeClient(reply) if reply else FakeClient()
    return PatcherAgent(client=client), client


# ────────────────────────────────────────────────── prompt assembly

def test_the_plan_reaches_the_model():
    agent, client = _agent()
    agent.apply(_plan(), _facts(), "contract Vault {}", "Vault", {"reentrancy_safe"})
    assert "gas.storage_to_memory_cache" in client.last_user_message
    assert "GAS" in client.last_user_message


def test_structural_facts_reach_the_model():
    agent, client = _agent()
    agent.apply(_plan(), _facts(), "contract Vault {}", "Vault", set())
    assert "repeated_state_reads" in client.last_user_message
    assert "totalDeposits" in client.last_user_message


def test_retrieved_references_reach_the_model():
    """The KG-RAG half fed nothing into the prompt until `references` existed: the model
    saw a plan and a contract but never the corpus evidence behind them."""
    agent, client = _agent()
    agent.apply(_plan(), _facts(), "contract Vault {}", "Vault", set(),
                references=_references())
    msg = client.last_user_message
    assert "SimpleDAO.withdraw(uint256)" in msg
    assert "Trust: Med" in msg and "Freq: 5" in msg


def test_absent_references_do_not_break_the_prompt():
    agent, client = _agent()
    agent.apply(_plan(), _facts(), "contract Vault {}", "Vault", set())
    assert "(no references retrieved)" in client.last_user_message


def test_held_properties_are_named_so_the_model_will_not_break_them():
    agent, client = _agent()
    agent.apply(_plan(), _facts(), "contract Vault {}", "Vault", {"reentrancy_safe"})
    assert "reentrancy_safe" in client.last_user_message


def test_no_properties_renders_a_readable_placeholder():
    agent, client = _agent()
    agent.apply(_plan(), _facts(), "contract Vault {}", "Vault", set())
    assert "(none established)" in client.last_user_message


def test_the_equivalence_mode_is_stated():
    agent, client = _agent()
    agent.apply(_plan(), _facts(), "contract Vault {}", "Vault", set())
    assert "STRICT" in client.last_user_message


def test_the_system_prompt_forbids_gratuitous_edits():
    agent, client = _agent()
    agent.apply(_plan(), _facts(), "contract Vault {}", "Vault", set())
    # the template line-wraps "differential\noracle", so match an unwrapped phrase
    assert "gratuitous edits" in client.last_system_message
    assert "Apply\nexactly the listed patterns" in client.last_system_message


# ────────────────────────────────────────────────── response handling

def test_a_fenced_solidity_block_is_extracted():
    agent, _ = _agent("Here you go:\n```solidity\ncontract C { uint x; }\n```\n- did it")
    r = agent.apply(_plan(), _facts(), "contract C {}", "C", set())
    assert r.source == "contract C { uint x; }"


def test_an_unfenced_reply_is_used_verbatim():
    assert _extract_solidity("contract C {}") == "contract C {}"


def test_a_bare_fence_without_a_language_still_extracts():
    assert _extract_solidity("```\ncontract C {}\n```") == "contract C {}"


def test_token_usage_is_recorded():
    """RQ6 reports tokens and USD per contract; an agent that reports zero makes the
    cost column silently wrong rather than obviously missing."""
    agent, _ = _agent()
    r = agent.apply(_plan(), _facts(), "contract C {}", "C", set())
    assert r.prompt_tokens == 111 and r.completion_tokens == 22


def test_applied_patterns_are_reported_from_the_plan():
    agent, _ = _agent()
    r = agent.apply(_plan(), _facts(), "contract C {}", "C", set())
    assert r.applied == ["gas.storage_to_memory_cache"]


# ────────────────────────────────────────────────── refinement

def test_refine_passes_the_rejection_reason_and_counterexample():
    agent, client = _agent()
    agent.refine("EQUIVALENCE", "benign-domain divergence",
                 previous="contract Bad {}", source="contract Orig {}",
                 counterexample={"test": "testDiff_ratio", "args": [7]})
    msg = client.last_user_message
    assert "EQUIVALENCE" in msg and "benign-domain divergence" in msg
    assert "testDiff_ratio" in msg
    assert "contract Bad {}" in msg and "contract Orig {}" in msg


def test_refine_without_a_counterexample_omits_the_block():
    agent, client = _agent()
    agent.refine("COMPILE", "missing semicolon", "contract Bad {}", "contract Orig {}")
    assert "## Counterexample" not in client.last_user_message


def test_refine_claims_no_patterns():
    """A refinement round repairs the previous attempt; it does not apply new patterns,
    and reporting some would corrupt evidence attribution."""
    agent, _ = _agent()
    assert agent.refine("TEST", "x", "a", "b").applied == []


# ────────────────────────────────────────────────── configuration

def test_the_configured_model_is_used():
    from solsmith.config import CONFIG

    agent, client = _agent()
    agent.apply(_plan(), _facts(), "contract C {}", "C", set())
    assert client.calls[-1]["model"] == CONFIG.llm.model


def test_temperature_and_limit_come_from_config():
    from solsmith.config import CONFIG

    agent, client = _agent()
    agent.apply(_plan(), _facts(), "contract C {}", "C", set())
    assert client.calls[-1]["temperature"] == CONFIG.llm.temperature
    assert client.calls[-1]["max_tokens"] == CONFIG.llm.max_tokens


# ─────────────────────────────────────────── .env has to actually be read

def test_dotenv_is_read_from_the_repo_root(monkeypatch, reloaded_config):
    """The README says `cp .env.example .env`; nothing read the result.

    Every setting silently fell back to its default, so the LLM patcher failed with an
    empty API key -- which reads as a credential problem rather than a wiring one.
    """
    from pathlib import Path

    pytest.importorskip("dotenv")
    root = Path(__file__).resolve().parents[1]
    env = root / ".env"
    if env.exists():
        pytest.skip("refusing to overwrite a real .env")

    env.write_text("SOLSMITH_LLM_MODEL=sentinel-model\n")
    try:
        monkeypatch.delenv("SOLSMITH_LLM_MODEL", raising=False)
        assert reloaded_config().CONFIG.llm.model == "sentinel-model"
    finally:
        env.unlink()


def test_a_real_environment_variable_beats_the_file(monkeypatch, reloaded_config):
    """Otherwise a one-off override on the command line would be ignored."""
    from pathlib import Path

    pytest.importorskip("dotenv")
    root = Path(__file__).resolve().parents[1]
    env = root / ".env"
    if env.exists():
        pytest.skip("refusing to overwrite a real .env")

    env.write_text("SOLSMITH_LLM_MODEL=from-file\n")
    try:
        monkeypatch.setenv("SOLSMITH_LLM_MODEL", "from-shell")
        assert reloaded_config().CONFIG.llm.model == "from-shell"
    finally:
        env.unlink()


# ────────────────────────────────────────────────── responses that are not patches

def test_a_truncated_response_is_not_written_out_as_a_patch():
    """A thinking model can spend the whole `max_tokens` budget reasoning.

    Gemini 3 counts reasoning against `max_tokens`: on a patch prompt it used 7,861
    tokens thinking and 327 answering, and the contract stopped mid-function with no
    closing fence. The old parser fell back to the raw message -- literal "```solidity"
    on line 1 -- and wrote it to `src/Staking.sol`, where `forge inspect` failed on a
    file beginning with a markdown marker.
    """
    truncated = "```solidity\npragma solidity ^0.8.20;\ncontract C {\n    function f("
    agent, _ = _agent(truncated)
    agent.client.chat.completions  # noqa: B018  (keep the double alive)
    r = agent.apply(_plan(), _facts(), "contract C {}", "C", set())
    assert "```" not in r.source, "a markdown fence reached the patched source"


def test_finish_reason_length_with_nothing_usable_leaves_the_source_alone():
    from tests.test_llm_path import FakeClient

    client = FakeClient(reply="I was cut off mid-thought", finish_reason="length")
    agent = PatcherAgent(client=client)
    original = "contract C { uint x; }"
    r = agent.apply(_plan(), _facts(), original, "C", set())
    assert r.source == original, "an unusable response must be a no-op, not a rewrite"
    assert r.applied == []
    assert "truncated" in r.notes and "REASONING_EFFORT" in r.notes


def test_an_unusable_response_is_distinguishable_from_a_no_op_the_model_chose():
    """`notes` could not answer "which kind of no-op is this?", and nothing else tried.

    `_result` takes care to tell a truncated response from one carrying no complete
    source -- and both, like a model that deliberately returned the input unchanged,
    reach `optimise` as `result.source == before_source`. That branch read only
    `source`, so all three became one artefact bucket: `patcher no-op`, 128 rounds in
    the 2026-09-21 LLM arm, the largest single rejection cause and the denominator
    under the 63-vs-44 comparison the thesis leads with.

    "The model declined to change anything" is a finding about the model. "We could not
    use what it said" is a finding about us. Counting them together lets the second
    masquerade as the first, which flatters the verifier and slanders the patcher.
    """
    original = "contract C { uint x; }"

    truncated = PatcherAgent(client=FakeClient(reply="cut off", finish_reason="length"))
    r = truncated.apply(_plan(), _facts(), original, "C", set())
    assert r.source == original
    assert "truncated" in r.unusable, "the truncation diagnostic is not machine-readable"

    unparseable = PatcherAgent(client=FakeClient(reply="Sure! Here is my advice: ..."))
    r = unparseable.apply(_plan(), _facts(), original, "C", set())
    assert r.source == original
    assert "no complete Solidity source" in r.unusable

    # The control, and the half that makes the field mean anything: a model that really
    # did return the input unchanged is a no-op with *nothing* to report. If `unusable`
    # were set here too it would be a synonym for the bucket it exists to split.
    fence = "```solidity\n" + original + "\n```"
    genuine = PatcherAgent(client=FakeClient(reply=fence))
    r = genuine.apply(_plan(), _facts(), original, "C", set())
    assert r.source.strip() == original.strip()
    assert r.unusable == "", "a no-op the model chose must not be blamed on parsing"


def test_the_contract_is_chosen_over_an_illustrative_snippet():
    """A reply that opens with a snippet of the changed function used to win.

    `_extract_solidity` took the *first* fence, so the snippet was written out as the
    whole file -- a fragment that is indistinguishable from a file once on disk, and
    surfaces as a compile error blamed on the patch rather than on the parsing.
    """
    reply = (
        "Here is the change:\n\n"
        "```solidity\n"
        "balances[msg.sender] = 0;\n"
        "```\n\n"
        "And the full contract:\n\n"
        "```solidity\n"
        "pragma solidity ^0.8.20;\n"
        "contract C {\n    mapping(address => uint) balances;\n}\n"
        "```\n"
    )
    agent, _ = _agent(reply)
    r = agent.apply(_plan(), _facts(), "contract C {}", "C", set())
    assert "pragma solidity" in r.source
    assert r.source.strip().startswith("pragma")


def test_reasoning_effort_is_sent_only_when_configured():
    """Not universal -- DeepSeek and older OpenAI models reject the parameter."""
    import solsmith.config as cfg

    # `LLMConfig` is frozen and `patcher.py` holds a direct reference to CONFIG, so
    # neither `dataclasses.replace` nor patching the module attribute reaches the object
    # under test. Setting the field in place is the honest way to do it here.
    llm = cfg.CONFIG.llm
    original = llm.reasoning_effort
    try:
        for effort, expected in (("", None), ("low", "low")):
            object.__setattr__(llm, "reasoning_effort", effort)
            agent, client = _agent()
            agent.apply(_plan(), _facts(), "contract C {}", "C", set())
            assert client.calls[-1].get("reasoning_effort") == expected
    finally:
        object.__setattr__(llm, "reasoning_effort", original)


def test_the_api_key_stays_out_of_the_config_repr():
    """A frozen dataclass prints every field, so a traceback carrying `LLMConfig`
    published the credential verbatim -- which is exactly how it showed up in a pytest
    failure while this parameter was being added."""
    from solsmith.config import CONFIG

    if not CONFIG.llm.api_key:
        pytest.skip("no key configured")
    assert CONFIG.llm.api_key not in repr(CONFIG.llm)


# ────────────────────────────────────────────────── transient failures are not verdicts

class _FlakyClient(FakeClient):
    """Raises a given exception the first `fail_times` calls, then succeeds."""

    def __init__(self, exc, fail_times: int, **kw):
        super().__init__(**kw)
        self.attempts = 0
        inner = self.chat.completions.create

        def create(**kwargs):
            self.attempts += 1
            if self.attempts <= fail_times:
                raise exc
            return inner(**kwargs)

        self.chat.completions.create = create


def _rate_limit_error(msg: str = "429 quota"):
    from openai import RateLimitError

    resp = type("R", (), {"status_code": 429, "headers": {},
                          "request": None})()
    return RateLimitError(msg, response=resp, body=None)


def test_a_rate_limit_is_retried_rather_than_reported_as_a_failed_patch(monkeypatch):
    """A 429 says nothing about the contract being patched.

    Without retries it propagated out and the corpus runner recorded it against that
    contract: on a five-contract slice, four rows failed this way and the funnel showed
    0% patched -- indistinguishable from a model that could not repair any of them.
    """
    monkeypatch.setattr("time.sleep", lambda *_: None)
    client = _FlakyClient(_rate_limit_error(), fail_times=2)
    agent = PatcherAgent(client=client)
    r = agent.apply(_plan(), _facts(), "contract C {}", "C", set())
    assert client.attempts == 3, "should have retried twice then succeeded"
    assert "contract C" in r.source


def test_retries_are_bounded(monkeypatch):
    """Otherwise an exhausted daily quota becomes an unbounded hang."""
    from openai import RateLimitError

    import solsmith.config as cfg

    monkeypatch.setattr("time.sleep", lambda *_: None)
    llm = cfg.CONFIG.llm
    original = llm.max_retries
    try:
        object.__setattr__(llm, "max_retries", 3)
        client = _FlakyClient(_rate_limit_error(), fail_times=99)
        agent = PatcherAgent(client=client)
        with pytest.raises(RateLimitError):
            agent.apply(_plan(), _facts(), "contract C {}", "C", set())
        assert client.attempts == 3
    finally:
        object.__setattr__(llm, "max_retries", original)


def test_a_client_error_that_will_not_improve_is_not_retried(monkeypatch):
    """Retrying a 400 wastes the whole budget on a request that cannot succeed."""
    from openai import APIStatusError

    monkeypatch.setattr("time.sleep", lambda *_: None)
    resp = type("R", (), {"status_code": 400, "headers": {}, "request": None})()
    client = _FlakyClient(APIStatusError("bad request", response=resp, body=None),
                          fail_times=99)
    agent = PatcherAgent(client=client)
    with pytest.raises(APIStatusError):
        agent.apply(_plan(), _facts(), "contract C {}", "C", set())
    assert client.attempts == 1


def test_the_providers_own_retry_hint_is_used():
    """Gemini reports `retryDelay: '31s'` in the body, not in a Retry-After header,
    so the SDK's own backoff never sees it."""
    from solsmith.agents.patcher import _retry_delay_hint

    assert _retry_delay_hint("... 'retryDelay': '31s' ...") == 31.0
    assert _retry_delay_hint('"retryDelay": "7.5s"') == 7.5
    assert _retry_delay_hint("no hint here") is None


def test_a_daily_quota_fails_fast_instead_of_waiting(monkeypatch):
    """Per-day caps still advertise a per-minute `retryDelay`.

    `gemini-3-flash-preview` allows twenty requests a day on the free tier and reports
    `retryDelay: '57s'` with the refusal, so honouring the hint spends the whole retry
    budget re-asking a question that cannot be answered until tomorrow -- and then
    records the failure as the contract's outcome.
    """
    slept = []
    monkeypatch.setattr("time.sleep", lambda s: slept.append(s))
    body = ("429 Quota exceeded ... 'quotaId': "
            "'GenerateRequestsPerDayPerProjectPerModel-FreeTier', "
            "'quotaValue': '20' ... 'retryDelay': '57s'")
    client = _FlakyClient(_rate_limit_error(body), fail_times=99)
    agent = PatcherAgent(client=client)
    with pytest.raises(RuntimeError, match="daily free-tier quota"):
        agent.apply(_plan(), _facts(), "contract C {}", "C", set())
    assert client.attempts == 1, "a daily cap must not be retried"
    assert not slept, "no point sleeping on a per-day quota"


def test_a_per_minute_limit_is_still_retried(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda *_: None)
    body = "429 rate limit, 'quotaId': 'GenerateRequestsPerMinute', 'retryDelay': '2s'"
    client = _FlakyClient(_rate_limit_error(body), fail_times=1)
    agent = PatcherAgent(client=client)
    r = agent.apply(_plan(), _facts(), "contract C {}", "C", set())
    assert client.attempts == 2 and "contract C" in r.source


# ────────────────────────────────────────────────── deterministic overflow rule

def test_the_overflow_guard_matches_the_pre_0_8_idiom():
    """`x += y` wraps silently on solc <0.8; `require(x + y >= x)` is the repair.

    Without this rule the deterministic arm no-opped through every arithmetic contract,
    which made the class unmeasurable without LLM quota -- and made the arm look like
    evidence about arithmetic repairs when it was evidence about an empty rule table.
    """
    from solsmith.agents.patcher import DeterministicPatcher

    src = ("contract C {\n"
           "    uint public bal;\n"
           "    function add(uint v) public {\n"
           "        bal += v;\n"
           "    }\n"
           "}\n")
    out = DeterministicPatcher._guard_overflow(src, "add")
    assert "require(bal + v >= bal);" in out
    assert out.index("require(") < out.index("bal += v")


def test_subtraction_gets_an_underflow_guard_not_an_overflow_one():
    from solsmith.agents.patcher import DeterministicPatcher

    src = ("contract C {\n"
           "    uint public bal;\n"
           "    function sub(uint v) public {\n"
           "        bal -= v;\n"
           "    }\n"
           "}\n")
    out = DeterministicPatcher._guard_overflow(src, "sub")
    assert "require(bal >= v);" in out


def test_the_guard_is_not_applied_twice():
    """A second round must be a no-op, not a stack of identical requires."""
    from solsmith.agents.patcher import DeterministicPatcher

    src = ("contract C {\n"
           "    uint public bal;\n"
           "    function add(uint v) public {\n"
           "        bal += v;\n"
           "    }\n"
           "}\n")
    once = DeterministicPatcher._guard_overflow(src, "add")
    twice = DeterministicPatcher._guard_overflow(once, "add")
    assert once == twice


def test_the_return_value_rule_wraps_a_bare_send():
    """`owner.send(x);` as a statement is the whole vulnerability: the transfer can fail
    and execution continues as though it succeeded."""
    from solsmith.agents.patcher import DeterministicPatcher as D

    src = ("contract C {\n    address public owner;\n"
           "    function pay(uint v) public {\n        owner.send(v);\n    }\n}\n")
    assert "require(owner.send(v));" in D._check_return_value(src, "pay")


def test_an_already_checked_send_is_left_alone():
    """Wrapping a checked call again changes nothing and breaks the syntax."""
    from solsmith.agents.patcher import DeterministicPatcher as D

    src = ("contract C {\n    address public owner;\n"
           "    function pay(uint v) public {\n"
           "        if (!owner.send(v)) revert();\n    }\n}\n")
    assert D._check_return_value(src, "pay") == src


def test_the_owner_guard_uses_an_existing_owner_and_otherwise_introduces_one():
    """Inventing an owner used to be refused because it changes the storage layout; the
    harness now compares storage variable by variable when layouts differ, and an owner
    initialised to `msg.sender` needs no constructor rewrite on any compiler line."""
    from solsmith.agents.patcher import DeterministicPatcher as D

    with_owner = ("contract C {\n    address public owner;\n"
                  "    function f() public { }\n}\n")
    without = "contract C {\n    function f() public { }\n}\n"
    assert "require(msg.sender == owner);" in D._guard_owner(with_owner, "f")
    assert "solsmithOwner" not in D._guard_owner(with_owner, "f")
    out = D._guard_owner(without, "f")
    assert "require(msg.sender == solsmithOwner);" in out
    assert "address private solsmithOwner = msg.sender;" in out


def test_the_owner_guard_is_not_applied_twice():
    from solsmith.agents.patcher import DeterministicPatcher as D

    src = ("contract C {\n    address public owner;\n"
           "    function f() public { }\n}\n")
    once = D._guard_owner(src, "f")
    assert D._guard_owner(once, "f") == once


def test_cei_declines_when_the_write_is_inside_the_success_branch():
    """`if (target.call.value(x)()) { balances[msg.sender] -= x; }` debits only on
    success. Hoisting the debit above the call also takes it out of that branch, so the
    patched contract debits on a *failed* transfer too -- a real behavioural change on
    honest input, which the benign half of the obligation correctly refused. Sound CEI
    here needs the conditional turned into a require, which a line-moving rule cannot do.
    """
    from solsmith.agents.patcher import DeterministicPatcher as D

    src = ("contract C {\n"
           "    mapping(address => uint) balances;\n"
           "    function cashOut(uint a) public {\n"
           "        if (a <= balances[msg.sender]) {\n"
           "            if (msg.sender.call.value(a)()) {\n"
           "                balances[msg.sender] -= a;\n"
           "            }\n"
           "        }\n"
           "    }\n}\n")
    assert D._reorder_to_cei(src, "cashOut") == src, "emitted an unsound hoist"


def test_cei_still_reorders_a_write_at_the_calls_own_level():
    from solsmith.agents.patcher import DeterministicPatcher as D

    src = ("contract C {\n"
           "    mapping(address => uint) balances;\n"
           "    function claim(uint a) public {\n"
           "        (bool ok, ) = msg.sender.call{value: a}(\"\");\n"
           "        require(ok);\n"
           "        balances[msg.sender] -= a;\n"
           "    }\n}\n")
    out = D._reorder_to_cei(src, "claim")
    assert out != src
    assert out.index("balances[msg.sender] -= a;") < out.index("msg.sender.call")


def test_return_value_rule_matches_the_pre_0_8_call_form():
    """`.call.value(x)(...)` is the pre-0.8 spelling and is most of this class.

    The earlier pattern required `(` immediately after `call`, so it matched 33 of the 76
    low-level call sites in SmartBugs' `unchecked_low_level_calls` and the rule no-opped
    on the rest -- 97 of that arm's 119 rounds, in the largest class in the corpus.
    """
    from solsmith.agents.patcher import DeterministicPatcher as D

    src = ('contract C { function f() public {\n'
           '        whale.call.value(amount)(bytes4(keccak256("donate()")));\n'
           '} }')
    out = D._check_return_value(src, "f")
    assert out != src, "the 0.4.x call form was not matched"
    assert "require(whale.call.value(amount)(" in out


def test_return_value_rule_covers_delegatecall_and_callcode():
    from solsmith.agents.patcher import DeterministicPatcher as D

    for prim in ("delegatecall", "callcode", "send", "call"):
        src = f'contract C {{ function f() public {{\n        a.{prim}(d);\n}} }}'
        assert D._check_return_value(src, "f") != src, prim


def test_a_value_modifier_with_no_call_is_left_alone():
    """`addr.call.value(w);` evaluates to a function and transfers nothing, so it has no
    boolean to check and `require` around it would not compile."""
    from solsmith.agents.patcher import DeterministicPatcher as D

    src = 'contract C { function f() public {\n        addr.call.value(w);\n} }'
    assert D._check_return_value(src, "f") == src


def test_an_already_checked_call_is_not_wrapped_twice():
    from solsmith.agents.patcher import DeterministicPatcher as D

    src = 'contract C { function f() public {\n        require(owner.send(x));\n} }'
    assert D._check_return_value(src, "f") == src


FULL = "pragma solidity ^0.4.9;\ncontract A {\n  function f() public {}\n}"


@pytest.mark.parametrize("fence", ["solidity", "Solidity", "SOLIDITY", "sol", "", "solidity "])
def test_any_fence_info_string_opens_a_block(fence):
    """```Solidity used to fail to open a block, so the *closing* fence was read as an
    opener and a complete, valid contract was discarded as "no complete source"."""
    assert _extract_solidity(f"```{fence}\n{FULL}\n```\nclosing remark").strip() == FULL


def test_a_truncated_contract_after_a_closed_snippet_is_recovered():
    """The fallback resumed from the *first* fence, which here is the snippet's."""
    text = f"```solidity\nfunction f() {{ }}\n```\nThe full contract:\n```solidity\n{FULL}"
    assert _extract_solidity(text).strip() == FULL


def test_prose_that_names_a_contract_is_not_written_out_as_one():
    """`contract\\s+\\w+` matched "no changes were needed to contract WalletLibrary.", and
    an unfenced reply saying so became the patched file -- a compile error blamed on the
    patch."""
    assert _extract_solidity("No changes were needed to contract WalletLibrary.") == ""
    assert _extract_solidity("```solidity\nfunction f() public { x = 1; }\n```") == ""


def test_an_unusable_reply_is_recorded_with_how_it_began():
    agent = PatcherAgent(client=FakeClient(reply="I would rather not change this contract."))
    r = agent.apply(_plan(), _facts(), "contract C { uint x; }", "C", set())
    assert r.unusable.startswith("no complete Solidity source")
    assert "I would rather not" in r.unusable, "the reply's opening was not kept"


# ───────────────────────────────────────────── one-function replies

VICTIM = """pragma solidity ^0.4.24;
contract Base {
  // pays the caller
  function withdraw() public {
    msg.sender.call.value(1)();
  }
}
contract Victim is Base {
  uint total;
  function deposit() public payable { total += msg.value; }
}
contract Attacker {
  function withdraw() public { }
}
"""
FIXED = "function withdraw() public {\n    require(false);\n  }"


def _splice(reply, fn="withdraw", contract="Victim", source=VICTIM):
    from solsmith.agents.patcher import _splice_fragment
    return _splice_fragment(reply, source, fn, contract)


def test_a_one_function_reply_replaces_that_function_and_nothing_else():
    """All 23 replies discarded in the first 40 contracts of the re-measured LLM arm were
    one function, not the file -- on a 406-line contract the model returns what it
    changed. The rule library it is compared with edits one function in place."""
    out = _splice(f"```solidity\n// pays the caller\n{FIXED}\n```\nOnly withdraw changed.")
    assert out is not None
    assert "require(false);" in out
    assert out.count("// pays the caller") == 1, "the reply's leading comment was duplicated"
    assert out.count("function withdraw() public { }") == 1, "Attacker.withdraw was touched"
    assert "function deposit() public payable" in out


def test_the_target_is_found_through_inheritance_and_not_in_an_unrelated_contract():
    out = _splice(f"```solidity\n{FIXED}\n```")
    base = out[out.index("contract Base"):out.index("contract Victim")]
    assert "require(false);" in base
    attacker = out[out.index("contract Attacker"):]
    assert "require(false)" not in attacker


@pytest.mark.parametrize("reply, why", [
    (f"```solidity\n{FIXED.replace('withdraw', 'drain')}\n```", "a different function"),
    (f"```solidity\n{FIXED}\nfunction helper() internal {{ }}\n```", "two definitions"),
    ("```solidity\nfunction withdraw() public {\n  require(false);\n```", "unbalanced braces"),
    ("I would leave withdraw as it is.", "prose"),
])
def test_an_ambiguous_reply_is_not_spliced(reply, why):
    assert _splice(reply) is None, f"spliced {why}"


def test_an_overloaded_target_is_not_spliced():
    """With two `withdraw`s, the reply's body could land on the wrong one."""
    overloaded = VICTIM.replace("  function deposit()",
                                "  function withdraw(uint a) public { }\n  function deposit()")
    assert _splice(f"```solidity\n{FIXED}\n```", source=overloaded) is None


def test_every_llm_patcher_splices_so_rq4a_compares_like_with_like():
    """RQ4a compares the system with a bare model and a self-refining one on the premise
    that everything after the reply is identical. Splicing for one arm only would hand
    it an advantage that has nothing to do with the knowledge graph."""
    from solsmith.agents.patcher import RawLLMPatcher, SelfRefinePatcher

    reply = f"```solidity\n{FIXED}\n```"
    for cls in (PatcherAgent, RawLLMPatcher):
        r = cls(client=FakeClient(reply=reply)).apply(
            _plan(), _facts_for("Victim.withdraw()"), VICTIM, "Victim", set())
        assert r.spliced and "require(false);" in r.source, cls.__name__
    r = SelfRefinePatcher(client=FakeClient(reply=reply), rounds=0).apply(
        _plan(), _facts_for("Victim.withdraw()"), VICTIM, "Victim", set())
    assert r.spliced, "self_refine rebuilt its result and dropped the flag"


def test_a_full_contract_reply_still_wins_over_splicing():
    full = VICTIM.replace("msg.sender.call.value(1)();", "revert();")
    r = PatcherAgent(client=FakeClient(reply=f"```solidity\n{full}\n```")).apply(
        _plan(), _facts_for("Victim.withdraw()"), VICTIM, "Victim", set())
    assert not r.spliced and "revert();" in r.source


def _facts_for(signature):
    f = _facts()
    f.signature = signature
    return f
