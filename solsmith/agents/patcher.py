"""LLM-backed patch application."""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import NamedTuple

from openai import OpenAI

from ..config import CONFIG
from ..retrieval.constraints import FunctionFacts
from ..retrieval.planner import Plan
from . import prompts


@dataclass
class PatchResult:
    source: str
    applied: list[str]
    notes: str
    raw: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    # Why this result carries the *original* source, when it does: "" for a genuine
    # no-op the model chose, and a diagnostic for a response that could not be used.
    #
    # `notes` cannot answer this -- it holds the raw response on success and a
    # diagnostic on failure, so a reader cannot tell which it is looking at. The two
    # outcomes then reached the artefact as one bucket: `patcher no-op`, 128 of them,
    # the largest single rejection cause in the LLM arm and the denominator under the
    # headline 63-vs-44 comparison. "The model declined to change anything" and "we
    # could not parse what the model said" are different findings, and one of them is
    # ours.
    unusable: str = ""
    # True when the reply was one function, not a file, and was spliced in place of the
    # target function. Recorded so a corpus arm can say how many rounds this recovered
    # rather than leaving the mechanism's effect to be inferred from the verified count.
    spliced: bool = False


def _retry_delay_hint(message: str) -> float | None:
    """Seconds the provider asked us to wait, if it said so.

    Gemini reports this as `'retryDelay': '31s'` inside the error body rather than in a
    `Retry-After` header, so the SDK's own backoff never sees it.
    """
    m = re.search(r"retryDelay['\"]?[:=]\s*['\"]?(\d+(?:\.\d+)?)s", message)
    return float(m.group(1)) if m else None


def _is_daily_quota(message: str) -> bool:
    """Whether a 429 is a per-*day* cap rather than a per-minute rate limit.

    The difference decides whether waiting can possibly help. `gemini-3-flash-preview`
    allows twenty requests per day on the free tier and still advertises
    `retryDelay: '57s'` alongside it, so honouring that hint spends the entire retry
    budget re-asking a question that cannot be answered again until tomorrow -- and,
    worse, reports the result as the contract's outcome. A daily cap has to fail fast
    and say what it is, because the fix is a different model or a different key, not
    patience.
    """
    return bool(re.search(r"PerDay|per day|RequestsPerDay", message, re.IGNORECASE))


# A declaration with its body opening -- `contract A is B, C {` -- not merely the word.
# Prose such as "no changes were needed to contract WalletLibrary." matched the looser
# `contract\s+\w+`, and an unfenced reply saying so was written out as the patched file.
_DECLARATION = re.compile(r"\b(?:abstract\s+)?(?:contract|library)\s+\w+[^;{}]*\{")

# An opening fence with any info string, in any case: ```solidity, ```Solidity, ```sol,
# a bare ```. The old pattern accepted only lowercase `solidity`/`sol` -- see below.
_FENCE_OPEN = r"```[^\n`]*\n"


def _looks_like_source(text: str) -> bool:
    """Whether this is a whole Solidity file rather than a fragment of one."""
    return "pragma solidity" in text or bool(_DECLARATION.search(text))


def _extract_solidity(text: str) -> str:
    """The patched contract from a chat response, or "" if there isn't one.

    Three things went wrong with taking the first fenced block and falling back to the
    whole message:

    * With no closing fence -- which is what a *truncated* response looks like -- the
      regex failed and the fallback returned the raw text with the literal "```solidity"
      still on line 1. That got written to `src/Staking.sol` and `forge inspect` failed
      on a file whose first line was a markdown marker.
    * The first fence is not necessarily the contract. A reply that opens with a short
      illustrative snippet of the changed function would have that snippet written out
      as the entire file.
    * A fragment is indistinguishable from a file once it is on disk, and shows up as a
      compile error blamed on the patch rather than on the parsing.

    A fourth, found 2026-09-24 when the LLM arm began recording *why* a response was
    unusable and 20 rounds in its first 61 contracts said "no complete Solidity
    source": the opening fence had to be lowercase `solidity` or `sol`. A reply fenced
    ```Solidity did not match as an opener, so the *closing* fence was taken for one
    and everything after it -- the model's closing remark -- was searched for a contract.
    A complete, valid patch was discarded and counted against the model; ```SOLIDITY went
    the other way and wrote the fence markers into the file, a compile error blamed on
    the patch. Any info string in any case now opens a fence, a closed block consumes
    its own closing fence so that fence can never be read as an opener, and a truncated
    reply resumes from its *last* unclosed fence rather than its first.

    So: prefer fenced blocks that look like a complete source, longest first, and return
    "" rather than something that cannot be one. The caller reports that as a failed
    patch instead of writing it out.
    """
    blocks = re.findall(_FENCE_OPEN + r"(.*?)```", text, re.DOTALL)
    candidates = [b.strip() for b in blocks if _looks_like_source(b)]
    if candidates:
        return max(candidates, key=len)
    fences = [m.start() for m in re.finditer("```", text)]
    if len(fences) % 2 == 1:
        # An odd count means the last fence opened a block that never closed: the
        # truncation case, worth recovering as far as it goes -- and it is the last
        # fence, not the first, because a reply may close a snippet before the contract.
        m = re.match(_FENCE_OPEN + r"(.*)", text[fences[-1]:], re.DOTALL)
        tail = m.group(1).strip() if m else ""
    elif not fences:
        tail = text.strip()           # an unfenced reply: bare source, or prose
    else:
        return ""                     # closed blocks, none of them a contract
    return tail if _looks_like_source(tail) else ""


def _fn_name(facts) -> str:
    """`C.f(uint256)` -> `f`, the name the source declares."""
    return facts.signature.split("(")[0].split(".")[-1]


def _splice_fragment(raw: str, source: str, fn_name: str, contract: str) -> str | None:
    """The source with the target function replaced by a one-function reply, or None.

    Asked for the complete contract, a model given a large file often returns only the
    function it changed. In the first 40 contracts of the re-measured LLM arm all 23
    discarded replies were exactly that -- 406-line Parity multisig, reply beginning
    "```solidity function initMultiowned(...)". The pipeline threw each one away and
    counted it against the model, while the rule library it is compared with edits one
    function in place: the comparison was partly measuring an output-format demand.

    Spliced only when unambiguous, because a wrong splice is a wrong patch:
    * the reply's code is **one** function definition, braces balanced, nothing after it;
    * it is the **target** function, by name;
    * the target has exactly **one** definition in the contract and its bases, so an
      overload cannot receive the wrong body.
    Anything else stays unusable. What a splice produces then goes through the same
    compile, tests, Slither delta and equivalence oracle as any other patch, so it can
    fail verification but cannot bypass it.
    """
    blocks = re.findall(_FENCE_OPEN + r"(.*?)```", raw, re.DOTALL) or [raw]
    fn_re = re.compile(rf"\bfunction\s+{re.escape(fn_name)}\s*\(")
    for block in blocks:
        start = fn_re.search(block)
        if start is None:
            continue
        if len(re.findall(r"\b(?:function|modifier|contract|library|interface)\s+\w+",
                          block)) != 1:
            return None                       # more than one definition: ambiguous
        brace = block.find("{", start.end())
        if brace < 0:
            return None
        end = DeterministicPatcher._span(block, brace + 1)
        if end is None or block[end:].strip():
            return None                       # unbalanced, or code after the function
        fragment = block[start.start():end]   # from `function`: no duplicated comment
        spans = [sp for sp in (DeterministicPatcher._find_contract_span(source, name)
                               for name in DeterministicPatcher._search_order(source,
                                                                              contract))
                 if sp is not None] or [(0, len(source))]
        if sum(len(fn_re.findall(source[lo:hi])) for lo, hi in spans) != 1:
            return None                       # absent, or overloaded
        body = DeterministicPatcher._body(source, fn_name, contract)
        if body is None:
            return None
        return source[:body.start] + fragment + source[body.end:]
    return None


