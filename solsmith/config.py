"""Central configuration, loaded from environment with sane defaults."""
from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path


def _load_dotenv() -> None:
    """Read `.env` from the repo root, if one is there.

    The README says `cp .env.example .env` and nothing ever read the result: every
    setting fell back to its default and the LLM patcher failed with an empty API key,
    which reads as a credential problem rather than a wiring one. Real environment
    variables still win, so `SOLSMITH_LLM_MODEL=x solsmith optimise ...` overrides the
    file for one run.
    """
    try:
        from dotenv import load_dotenv
    except ImportError:                                   # optional dependency
        return
    load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)


_load_dotenv()


def _env(key: str, default: str) -> str:
    return os.environ.get(key, default)


def _tool(key: str, default: str) -> str:
    """Resolve a helper executable, preferring the one beside the running interpreter.

    `slither` and `halmos` are installed into the project virtualenv, whose `bin/` is on
    PATH only while the venv is activated. Every script here is documented as
    `.venv/bin/python scripts/foo.py`, which does *not* activate it, so a bare name
    resolves only by luck. An explicit environment variable still wins.
    """
    override = os.environ.get(key)
    if override:
        return override
    local = Path(sys.executable).parent / default
    if local.exists():
        return str(local)
    return shutil.which(default) or default


@dataclass(frozen=True)
class LLMConfig:
    base_url: str = field(default_factory=lambda: _env("SOLSMITH_LLM_BASE_URL", "https://api.deepseek.com/v1"))
    # `repr=False` keeps the key out of tracebacks and logs. A frozen dataclass prints
    # every field, so any exception carrying an `LLMConfig` -- a pytest failure, a crash
    # report pasted into an issue -- published the credential verbatim.
    api_key: str = field(repr=False,
                         default_factory=lambda: _env("SOLSMITH_LLM_API_KEY", ""))
    model: str = field(default_factory=lambda: _env("SOLSMITH_LLM_MODEL", "deepseek-chat"))
    # Both settable from the environment, because they are experiment parameters rather
    # than preferences. Two runs of the same 31-contract class at 0.2 verified six
    # contracts and then five, which is a range the thesis has to either report or
    # remove -- and removing it means pinning the temperature, which was not previously
    # possible without editing the source.
    temperature: float = field(
        default_factory=lambda: float(_env("SOLSMITH_LLM_TEMPERATURE", "0.2")))
    max_tokens: int = field(
        default_factory=lambda: int(_env("SOLSMITH_LLM_MAX_TOKENS", "8192")))
    # Sent only when set, because it is not universal -- DeepSeek and older OpenAI
    # models reject it. On a thinking model it is close to mandatory: Gemini 3 counts
    # reasoning against `max_tokens`, and on a patch prompt it spent 7,861 tokens
    # thinking and 327 answering, truncating the contract mid-function with
    # `finish_reason: length`. Raising the budget to 32k "fixes" it by letting the model
    # think 31,454 tokens to produce the same 698-token answer; capping the effort is
    # the cheaper lever. "low" is enough for a rewrite of one function.
    reasoning_effort: str = field(
        default_factory=lambda: _env("SOLSMITH_LLM_REASONING_EFFORT", ""))
    # A 429 is routine on a free tier and says nothing about the contract being patched.
    # Without retries a corpus run attributes it to the patcher: on a 5-contract slice,
    # four rows failed with RateLimitError and the funnel reported 0% patched, which
    # reads as "the LLM cannot repair these" rather than "we called too fast".
    max_retries: int = field(
        default_factory=lambda: int(_env("SOLSMITH_LLM_MAX_RETRIES", "5")))
    # Seconds one request may take before it is abandoned and retried. The client had no
    # timeout, so the SDK default applied -- ten minutes -- and on 2026-09-28 a demo run
    # sat on one hung call for over three minutes while the API answered a fresh probe in
    # two seconds. A one-function rewrite returns in seconds; 90 leaves room for a long
    # contract-scope reply without letting a dead connection hold the run.
    timeout_s: float = field(
        default_factory=lambda: float(_env("SOLSMITH_LLM_TIMEOUT_S", "90")))


@dataclass(frozen=True)
class Neo4jConfig:
    uri: str = field(default_factory=lambda: _env("NEO4J_URI", "bolt://localhost:7687"))
    user: str = field(default_factory=lambda: _env("NEO4J_USER", "neo4j"))
    password: str = field(default_factory=lambda: _env("NEO4J_PASSWORD", "solsmith-dev"))


@dataclass(frozen=True)
class ToolConfig:
    """External binaries. No `solc_default` here on purpose.

    One lived here, overridable via `SOLSMITH_SOLC_DEFAULT` and offered in `.env.example`,
    and was read by nothing -- setting it changed no behaviour and reported no error.
    Wiring it up would have been worse than deleting it: `facts._detect_version` returns
    `""` for "unknown" *deliberately*, because the previous guess of "0.8.0" made
    `solc_gte_0_8_0` hold on a corpus that is 142/143 Solidity 0.4.x, offering patterns
    meaningless before 0.8 and denying `vuln.explicit_overflow_check`, the only repair
    that class has. A configurable default is the same mistake with a knob on it.
    """

    forge: str = field(default_factory=lambda: _tool("SOLSMITH_FOUNDRY_BIN", "forge"))
    hevm: str = field(default_factory=lambda: _tool("SOLSMITH_HEVM_BIN", "hevm"))
    halmos: str = field(default_factory=lambda: _tool("SOLSMITH_HALMOS_BIN", "halmos"))


