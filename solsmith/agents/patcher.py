"""LLM-backed patch application."""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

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


def _extract_solidity(text: str) -> str:
    m = re.search(r"```(?:solidity)?\s*\n(.*?)```", text, re.DOTALL)
    return (m.group(1) if m else text).strip()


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
        self.client = client or OpenAI(base_url=cfg.base_url, api_key=cfg.api_key)
        self.model = cfg.model

    def _chat(self, system: str, user: str) -> tuple[str, int, int]:
        r = self.client.chat.completions.create(
            model=self.model,
            temperature=CONFIG.llm.temperature,
            max_tokens=CONFIG.llm.max_tokens,
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": user}],
        )
        u = r.usage
        return (r.choices[0].message.content or "",
                getattr(u, "prompt_tokens", 0), getattr(u, "completion_tokens", 0))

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
        raw, pt, ct = self._chat(prompts.PATCHER_SYSTEM, user)
        return PatchResult(source=_extract_solidity(raw), applied=plan.pattern_ids,
                           notes=raw, raw=raw, prompt_tokens=pt, completion_tokens=ct)

    def refine(self, category: str, detail: str, previous: str, source: str,
               counterexample: dict | None = None) -> PatchResult:
        ce_block = ""
        if counterexample:
            ce_block = f"## Counterexample\n```json\n{counterexample}\n```"
        user = prompts.REFINER_USER.format(
            category=category, detail=detail, previous=previous, source=source,
            counterexample_block=ce_block,
        )
        raw, pt, ct = self._chat(prompts.REFINER_SYSTEM, user)
        return PatchResult(source=_extract_solidity(raw), applied=[], notes=raw,
                           raw=raw, prompt_tokens=pt, completion_tokens=ct)


# --------------------------------------------------------------------------------------
# Test double
# --------------------------------------------------------------------------------------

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
    def _body(source: str, fn_name: str):
        """Locate a function and split it into (head, inner, closing brace).

        Brace counting rather than a `\n    }` anchor. The anchor assumed four-space
        indentation and a modern layout, so it silently failed on every contract in the
        SmartBugs corpus -- which is two-space indented -- and the patcher reported
        "source unchanged" for a rule that had simply never located the function.
        """
        m = re.search(rf"function\s+{re.escape(fn_name)}\s*\([^)]*\)[^{{]*{{", source)
        if not m:
            return None
        start = m.end()                       # first character inside the body
        depth, i = 1, start
        while i < len(source) and depth:
            if source[i] == "{":
                depth += 1
            elif source[i] == "}":
                depth -= 1
            i += 1
        if depth:
            return None
        return source[m.start():start], source[start:i - 1], source[i - 1:i]

    def __init__(self):
        self.rules = {
            "gas.storage_to_memory_cache": self._cache_repeated_reads,
            "vuln.cei_reorder": self._reorder_to_cei,
        }

    # ---- rules ---------------------------------------------------------------------
    @staticmethod
    def _cache_repeated_reads(source: str, fn_name: str) -> str:
        """Hoist a state variable read more than once in a function into a local."""
        body = DeterministicPatcher._body(source, fn_name)
        if not body:
            return source
        head, inner, tail = body
        counts = Counter(re.findall(r"\b([a-z_][A-Za-z0-9_]*)\b", inner))
        for var, n in counts.most_common():
            if n < 2 or var in ("uint256", "return", "if"):
                continue
            if not re.search(rf"^\s*(uint256|address|bool)\s+public\s+{var}\b", source, re.MULTILINE):
                continue
            # Hoist *reads* only; assignments keep targeting storage. This deliberately
            # does not check whether the variable is also written in the function, and
            # so will happily emit the unsafe cache when it is -- which is the point.
            # A gas-focused pass has no reason to refuse it: the rewrite is locally
            # plausible and saves real SLOADs. What makes it wrong is a fact about the
            # *other* family of patches, and that fact lives in the graph as
            # CONFLICTS_WITH / MAY_VIOLATE, not in the rewriter. A pipeline without
            # those edges ships the bug; that is what RQ2 measures.
            local = f"_{var}"
            cached = re.sub(rf"\b{var}\b(?!\s*(?:=(?!=)|[-+*/]=))", local, inner)
            if cached == inner:
                continue
            decl = f"\n        uint256 {local} = {var};"
            return source.replace(head + inner + tail, head + decl + cached + tail)
        return source

    @staticmethod
    def _reorder_to_cei(source: str, fn_name: str) -> str:
        """Move state writes that follow an external call ahead of it."""
        body = DeterministicPatcher._body(source, fn_name)
        if not body:
            return source
        head, inner, tail = body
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
        moved = [lines[i] for i in writes]
        rest = [ln for i, ln in enumerate(lines) if i not in writes]
        new_inner = "\n".join(rest[:call_at] + moved + rest[call_at:])
        return source.replace(head + inner + tail, head + new_inner + tail)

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
            rewritten = rule(out, fn_name)
            if rewritten != out:
                out, _ = rewritten, applied.append(pid)
        note = (f"deterministic: applied {applied}" if applied
                else f"deterministic: no rule matched {plan.pattern_ids}")
        return PatchResult(source=out, applied=applied, notes=note, raw=note)

    def refine(self, category: str, detail: str, previous: str, source: str,
               counterexample: dict | None = None) -> PatchResult:
        """No refinement strategy: reverting is the honest response to a rejection."""
        note = f"deterministic: cannot refine after {category}, reverting"
        return PatchResult(source=source, applied=[], notes=note, raw=note)