def _result(raw: str, applied: list[str], fallback: str,
            pt: int, ct: int, finish: str,
            target: tuple[str, str] | None = None) -> PatchResult:
    """Build a PatchResult, refusing to pass off an unusable response as a patch.

    Returning the original source makes the round a no-op, which the loop already
    reports as "patcher returned the source unchanged" -- a truthful outcome. Writing a
    truncated or fragmentary response instead produces a compile error attributed to the
    patch, which sends you looking in the wrong place.
    """
    patched = _extract_solidity(raw)
    if not patched and target is not None and finish != "length":
        spliced = _splice_fragment(raw, fallback, *target)
        if spliced is not None:
            return PatchResult(source=spliced, applied=applied, notes=raw, raw=raw,
                               prompt_tokens=pt, completion_tokens=ct, spliced=True)
    if finish == "length" and not patched:
        note = ("response truncated (finish_reason=length): the model ran out of "
                "output budget. On a thinking model, reasoning counts against "
                "max_tokens -- set SOLSMITH_LLM_REASONING_EFFORT=low.")
        return PatchResult(
            source=fallback, applied=[], raw=raw, prompt_tokens=pt, completion_tokens=ct,
            notes=note, unusable=note)
    if not patched:
        # The opening of what the model actually sent, so the artefact can say *which*
        # kind of unusable this was -- a fragment, prose, a refusal, an odd fence. Twenty
        # of these in the first 61 contracts of an LLM arm could not be told apart without
        # re-asking the model, because nothing kept the reply.
        opening = " ".join(raw.split())[:100]
        note = f"no complete Solidity source in the response (it began: {opening!r})"
        return PatchResult(
            source=fallback, applied=[], raw=raw, prompt_tokens=pt, completion_tokens=ct,
            notes=note, unusable=note)
    return PatchResult(source=patched, applied=applied, notes=raw, raw=raw,
                       prompt_tokens=pt, completion_tokens=ct)


class PatcherAgent:
    def __init__(self, client: OpenAI | None = None):
        cfg = CONFIG.llm
        if client is None and not cfg.api_key:
            # Otherwise this surfaces as a 401 from whichever endpoint `base_url` names,
            # partway through a run that has already scaffolded a project and measured a
            # baseline -- an auth error that is really a missing-configuration error.
            raise RuntimeError(
                "no LLM API key: set SOLSMITH_LLM_API_KEY in .env (see .env.example), "
                f"or run with --patcher deterministic. Endpoint is {cfg.base_url!r}, "
                f"model {cfg.model!r}."
            )
        # `timeout` explicitly: see `LLMConfig.timeout_s`. A timed-out request raises
        # `APITimeoutError`, an `APIConnectionError`, so `_create_with_retry` retries it.
        self.client = client or OpenAI(base_url=cfg.base_url, api_key=cfg.api_key,
                                       timeout=cfg.timeout_s)
        self.model = cfg.model

    def _chat(self, system: str, user: str) -> tuple[str, int, int, str]:
        extra = ({"reasoning_effort": CONFIG.llm.reasoning_effort}
                 if CONFIG.llm.reasoning_effort else {})
        r = self._create_with_retry(
            model=self.model,
            temperature=CONFIG.llm.temperature,
            max_tokens=CONFIG.llm.max_tokens,
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": user}],
            **extra,
        )
        u = r.usage
        return (r.choices[0].message.content or "",
                getattr(u, "prompt_tokens", 0), getattr(u, "completion_tokens", 0),
                getattr(r.choices[0], "finish_reason", "") or "")

    def _create_with_retry(self, **kwargs):
        """Chat completion with backoff on rate limits and transient server errors.

        A 429 is routine on a free tier and carries no information about the contract
        being patched, but with no retry it propagates out and the corpus runner records
        it against that contract. On a five-contract slice four rows failed this way and
        the funnel reported 0% patched -- indistinguishable, in the output, from a model
        that could not repair any of them.

        Providers return a hint (`retryDelay: '31s'`) more often than they populate
        `Retry-After`, so the hint is parsed out of the message when present and the
        exponential schedule is only the fallback.
        """
        import random
        import time

        from openai import APIConnectionError, APIStatusError, RateLimitError

        last: Exception | None = None
        for attempt in range(max(1, CONFIG.llm.max_retries)):
            try:
                return self.client.chat.completions.create(**kwargs)
            except (RateLimitError, APIConnectionError) as exc:
                last = exc
            except APIStatusError as exc:
                if exc.status_code < 500:          # 4xx other than 429 will not improve
                    raise
                last = exc
            detail = str(last)
            if _is_daily_quota(detail):
                limit = re.search(r"quotaValue': '(\d+)'", detail)
                raise RuntimeError(
                    "daily free-tier quota exhausted for model "
                    f"{self.model!r}"
                    + (f" (limit {limit.group(1)}/day)" if limit else "")
                    + ". Waiting will not help: set SOLSMITH_LLM_MODEL to a model with "
                      "a larger free allowance, or use a paid key."
                ) from last
            hinted = _retry_delay_hint(detail)
            # Jittered, so parallel workers that were throttled together do not all wake
            # at the same instant and throttle each other again.
            wait = hinted if hinted is not None else min(60.0, 2.0 ** attempt)
            time.sleep(wait + random.uniform(0, 0.5))
        raise last if last else RuntimeError("chat completion failed")

    def apply(self, plan: Plan, facts: FunctionFacts, source: str,
              contract: str, holds: set[str], references=None) -> PatchResult:
        """Generate a patch for one function.

        `references` are `retrieval.rag.Reference` objects from the code knowledge graph.
        They are what makes this KG-RAG rather than plain prompting: the graph half of
        the system was built before this parameter existed and fed nothing, so the model
        saw a plan and a contract but never the corpus evidence behind them.
        """
        plan_block = "\n".join(
            prompts.PLAN_ENTRY.format(
                pid=sp.pattern.id, family=sp.pattern.family.value, score=sp.score,
                name=sp.pattern.name, description=sp.pattern.description,
                hint=sp.pattern.rewrite_hint or "-")
            for sp in plan.patches
        )
        facts_block = "\n".join(
            f"- {k}: {v}" for k, v in facts.__dict__.items()
            if k not in ("fid", "holds_properties") and v not in (None, [], {}, 0, False, "")
        )
        from ..retrieval.rag import render_references

        user = prompts.PATCHER_USER.format(
            contract=contract, signature=facts.signature, solc=facts.solc_version,
            objective=plan.objective, mode=plan.equivalence_mode.value,
            plan_block=plan_block, facts_block=facts_block,
            kg_references=render_references(list(references or [])),
            properties_block=", ".join(sorted(holds)) or "(none established)",
            source=source,
        )
        raw, pt, ct, finish = self._chat(prompts.PATCHER_SYSTEM, user)
        return _result(raw, plan.pattern_ids, source, pt, ct, finish,
                       target=(_fn_name(facts), contract))

    def refine(self, category: str, detail: str, previous: str, source: str,
               counterexample: dict | None = None) -> PatchResult:
        ce_block = ""
        if counterexample:
            ce_block = f"## Counterexample\n```json\n{counterexample}\n```"
        user = prompts.REFINER_USER.format(
            category=category, detail=detail, previous=previous, source=source,
            counterexample_block=ce_block,
        )
        raw, pt, ct, finish = self._chat(prompts.REFINER_SYSTEM, user)
        return _result(raw, [], source, pt, ct, finish)


# --------------------------------------------------------------------------------------
# RQ4a baselines: does the LLM patcher earn its place?
# --------------------------------------------------------------------------------------