@dataclass(frozen=True)
class LoopConfig:
    """Dual-loop budget. Stopping rules follow SolAgent (Chen et al., 2026) sec 3.3.4."""
    max_rounds: int = field(default_factory=lambda: int(_env("SOLSMITH_MAX_ROUNDS", "6")))
    stagnation_n: int = field(default_factory=lambda: int(_env("SOLSMITH_STAGNATION_N", "2")))
    oscillation_tau: float = field(default_factory=lambda: float(_env("SOLSMITH_OSCILLATION_TAU", "0.92")))
    # Failures of one pattern in one structural context before it is excluded outright
    # rather than merely discounted. GasAgent blacklists a failed pattern globally; the
    # contribution claimed here is that the blacklist is *contextual*, and a discount that
    # provably cannot exclude within any realistic count is not a blacklist at all.
    # 0 disables the exclusion and restores discount-only behaviour.
    # Default 0 -- OFF -- on measured evidence, not caution. At 3, over two graph-warmed
    # passes on the 31-contract reentrancy class, the full system fell from 22 verified
    # repairs to 0: 29 of 31 contracts produced no round at all, because the exclusion
    # cascades. `vuln.cei_reorder` trips first, the next-ranked repair is proposed in its
    # place, fails, trips too, and so on until retrieval returns nothing.
    #
    # Two things make it unrecoverable rather than merely aggressive. The context key is
    # a single precondition (`failure_context`), and on this corpus it is
    # `has_external_call` for nearly every vulnerable function -- so "contextual"
    # degenerates to "global", which is the GasAgent behaviour this was meant to improve
    # on. And an excluded pattern is never proposed, so it can never succeed, so
    # `record_success` never clears its streak: the circuit breaker has no half-open
    # state and cannot re-close.
    #
    # 2026-09-14: both design errors are fixed. `record_suppression` gives the breaker a
    # half-open state, and it no longer empties the candidate set. Re-measured on the same
    # protocol, `full` returned 16 verified against `no_feedback`'s 22, six lost to patcher
    # coverage (the rule library implements 5 of 16 patterns, so excluding
    # `vuln.cei_reorder` promotes `vuln.nonreentrant_guard`, which has no rule).
    #
    # 2026-09-27, on the seeded single-threaded pipeline: the same sweep costs nothing,
    # 22 against 22, while the requirement-scoped key -- a global blacklist -- costs ten.
    # The default stays 0 because the exclusion has not yet been shown to *pay*: it buys
    # no repairs, only fewer wasted rounds. See docs/RESULTS.md and docs/BUILD_ORDER.md
    # sec 7. The soft discount is unaffected and stays on.
    failure_blacklist_n: int = field(
        default_factory=lambda: int(_env("SOLSMITH_FAILURE_BLACKLIST_N", "0")))
    # How many suppressed proposals an open breaker sits through before it admits one
    # trial. This is the half-open state whose absence made the exclusion permanent: an
    # excluded pattern is never proposed, so it can never succeed, so `record_success`
    # never clears its streak. The trial is the only way back -- it succeeds and the
    # streak resets, or it fails and the breaker re-opens having cost one round.
    #
    # A period rather than a timer because the graph has no clock, and counted in
    # *suppressions* rather than rounds so a pattern that is rarely a candidate is not
    # re-tried on contracts it has nothing to do with.
    failure_trial_every: int = field(
        default_factory=lambda: int(_env("SOLSMITH_FAILURE_TRIAL_EVERY", "4")))
    # Which precondition a `FAILED_IN` edge is keyed on; see `kg.store.failure_context`.
    # "first_active" is the original key. "requires" keys on the pattern's own
    # requirement, and is kept as a measured alternative rather than the default because
    # it is provably one key per pattern -- a global blacklist -- and under the rule
    # library it cost ten repairs where "first_active" cost none. (This line said "six"
    # until November: that was the unseeded pipeline, superseded on 2026-09-27 above.)
    failure_key: str = field(
        default_factory=lambda: _env("SOLSMITH_FAILURE_KEY", "first_active"))
    # Joint objective weights: alpha on gas saving, beta on security gain.
    # Sweeping these traces the gas/security Pareto frontier (see docs/EXPERIMENTS.md).
    alpha_gas: float = 0.5
    beta_security: float = 0.5


@dataclass(frozen=True)
class VerifyConfig:
    # The seed for every forge fuzz campaign: the equivalence harness, the author's tests
    # and the gas snapshot. Empty means forge picks one per run, which is what it did
    # until 2026-09-24 -- and why only `verified` ever reproduced. The same round on the
    # same code was classed "benign divergence" on two runs and "actor blind" on the
    # third, so the refutation split -- RQ3, the blindness table, the thesis's central
    # contribution -- moved between runs of unchanged code. Fixing the seed makes each
    # campaign one reproducible sample -- together with single-threaded fuzzing, which
    # `verify.forge.fuzz_seed_args` adds, because forge's parallel fuzzing races and a
    # seed alone did not reproduce a run. It changes which inputs are tried, not how many,
    # so it neither strengthens nor weakens the oracle in expectation. Recorded in every
    # artefact's `run.config`.
    fuzz_seed: str = field(default_factory=lambda: _env("SOLSMITH_FUZZ_SEED", "0x2a"))


@dataclass(frozen=True)
class Config:
    llm: LLMConfig = field(default_factory=LLMConfig)
    neo4j: Neo4jConfig = field(default_factory=Neo4jConfig)
    tools: ToolConfig = field(default_factory=ToolConfig)
    loop: LoopConfig = field(default_factory=LoopConfig)
    verify: VerifyConfig = field(default_factory=VerifyConfig)


CONFIG = Config()