class RawLLMPatcher(PatcherAgent):
    """The model, alone. Single pass, no plan, no library, no graph, no feedback.

    This is the baseline the whole system has to beat, and it is the one that decides
    whether any of the retrieval machinery is doing work. It receives the contract, the
    function to look at, and the compiler version -- nothing that this project
    contributes. `apply` therefore ignores `plan`, `holds` and `references` on purpose:
    accepting them and quietly using one would make the arm measure SolSmith again under
    a different name.

    Everything *after* the patch is deliberately identical -- same target selection, same
    generated harness, same tiered oracle, same funnel. A baseline that is also scored
    differently confounds the two halves, and the point here is to vary exactly one
    thing.

    `applied` is empty because no pattern was applied: nothing here selects one. The
    funnel counts a round by whether the source changed, so an empty list costs nothing,
    and claiming a pattern id the model never saw would poison the per-pattern tables.
    """

    name = "raw_llm"

    def apply(self, plan, facts, source: str, contract: str, holds,
              references=None) -> PatchResult:
        user = prompts.RAW_USER.format(
            contract=contract, signature=facts.signature,
            solc=facts.solc_version or "0.4.26", source=source)
        raw, pt, ct, finish = self._chat(prompts.RAW_SYSTEM, user)
        return _result(raw, [], source, pt, ct, finish,
                       target=(_fn_name(facts), contract))


class SelfRefinePatcher(PatcherAgent):
    """Self-critique with no external validation -- Self-Refine, as prior work does it.

    The distinction from this project's outer loop is the whole point, and it is easy to
    blur: both iterate. Here the critique comes from the *model looking at its own
    output*, with no compiler, no fuzzer, no Slither and no counterexample. The outer
    loop's `refine` is given a real rejection category and a real counterexample produced
    by running the patched contract. So this arm isolates the value of grounding the
    iteration in evidence, rather than the value of iterating.

    It stops early on `NO FURTHER CHANGES` because a critic with nothing to say will
    otherwise invent something and revise a correct patch into a broken one -- and paying
    for three rounds where the model reported it was finished after one would overstate
    the baseline's cost in RQ6 as well.
    """

    name = "self_refine"

    def __init__(self, *a, rounds: int = 2, **kw):
        super().__init__(*a, **kw)
        self.rounds = rounds

    def apply(self, plan, facts, source: str, contract: str, holds,
              references=None) -> PatchResult:
        user = prompts.RAW_USER.format(
            contract=contract, signature=facts.signature,
            solc=facts.solc_version or "0.4.26", source=source)
        raw, pt, ct, finish = self._chat(prompts.RAW_SYSTEM, user)
        target = (_fn_name(facts), contract)
        result = _result(raw, [], source, pt, ct, finish, target=target)
        notes = [f"self_refine: initial pass ({finish or 'ok'})"]

        for i in range(self.rounds):
            if result.source.strip() == source.strip():
                notes.append(f"round {i + 1}: nothing to critique, patch was a no-op")
                break
            crit, cpt, cct, _ = self._chat(
                prompts.CRITIC_SYSTEM,
                prompts.CRITIC_USER.format(original=source, patched=result.source))
            pt, ct = pt + cpt, ct + cct
            if "NO FURTHER CHANGES" in crit.upper():
                notes.append(f"round {i + 1}: critic reported the patch complete")
                break
            rev, rpt, rct, rfinish = self._chat(
                prompts.RAW_SYSTEM,
                prompts.REVISE_USER.format(critique=crit.strip(), patched=result.source))
            pt, ct = pt + rpt, ct + rct
            revised = _result(rev, [], result.source, pt, ct, rfinish,
                              target=target)
            notes.append(f"round {i + 1}: {_terse_note(crit)}")
            # A revision that comes back unusable keeps the previous patch rather than
            # discarding it: the arm is "iterate without validation", not "iterate until
            # something breaks".
            if revised.source.strip() != result.source.strip():
                result = revised

        # `unusable` carried from the surviving result, not dropped here. This method
        # builds a fresh PatchResult rather than returning `_result`'s, so a field added
        # to the dataclass defaults to "" on this path unless it is threaded explicitly
        # -- which is how `usd_cost` came to read $0.00 for every contract.
        return PatchResult(source=result.source, applied=[], notes=" | ".join(notes),
                           raw=result.raw, prompt_tokens=pt, completion_tokens=ct,
                           unusable=result.unusable, spliced=result.spliced)


def _terse_note(text: str, limit: int = 80) -> str:
    flat = " ".join(text.split())
    return flat[:limit] + ("..." if len(flat) > limit else "")


# --------------------------------------------------------------------------------------
# Test double
# --------------------------------------------------------------------------------------

class _Body(NamedTuple):
    """One function's text plus where it sits, so a rule can splice by position.

    Every rule used to finish with `source.replace(head + inner + tail, new)`, which
    rewrites *every* occurrence of that text. Two contracts in one file with a
    byte-identical function -- a token interface and its implementation, which this
    corpus is full of -- would both be edited by a plan that named one of them.
    """

    head: str
    inner: str
    tail: str
    start: int
    end: int

    def splice(self, source: str, new_inner: str) -> str:
        return (source[:self.start] + self.head + new_inner + self.tail
                + source[self.end:])


def _leading(text: str, whitespace: str) -> str:
    """The run of `whitespace` that opens `text`. A pattern that can match nothing."""
    m = re.match(whitespace, text)
    return m.group(0) if m else ""


class DeterministicPatcher:
    """A rule-based stand-in for the LLM, used to exercise the loop without an API key.

    This is **not** a contribution and must not appear in results: it implements two
    rewrites by pattern-matching source text, and it will not generalise past the shapes
    it knows. Its purpose is to make the dual loop's mechanics -- planning, verification,
    rejection, stopping, evidence feedback -- testable and debuggable independently of
    model availability, cost and nondeterminism.

    Anything it cannot rewrite it returns unchanged, which the loop correctly treats as
    a vacuous round.
    """

    name = "deterministic"

    @staticmethod
    def _span(source: str, start_at: int) -> int | None:
        """Index just past the `}` closing the block whose `{` precedes `start_at`."""
        depth, i = 1, start_at
        while i < len(source) and depth:
            if source[i] == "{":
                depth += 1
            elif source[i] == "}":
                depth -= 1
            i += 1
        return None if depth else i

    @staticmethod
    def _contract_span(source: str, contract: str) -> tuple[int, int]:
        """The byte range of one contract's body, or the whole file if not found.

        SmartBugs files routinely bundle several contracts -- a token interface and its
        implementation, a victim and its attacker -- and 10 of the 143 declare the same
        function name in more than one of them. Searching the file finds whichever comes
        first, so `Attacker.withdraw` was repaired while `Victim.withdraw`, the function
        the plan actually named, was left alone. The verifier then correctly reports the
        target unchanged, and the round is filed as a vacuous repair: a targeting bug
        wearing a patch-quality label.
        """
        for m in re.finditer(
                rf"(?:contract|library|interface)\s+{re.escape(contract)}\b[^{{;]*{{",
                source):
            end = DeterministicPatcher._span(source, m.end())
            if end is not None:
                return m.end(), end - 1
        return 0, len(source)

    @staticmethod
    def _find_contract_span(source: str, contract: str) -> tuple[int, int] | None:
        """The byte range of one contract's body, or None when it is not declared here.

        Separate from `_contract_span` because the two callers want opposite things from
        a miss: a rule splicing into a named contract wants the whole-file fallback, and
        the inheritance walk needs to know the name was not found so it can move on.
        """
        for m in re.finditer(
                rf"(?:contract|library|interface)\s+{re.escape(contract)}\b[^{{;]*{{",
                source):
            end = DeterministicPatcher._span(source, m.end())
            if end is not None:
                return m.end(), end - 1
        return None

    @staticmethod
    def _bases(source: str, contract: str) -> list[str]:
        """The contracts named in `contract X is A, B(1) { ... }`, in declaration order."""
        m = re.search(
            rf"(?:contract|library|interface)\s+{re.escape(contract)}\b([^{{;]*){{",
            source)
        if not m or " is " not in f" {m.group(1).strip()} ":
            return []
        after = m.group(1).split(" is ", 1)[1]
        return [n.group(1) for n in
                (re.match(r"\s*([A-Za-z_$][\w$]*)", part) for part in after.split(","))
                if n]

    @staticmethod
    def _search_order(source: str, contract: str) -> list[str]:
        """`contract` first, then its bases breadth-first.

        Breadth-first and derived-first because Solidity resolves that way: an override
        in the named contract must win over the inherited declaration, or scoping has
        simply been traded for the mirror-image bug. `seen` makes a cycle terminate --
        `contract A is B` / `contract B is A` does not compile, but this corpus is full
        of source that does not compile and the locator runs before anything checks.
        """
        seen: set[str] = set()
        order: list[str] = []
        queue = [contract]
        while queue:
            name = queue.pop(0)
            if name in seen:
                continue
            seen.add(name)
            order.append(name)
            queue.extend(DeterministicPatcher._bases(source, name))
        return order

    @staticmethod
    def _body(source: str, fn_name: str, contract: str | None = None):
        """Locate a function and split it into (head, inner, closing brace).

        Brace counting rather than a `\n    }` anchor. The anchor assumed four-space
        indentation and a modern layout, so it silently failed on every contract in the
        SmartBugs corpus -- which is two-space indented -- and the patcher reported
        "source unchanged" for a rule that had simply never located the function.

        `[^{;]*` and not `[^{]*` between the parameter list and the brace. A bodiless
        declaration -- `function transfer(address, uint) public returns (bool);`, which
        is what an abstract base or interface holds -- has no `{` of its own, so the old
        pattern ran past the `;`, past the end of that contract, and matched the `{` of
        the *next* contract. `inner` was then a whole contract body, and a rule that
        inserts at the top of it emitted `require(msg.sender == owner);` at contract
        scope: not valid Solidity, and reported as "patched contract does not compile"
        rather than as the location bug it was.
        """
        if contract is None:
            spans: list[tuple[int, int]] = [(0, len(source))]
        else:
            spans = [sp for sp in
                     (DeterministicPatcher._find_contract_span(source, name)
                      for name in DeterministicPatcher._search_order(source, contract))
                     if sp is not None]
            # Only when the named contract is not in this file at all. If it *is* here
            # and neither it nor its bases declare the function, the answer is None --
            # falling through to a file-wide search is the original bug, which repaired
            # `Attacker.withdraw` because `Victim` happened not to declare one.
            if not spans:
                spans = [(0, len(source))]

        for lo, hi in spans:
            m = re.search(rf"function\s+{re.escape(fn_name)}\s*\([^)]*\)[^{{;]*{{",
                          source[lo:hi])
            if not m:
                continue
            start = lo + m.end()              # first character inside the body
            i = DeterministicPatcher._span(source, start)
            if i is None:
                continue
            return _Body(head=source[lo + m.start():start], inner=source[start:i - 1],
                         tail=source[i - 1:i], start=lo + m.start(), end=i)
        return None

    def __init__(self):
        self.rules = {
            "gas.storage_to_memory_cache": self._cache_repeated_reads,
            "vuln.cei_reorder": self._reorder_to_cei,
            "vuln.explicit_overflow_check": self._guard_overflow,
            "vuln.check_return_value": self._check_return_value,
            "vuln.access_control_modifier": self._guard_owner,
            "vuln.nonreentrant_guard": self._guard_reentry,
            "gas.cached_array_length": self._cache_array_length,
            "gas.immutable_or_constant": self._make_constant,
            "vuln.blockhash_window": self._guard_blockhash_window,
            "vuln.memory_for_local": self._memory_for_local,
            "vuln.pull_over_push": self._pull_over_push,
        }

    # ---- rules ---------------------------------------------------------------------
    # A rule that adds a local declines past this many parameters and locals: the EVM
    # reaches only 16 stack slots, and one more local in an already-large function is
    # "Stack too deep" (spank_chain_payment's channel functions).
    _LOCAL_ROOM = 9
    _LOCAL_DECL = re.compile(
        r"\b(?:u?int\d*|address(?:\s+payable)?|bool|bytes\d*|string|var|[A-Z]\w*)"
        r"(?:\s+(?:memory|storage|calldata))?\s+([A-Za-z_]\w*)\s*[=;]")

    @staticmethod
    def _names_in_scope(body) -> set[str]:
        """The parameters and locals of a function: names a hoisted read must not mean."""
        params = set(re.findall(r"\b([A-Za-z_]\w*)\s*(?:,|\))",
                                body.head[body.head.find("("):]))
        return params | set(DeterministicPatcher._LOCAL_DECL.findall(body.inner))

    @staticmethod
    def _declared_in(source: str, contract: str | None, pattern: str):
        """A state-variable declaration matching `pattern` in `contract` or its bases.

        Searched file-wide, a declaration in *another* contract of the same file was taken
        for this one's -- PandaCore hoisted `address _owner = owner;` where `owner` is a
        local declared further down, and the contract did not compile.
        """
        D = DeterministicPatcher
        spans = ([sp for sp in (D._find_contract_span(source, n)
                                for n in D._search_order(source, contract)) if sp]
                 if contract else [(0, len(source))]) or [(0, len(source))]
        for lo, hi in spans:
            m = re.search(pattern, source[lo:hi], re.MULTILINE)
            if m:
                return m
        return None

    @staticmethod
    def _cache_repeated_reads(source: str, fn_name: str, contract: str | None = None) -> str:
        """Hoist a state variable read more than once in a function into a local."""
        body = DeterministicPatcher._body(source, fn_name, contract)
        if not body:
            return source
        inner = body.inner
        in_scope = DeterministicPatcher._names_in_scope(body)
        if len(in_scope) >= DeterministicPatcher._LOCAL_ROOM:
            return source
        counts = Counter(re.findall(r"\b([a-z_][A-Za-z0-9_]*)\b", inner))
        for var, n in counts.most_common():
            if n < 2 or var in ("uint256", "return", "if"):
                continue
            if var in in_scope or f"_{var}" in in_scope:
                continue
            decl_m = DeterministicPatcher._declared_in(
                source, contract, rf"^\s*(uint256|uint|address|bool)\s+public\s+{var}\b")
            if not decl_m:
                continue
            # Hoist *reads* only; assignments keep targeting storage. This deliberately
            # does not check whether the variable is also written in the function, and
            # so will happily emit the unsafe cache when it is -- which is the point.
            # A gas-focused pass has no reason to refuse it: the rewrite is locally
            # plausible and saves real SLOADs. What makes it wrong is a fact about the
            # *other* family of patches, and that fact lives in the graph as
            # CONFLICTS_WITH / MAY_VIOLATE, not in the rewriter. A pipeline without
            # those edges ships the bug; that is what RQ2 measures.
            # The local takes the variable's own type: declaring every one `uint256` made
            # an `address` or `bool` cache fail to compile on every compiler line. A write
            # through `++`, `--` or `delete` stays on storage like any other write, and a
            # member access (`a.owner`) is not this variable.
            local = f"_{var}"
            cached = re.sub(rf"(?<![.\w])(?<!delete ){var}\b"
                            + DeterministicPatcher._NOT_A_WRITE, local, inner)
            if cached == inner:
                continue
            decl = f"\n        {decl_m.group(1)} {local} = {var};"
            return body.splice(source, decl + cached)
        return DeterministicPatcher._cache_mapping_reads(source, body, contract)

    # A read to hoist: not the target of `=`, a compound assignment, `++`/`--`, or
    # `delete` -- each of those must keep reaching storage.
    _NOT_A_WRITE = r"(?!\s*(?:=(?!=)|[-+*/]=|\+\+|--))"

    @staticmethod
    def _cache_mapping_reads(source: str, body, contract: str | None = None) -> str:
        """The same hoist for `m[k]`, where the corpus keeps its balances.

        The scalar case above matches `uint256 public x` -- the case studies' shape --
        and nothing in SmartBugs, which holds `mapping (address => uint) balances` and
        reads `balances[msg.sender]` twice in the function the reentrancy is in. So the
        library's only gas rewrite never fired on the benchmark: every verified
        rule-library repair reported +0 gas, and RQ2's corpus arms could not differ,
        because the rewrite that conflicts with `vuln.cei_reorder` never applied.

        Tried only after the scalar case, so a contract where that fired is rewritten
        exactly as before. The key must be `msg.sender` or a parameter: a local
        declared further down would not exist at the top of the body. Like the scalar
        case it hoists reads and leaves writes on storage, and so is unsafe in exactly
        the way the graph's CONFLICTS_WITH and MAY_VIOLATE edges describe.
        """
        inner = body.inner
        params = set(re.findall(r"\b([A-Za-z_]\w*)\s*(?:,|\))",
                                body.head[body.head.find("("):]))
        if len(DeterministicPatcher._names_in_scope(body)) >= DeterministicPatcher._LOCAL_ROOM:
            return source
        D = DeterministicPatcher
        scope = "".join(source[lo:hi] for lo, hi in
                        ([sp for sp in (D._find_contract_span(source, n)
                                        for n in D._search_order(source, contract)) if sp]
                         if contract else [(0, len(source))]) or [(0, len(source))])
        decls = re.findall(
            r"mapping\s*\(\s*\w+\s*=>\s*(uint256|uint|int256|int)\s*\)\s*"
            r"(?:public\s+|internal\s+|private\s+)?([A-Za-z_]\w*)\s*;", scope)
        for vtype, var in decls:
            keys = Counter(k.strip() for k in
                           re.findall(rf"\b{var}\s*\[\s*([A-Za-z_][\w\.]*)\s*\]", inner))
            for key, n in keys.most_common():
                if n < 2 or not (key == "msg.sender" or key in params):
                    continue
                access = rf"(?<!delete )\b{var}\s*\[\s*{re.escape(key)}\s*\]"
                read = access + DeterministicPatcher._NOT_A_WRITE
                # Two *reads*, or nothing is saved: `if (m[k] >= x) { ...; m[k] -= x; }`
                # reads once and read-modify-writes once, the write stays on storage, and
                # hoisting the one read adds a local and saves no SLOAD. On SmartBugs
                # that shape is 65 of the 87 places the hoist would otherwise fire.
                if len(re.findall(read, inner)) < 2:
                    continue
                local = f"_{var}_{key.replace('.', '_')}"
                cached = re.sub(read, local, inner)
                decl = f"\n        {vtype} {local} = {var}[{key}];"
                return body.splice(source, decl + cached)
        return source

    @staticmethod
    def _guard_overflow(source: str, fn_name: str, contract: str | None = None) -> str:
        """Insert an overflow guard before an unchecked accumulation.

        `x += y` on solc <0.8 wraps silently, and the idiomatic pre-0.8 repair is the
        one the corpus itself keeps in a comment: `require(x + y >= x)`. Only `+=` and
        `-=` on a state variable are handled, which is the shape the SmartBugs
        `arithmetic` class is built from; anything else is left alone rather than
        guessed at.

        This exists so the ablation arm covers the class at all. With rules for two
        patterns the deterministic patcher no-opped through every arithmetic contract,
        which made the class unmeasurable without spending LLM quota -- and made the
        arm look like evidence about arithmetic repairs when it was evidence about an
        empty rule table.
        """
        body = DeterministicPatcher._body(source, fn_name, contract)
        if not body:
            return source
        inner = body.inner
        ident = r"[A-Za-z_][A-Za-z0-9_\[\]\.]*"
        # Four shapes, guarded at whichever comes first: `x += y` / `x -= y` (the
        # arithmetic class), `x--` / `x++` -- `bonusCodes.length--` underflowing an
        # array's length is how both arbitrary-write contracts reach any storage slot --
        # and `x = a + b`, where `map.length = key + 1` wraps to 0 at the largest key.
        found = []
        for m in re.finditer(rf"^(\s*)({ident})\s*([-+])=\s*([^;]+);", inner, re.MULTILINE):
            lhs, op, rhs = m.group(2), m.group(3), m.group(4).strip()
            found.append((m.start(), m.group(1),
                          f"require({lhs} + {rhs} >= {lhs});" if op == "+"
                          else f"require({lhs} >= {rhs});"))
        for m in re.finditer(rf"^(\s*)({ident})\s*(\+\+|--)\s*;", inner, re.MULTILINE):
            lhs = m.group(2)
            found.append((m.start(), m.group(1),
                          f"require({lhs} + 1 > {lhs});" if m.group(3) == "++"
                          else f"require({lhs} > 0);"))
        # `+` not followed by `+`, and a right operand that is an operand: `ret = x.length++;`
        # read as `x.length + +` and emitted a guard that does not parse -- which, in one
        # contract, turns every other change in the arm into "does not compile".
        for m in re.finditer(rf"^(\s*)(?:\w+\s+)?({ident})\s*=\s*({ident})\s*"
                             r"([-+])(?![-+])\s*([^;+-][^;]*);", inner, re.MULTILINE):
            a, op, rest = m.group(3), m.group(4), m.group(5).strip()
            # `id = gaps[gaps.length - 1];` is a subtraction inside an index, and `ident`
            # admits brackets, so it read as `gaps[gaps.length` minus `1]`.
            if not re.match(r"[\w(]", rest) or a.count("[") != a.count("]"):
                continue
            found.append((m.start(), m.group(1), f"require({a} + {rest} >= {a});" if op == "+"
                          else f"require({a} >= {rest});"))
        # And a product, which is the shape `BECToken.batchTransfer` has: `uint256 amount =
        # uint256(cnt) * _value;`. Left alone, the rule added nothing that mattered and
        # the oracle, rightly, found the exploit still open.
        operand = rf"(?:\w+\(\s*{ident}\s*\)|{ident})"
        for m in re.finditer(rf"^(\s*)({ident})\s*\*=\s*([^;]+);", inner, re.MULTILINE):
            a, b = m.group(2), m.group(3).strip()
            found.append((m.start(), m.group(1), f"require({a} == 0 || ({a} * {b}) / {a} == {b});"))
        for m in re.finditer(rf"^(\s*)(?:\w+\s+)?{ident}\s*=\s*({operand})\s*\*(?!\*)\s*({operand})\s*;",
                             inner, re.MULTILINE):
            a, b = m.group(2), m.group(3)
            found.append((m.start(), m.group(1), f"require({a} == 0 || ({a} * {b}) / {a} == {b});"))
        # Inside a check as well: `require(msg.value == numTokens * PRICE_PER_TOKEN)` wraps
        # to 0 at 2^255 tokens, so they are free, and it is the check that is wrong.
        for m in re.finditer(rf"^(\s*)require\s*\([^;\n]*?\b({ident})\s*\*(?!\*)\s*({ident})\s*\)\s*;",
                             inner, re.MULTILINE):
            a, b = m.group(2), m.group(3)
            found.append((m.start(), m.group(1), f"require({a} == 0 || ({a} * {b}) / {a} == {b});"))
        # The first one not already guarded. Stopping at the first statement left the rest
        # of the function unchecked whenever it was: `insecure_transfer` checks its `-=`,
        # and the labelled `+=` on the next line was never reached.
        for at, indent, guard in sorted(found):
            if guard not in inner:
                return body.splice(source, inner[:at] + f"{indent}{guard}\n" + inner[at:])
        return source

    @staticmethod
    def _memory_for_local(source: str, fn_name: str, contract: str | None = None) -> str:
        """Declare an uninitialised struct or array local `memory`.

        Only a type the file declares as a struct, or an array: `uint x;` is a value and
        has no location to give it. With a value as well as a location: `T memory x;`
        exchanges Slither's `uninitialized-storage` for its `uninitialized-local`, and
        tier 1 reads that as a new finding, because the local still has nothing in it.
        """
        body = DeterministicPatcher._body(source, fn_name, contract)
        if not body:
            return source
        inner = body.inner
        for m in re.finditer(r"^(\s*)([A-Za-z_]\w*)((?:\s*\[\s*\d*\s*\])*)\s+(\w+)\s*;",
                             inner, re.MULTILINE):
            indent, kind, dims, name = m.groups()
            if kind in ("return", "delete", "throw", "emit", "var"):
                continue
            if dims.strip():
                empty = f"new {kind}{dims.strip()}(0)" if dims.strip() == "[]" else None
            else:
                empty = DeterministicPatcher._empty_struct(source, kind)
            if empty is None:
                continue
            decl = f"{indent}{kind}{dims} memory {name} = {empty};"
            return body.splice(source, inner[:m.start()] + decl + inner[m.end():])
        return source

    @staticmethod
    def _empty_struct(source: str, kind: str) -> str | None:
        """`Kind(0, address(0), ...)`, or None for anything without a plain zero."""
        m = re.search(rf"\bstruct\s+{kind}\s*\{{([^{{}}]*)\}}", source)
        if not m:
            return None
        zero = []
        for field in filter(None, (f.strip() for f in re.sub(r"//[^\n]*", "", m.group(1)).split(";"))):
            t = field.split()[0]
            if t.startswith(("uint", "int")):
                zero.append("0")
            elif t == "bool":
                zero.append("false")
            elif t == "address":
                zero.append("address(0)")
            elif re.fullmatch(r"bytes\d+", t):
                zero.append(f"{t}(0)")
            elif t == "string":
                zero.append('""')
            else:
                return None                 # a mapping has no memory form at all
        return f"{kind}({', '.join(zero)})"

    @staticmethod
    def _check_return_value(source: str, fn_name: str, contract: str | None = None) -> str:
        """Require the boolean a low-level send or call discards.

        `owner.send(x);` as a bare statement is the whole vulnerability: the transfer
        can fail and execution continues as though it succeeded. `require(...)` around
        the same expression is the minimal repair and is valid on every compiler line in
        the corpus, which `if (!ok) revert CustomError()` is not -- custom errors need
        0.8.4 and this class is overwhelmingly 0.4.x.
        """
        body = DeterministicPatcher._body(source, fn_name, contract)
        if not body:
            return source
        inner = body.inner
        # A bare statement only: an occurrence already inside require/if/assert is
        # checked, and wrapping it again changes nothing while breaking the syntax.
        #
        # `.call.value(x)(...)` is the pre-0.8 spelling and is most of this class. The
        # earlier pattern required `(` immediately after `call`, so it matched 33 of the
        # 76 low-level call sites in SmartBugs' `unchecked_low_level_calls` and the rule
        # no-opped on the rest -- 97 of that arm's 119 rounds. Allowing the `.value(x)`
        # and `.gas(g)` modifiers between takes it to 71 of 76.
        #
        # The trailing call parentheses are required, which excludes `addr.call.value(w);`
        # -- that expression evaluates to a function and never transfers anything, so it
        # has no boolean to check and `require` around it would not compile.
        m = re.search(
            r"^(\s*)("
            r"[A-Za-z_][\w\.\[\]]*"
            r"\.(?:send|call|callcode|delegatecall)"
            r"(?:\s*\{[^{}]*\})?"          # `call{value: x}`, the spelling from 0.6
            r"(?:\s*\.\s*(?:value|gas)\s*\([^()]*\))*"
            r"\s*\([^;]*\)"
            r")\s*;", inner, re.MULTILINE)
        if not m:
            return source
        indent, expr = m.groups()
        if re.search(r"\b(require|assert|if)\b", inner[:m.start()].rsplit("\n", 1)[-1]):
            return source
        replacement = f"{indent}require({expr});"
        # From 0.5 a low-level call returns `(bool, bytes)`, which `require` will not take,
        # so the rule's patch did not compile on anything newer than the corpus. `send`
        # still returns a bool. In its own block so a second call in the function can
        # take the same name.
        version = re.search(r"pragma\s+solidity\s*[\^>=~]*\s*0\.(\d+)", source)
        if version and int(version.group(1)) >= 5 and ".send" not in expr:
            replacement = (f"{indent}{{ (bool solsmithOk, ) = {expr}; "
                           "require(solsmithOk); }")
        return body.splice(source, inner[:m.start()] + replacement + inner[m.end():])

    _OWNER = "solsmithOwner"

    @staticmethod
    def _guard_owner(source: str, fn_name: str, contract: str | None = None) -> str:
        """Restrict a function to the contract's owner.

        Only applied when the contract already declares an owner-like address: inventing
        one changes the constructor and the storage layout, which is a different and much
        larger rewrite than this pattern describes.
        """
        m_owner = re.search(r"^\s*address\s+(?:public\s+|internal\s+|private\s+)?"
                            r"(owner|Owner|_owner|creator|admin)\s*(?:=[^;]*)?;", source,
                            re.MULTILINE)
        body = DeterministicPatcher._body(source, fn_name, contract)
        if not body:
            return source
        if m_owner:
            owner = m_owner.group(1)
        else:
            # No owner to check against: introduce one. A state-variable initialiser runs
            # in the constructor on every compiler line, so no constructor -- old-style,
            # `constructor`, or absent -- needs rewriting. Appended at the end of the
            # contract that declares the function, so that contract's own slots keep
            # their numbers; the harness compares storage variable by variable when the
            # layout changes. `SimpleSuicide.sudicideAnyone()` -- anyone can destroy the
            # contract -- planned this pattern and no-opped on every run for want of one.
            owner = DeterministicPatcher._OWNER
            decl = None
            for m in re.finditer(r"\b(contract)\s+[A-Za-z_]\w*\b[^{;]*{", source):
                end = DeterministicPatcher._span(source, m.end())
                if end is not None and m.end() <= body.start < end:
                    decl = (m, end)
            if decl is None:
                return source
            guard = f"require(msg.sender == {owner});"
            if guard in body.inner:
                return source
            m_in = re.match(r"\n?(\s*)", body.inner.lstrip("\n"))
            indent = (m_in.group(1) if m_in else "") or "        "
            source = body.splice(source, f"\n{indent}{guard}" + body.inner)
            # The contract grew by the guard; its closing brace moved with it.
            close = decl[1] - 1 + len(f"\n{indent}{guard}")
            if f"address private {owner}" not in source[decl[0].end():close]:
                source = (source[:close].rstrip() + f"\n    address private {owner} = "
                          f"msg.sender;\n" + source[close:])
            return source
        inner = body.inner
        guard = f"require(msg.sender == {owner});"
        if guard in inner:
            return source
        # `\s*` matches the empty string, so this always matches; the guard is for mypy.
        lead = re.match(r"\n?(\s*)", inner.lstrip("\n"))
        indent = (lead.group(1) if lead else "") or "        "
        return body.splice(source, f"\n{indent}{guard}" + inner)

    _UNITS = frozenset({"wei", "gwei", "szabo", "finney", "ether", "seconds", "minutes",
                        "hours", "days", "weeks", "years", "true", "false"})
    _STATE_DECL = re.compile(
        r"^(?P<indent>[ \t]*)(?P<type>uint\d*|int\d*|bool|address|bytes\d+)\s+"
        r"(?P<vis>(?:(?:public|internal|private)\s+)?)(?P<name>[A-Za-z_]\w*)\s*=\s*"
        r"(?P<init>[^;]+);", re.MULTILINE)

    _OWED = "solsmithOwed"
    _PUSH = re.compile(
        r"require\s*\(\s*(?P<a>[\w\.\[\]]+?)\.send\s*\((?P<va>[^,()]*(?:\([^()]*\))?[^,()]*)\)\s*\)\s*;"
        r"|(?P<b>[\w\.\[\]]+?)\.transfer\s*\((?P<vb>[^,()]*(?:\([^()]*\))?[^,()]*)\)\s*;"
        r"|if\s*\(\s*!\s*(?P<c>[\w\.\[\]]+?)\.send\s*\((?P<vc>[^,()]*(?:\([^()]*\))?[^,()]*)\)\s*\)\s*throw\s*;")

    @staticmethod
    def _pull_over_push(source: str, fn_name: str, contract: str | None = None) -> str:
        """Record what a blocking payment owes instead of sending it; let the payee withdraw.

        `require(currentFrontrunner.send(currentBid));` becomes
        `solsmithOwed[currentFrontrunner] += currentBid;`, and the declaring contract gains
        the ledger and a `solsmithWithdrawOwed()` that pays the caller what it is owed --
        checks-effects-interactions inside, so the withdrawal cannot be re-entered for
        more. A refusing payee then blocks only its own withdrawal. Payments to the caller
        are left alone: they block nobody else.
        """
        D = DeterministicPatcher
        body = D._body(source, fn_name, contract)
        if not body:
            return source
        inner = body.inner
        for m in D._PUSH.finditer(inner):
            payee = (m.group("a") or m.group("b") or m.group("c")).strip()
            value = (m.group("va") or m.group("vb") or m.group("vc") or "").strip()
            if payee in ("msg.sender", "this", "tx.origin") or not value:
                continue
            credit = f"{D._OWED}[{payee}] += {value};"
            new_inner = inner[:m.start()] + credit + inner[m.end():]
            out = body.splice(source, new_inner)
            decl = None
            for c in re.finditer(r"\b(contract)\s+[A-Za-z_]\w*\b[^{;]*{", out):
                end = D._span(out, c.end())
                if end is not None and c.end() <= body.start < end:
                    decl = (c, end)
            if decl is None:
                return source
            if f"mapping(address => uint256) public {D._OWED}" in out:
                return out
            modern = re.search(r"pragma\s+solidity\s*[\^>=~]*\s*0\.(\d+)", out)
            sender = ("payable(msg.sender)" if modern and int(modern.group(1)) >= 8
                      else "msg.sender")
            close = decl[1] - 1
            ledger = (f"\n    mapping(address => uint256) public {D._OWED};\n\n"
                      f"    function solsmithWithdrawOwed() public {{\n"
                      f"        uint256 amount = {D._OWED}[msg.sender];\n"
                      f"        {D._OWED}[msg.sender] = 0;\n"
                      f"        {sender}.transfer(amount);\n"
                      f"    }}\n")
            return out[:close].rstrip() + "\n" + ledger + out[close:]
        return source

    @staticmethod
    def _guard_blockhash_window(source: str, fn_name: str,
                                contract: str | None = None) -> str:
        """Refuse to read a blockhash outside the 256-block window, where it is zero.

        `settle()` reads `blockhash(guesses[msg.sender].block)` with nothing stopping the
        block from being 257 back, so a guess of zero wins by waiting. The guard goes on the
        line before the first such read and names the same argument; a read of
        `block.number - k` for a constant 1 <= k <= 256 is always in range and is left
        alone, as `facts._stale_blockhash` leaves it.
        """
        D = DeterministicPatcher
        body = D._body(source, fn_name, contract)
        if not body:
            return source
        inner = body.inner
        for m in re.finditer(r"(?:block\.)?blockhash\s*\(", inner):
            depth, i = 1, m.end()
            while i < len(inner) and depth:
                depth += {"(": 1, ")": -1}.get(inner[i], 0)
                i += 1
            arg = inner[m.end():i - 1].strip()
            k = re.fullmatch(r"block\.number\s*-\s*(\d+)", arg)
            if (k and 1 <= int(k.group(1)) <= 256) or not arg:
                continue
            guard = f"require({arg} < block.number && block.number - ({arg}) <= 256);"
            if guard in inner:
                return source
            line = inner.rfind("\n", 0, m.start()) + 1
            indent = _leading(inner[line:], r"[ \t]*")
            return body.splice(source, inner[:line] + f"{indent}{guard}\n" + inner[line:])
        return source

    @staticmethod
    def _make_constant(source: str, fn_name: str, contract: str | None = None) -> str:
        """Declare `constant` a state variable that only ever holds its initial literal.

        `uint public MinDeposit = 1 ether;`, never assigned, is read from storage on every
        deposit: a cold SLOAD, 2100 gas. As a constant it is inlined. Applied only where
        that is both legal and behaviour-preserving: declared at contract scope, a
        literal initialiser (numbers, units, hex, `true`/`false`, arithmetic of them),
        written nowhere in the file, and read by the function the round is about.

        It removes the variable from storage, so every later variable moves up a slot;
        the harness compares storage variable by variable when the layouts differ
        (`harness_gen.layout_storage_helper`), or this would read as a divergence.
        `immutable` (constructor-assigned) is not attempted: it needs 0.6.5, and the
        corpus is 0.4.x.
        """
        D = DeterministicPatcher
        body = D._body(source, fn_name, contract)
        read_here = set(re.findall(r"\b([A-Za-z_]\w*)\b", body.inner)) if body else set()
        for m in D._STATE_DECL.finditer(source):
            name, init = m.group("name"), m.group("init")
            if name not in read_here or "constant" in m.group(0):
                continue
            # Contract scope: exactly one unclosed brace before the declaration.
            prefix = source[:m.start()]
            if prefix.count("{") - prefix.count("}") != 1:
                continue
            words = re.findall(r"[A-Za-z_]\w*",
                               re.sub(r"\b0[xX][0-9a-fA-F]+|\b\d+(?:\.\d+)?e\d+", "0", init))
            if any(w not in D._UNITS for w in words):
                continue
            rest = source[:m.start()] + source[m.end():]
            if re.search(rf"\b{name}\s*(?:=(?!=)|[-+*/]=|\+\+|--)|(?:\+\+|--)\s*{name}\b"
                         rf"|\bdelete\s+{name}\b", rest):
                continue
            decl = (f"{m.group('indent')}{m.group('type')} {m.group('vis')}constant "
                    f"{name} = {init.strip()};")
            return source[:m.start()] + decl + source[m.end():]
        return source

    @staticmethod
    def _cache_array_length(source: str, fn_name: str, contract: str | None = None) -> str:
        """Read `xs.length` once before a `for` loop instead of on every iteration.

        For a storage array each test of `i < xs.length` is an SLOAD; the denial-of-service
        class is built from exactly these loops. Declined where the body can change the
        length -- `push`, `pop`, an assignment to `.length` (0.4.x allows it), `delete` --
        because then the cached bound is wrong and the loop runs a different number of
        times. Unlike the storage cache, this rewrite has no conflicting repair to make
        it unsafe; a rule that changes behaviour by design would only test the oracle.
        """
        D = DeterministicPatcher
        body = D._body(source, fn_name, contract)
        if not body:
            return source
        if len(D._names_in_scope(body)) >= D._LOCAL_ROOM:
            return source
        inner = body.inner
        for m in re.finditer(r"for\s*\(([^;()]*);([^;]*?)\b([A-Za-z_][\w.]*)\.length\b"
                             r"([^;]*);", inner):
            arr = m.group(3)
            local = f"_{arr.replace('.', '_')}_length"
            # A bound compared against, on an array whose length costs a read to fetch,
            # and not already cached (a second application would redeclare the local).
            if (not re.search(r"[<>]", m.group(2) + m.group(4)) or arr.startswith("msg.")
                    or re.search(rf"\b{local}\b", inner)):
                continue
            close = inner.find(")", m.end())
            brace = inner.find("{", close)
            if close < 0 or brace < 0 or inner[close + 1:brace].strip():
                continue
            end = D._span(inner, brace + 1)
            if end is None:
                continue
            loop = inner[m.start():end]
            a = re.escape(arr)
            if re.search(rf"\b{a}\s*\.\s*(?:push|pop)\s*\(|\b{a}\s*\.\s*length\s*"
                         rf"(?:=(?!=)|[-+*/]=|\+\+|--)|\bdelete\s+{a}\b", loop):
                continue
            line_start = inner.rfind("\n", 0, m.start()) + 1
            indent = _leading(inner[line_start:], r"\s*")
            header = inner[m.start():close + 1].replace(f"{arr}.length", local, 1)
            new_inner = (inner[:line_start] + f"{indent}uint256 {local} = {arr}.length;\n"
                         + inner[line_start:m.start()] + header + inner[close + 1:])
            return body.splice(source, new_inner)
        return source

    # The lock's storage slot: a fixed hash, far from any slot the compiler allocates.
    # A `bool locked` state variable would be appended to the declaring contract's
    # layout -- and when that contract is a base, every variable of the contract under
    # test moves up a slot, which the differential storage sweep reports as a divergence
    # on every input.
    _LOCK_SLOT = "0xa9de7e5496496c552ddd491190a75252e54b1df8d12890690d07568839f73115"
    _LOCK = "solsmithNonReentrant"

    @staticmethod
    def _guard_reentry(source: str, fn_name: str, contract: str | None = None) -> str:
        """Put a mutex on the function: a re-entrant call reverts.

        The repair for the shape `vuln.cei_reorder` cannot touch. In
        `if (msg.sender.call.value(am)()) { balances[msg.sender] -= am; }` the write is
        conditional on the call's success, so moving it above the call changes what the
        function does when the call fails, and the reorder rule declines -- the `CashOut`
        and `Collect` families of SmartBugs' reentrancy class.

        A modifier, not code spliced into the body, because a modifier's tail still runs
        after an early `return`; a lock released only at the end of the body would stay
        held after one, and lock every caller out. Defined once per contract, in the one
        that declares the function -- a base's modifier is visible to its heirs, not the
        other way round -- and skipped in a library or an interface.
        """
        D = DeterministicPatcher
        body = D._body(source, fn_name, contract)
        if not body:
            return source
        head = body.head
        if D._LOCK in head or re.search(r"\b(?:nonReentrant|noReentrancy|mutex)\b", head):
            return source
        # The modifier's two locals share the function's stack: on spank_chain_payment's
        # channel functions they were "Stack too deep".
        if len(D._names_in_scope(body)) + 2 >= D._LOCAL_ROOM:
            return source
        decl = None
        for m in re.finditer(r"\b(contract|library|interface)\s+[A-Za-z_]\w*\b[^{;]*{",
                             source):
            end = D._span(source, m.end())
            if end is not None and m.end() <= body.start < end:
                decl = m                       # innermost wins: keep scanning
        if decl is None or decl.group(1) != "contract":
            return source
        at = re.search(r"\breturns\s*\(", head)
        cut = at.start() if at else head.rstrip().rfind("{")
        new_head = head[:cut].rstrip() + f" {D._LOCK} " + head[cut:].lstrip()
        out = source[:body.start] + new_head + source[body.start + len(head):]
        if f"modifier {D._LOCK}" not in source[decl.end():D._span(source, decl.end())]:
            modifier = (
                f"\n    modifier {D._LOCK}() {{\n"
                f"        bytes32 slot = {D._LOCK_SLOT};\n"
                f"        uint256 held;\n"
                f"        assembly {{ held := sload(slot) }}\n"
                f"        require(held == 0);\n"
                f"        assembly {{ sstore(slot, 1) }}\n"
                f"        _;\n"
                f"        assembly {{ sstore(slot, 0) }}\n"
                f"    }}\n")
            out = out[:decl.end()] + modifier + out[decl.end():]
        return out

    @staticmethod
    def _reorder_to_cei(source: str, fn_name: str, contract: str | None = None) -> str:
        """Move state writes that follow an external call ahead of it."""
        body = DeterministicPatcher._body(source, fn_name, contract)
        if not body:
            return source
        inner = body.inner
        lines = inner.split("\n")
        # `.call{value: x}("")` is 0.8 syntax; `.call.value(x)()` is what 0.4.x writes,
        # and `send` / `transfer` hand control over just the same. Matching only the
        # first form excluded every legacy contract, which in a vulnerability corpus is
        # very nearly all of them.
        call_at = next((i for i, ln in enumerate(lines)
                        if re.search(r"\.call\s*[{.(]|\.send\s*\(|\.transfer\s*\(", ln)),
                       None)
        if call_at is None:
            return source
        # the check guarding the call's return value must travel with it
        end = call_at + 1
        while end < len(lines) and re.search(r"require\s*\(|revert\s*\(|throw\b",
                                             lines[end]):
            end += 1
        writes = [i for i in range(end, len(lines))
                  if re.match(r"\s*[A-Za-z_][A-Za-z0-9_\[\]\.]*\s*(=|[-+]=)", lines[i])]
        if not writes:
            return source
        # Decline when the write sits *inside* the branch that tests the call.
        #
        # `if (msg.sender.call.value(_am)()) { balances[msg.sender] -= _am; }` only
        # debits when the transfer succeeded. Hoisting the debit above the call also
        # takes it out of that branch, so the patched contract debits on a *failed*
        # transfer too -- a real behavioural change on honest input, which the benign
        # half of the obligation correctly refuses. Sound CEI here needs the conditional
        # turned into a require as well, which is beyond a line-moving rule; emitting
        # nothing is honest, and emitting a wrong patch is not.
        call_indent = len(lines[call_at]) - len(lines[call_at].lstrip())
        if any(len(lines[i]) - len(lines[i].lstrip()) > call_indent for i in writes):
            return source

        moved = [lines[i] for i in writes]
        rest = [ln for i, ln in enumerate(lines) if i not in writes]
        return body.splice(source, "\n".join(rest[:call_at] + moved + rest[call_at:]))

    # ---- agent interface -----------------------------------------------------------
    def apply(self, plan, facts, source: str, contract: str, holds,
              references=None) -> PatchResult:
        out = source
        applied: list[str] = []
        fn_name = facts.signature.split("(")[0].split(".")[-1]
        for pid in plan.pattern_ids:
            rule = self.rules.get(pid)
            if rule is None:
                continue
            rewritten = rule(out, fn_name, contract)
            if rewritten != out:
                out = rewritten
                applied.append(pid)
        note = (f"deterministic: applied {applied}" if applied
                else f"deterministic: no rule matched {plan.pattern_ids}")
        return PatchResult(source=out, applied=applied, notes=note, raw=note)

    def refine(self, category: str, detail: str, previous: str, source: str,
               counterexample: dict | None = None) -> PatchResult:
        """No refinement strategy: reverting is the honest response to a rejection."""
        note = f"deterministic: cannot refine after {category}, reverting"
        return PatchResult(source=source, applied=[], notes=note, raw=note)
