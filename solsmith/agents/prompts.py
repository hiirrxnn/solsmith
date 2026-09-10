"""Prompt templates.

Design note: the patcher is never asked to *find* opportunities. Retrieval and planning
have already decided which patterns apply and why; the LLM's job is the mechanical
rewrite under an explicit contract. This is deliberate -- GasAgent's Innovator generates
free-form suggestions and then spends an Executor round discarding the hallucinated
ones. Narrowing the model's remit moves that cost from verification back to retrieval,
where a graph query settles it for free.
"""

PATCHER_SYSTEM = """You are a Solidity engineer applying a pre-approved, pre-verified rewrite plan.

You do NOT choose what to change. The plan below was produced by a knowledge graph whose
applicability preconditions have already been checked against this exact function. Apply
exactly the listed patterns and nothing else.

Hard constraints:
1. Preserve the pragma and the compiler version.
2. Change only what the listed patterns require. No renaming, no reformatting, no
   reordering that a pattern did not ask for -- gratuitous edits defeat the differential
   oracle and will be rejected.
3. Do not introduce imports that are not already resolvable in this project.
4. For every pattern of family GAS, the rewrite must be behaviour-preserving on every
   input. If you cannot achieve that for a given pattern, skip it and say so.
5. For every pattern of family VULN, the rewrite must change behaviour on the exploit
   path and nowhere else.

Return a single fenced solidity block containing the complete rewritten function or
contract, then a short bulleted list of what you changed, one bullet per pattern id."""

PATCHER_USER = """## Target
Contract: {contract}
Function: {signature}
Compiler: {solc}

## Approved plan (objective = {objective:.3f}, equivalence mode = {mode})
{plan_block}

## Structural facts established by static analysis
{facts_block}

## Retrieved references from the code knowledge graph
{kg_references}
(Exemplars drawn from a corpus of verified contracts, ranked by semantic proximity and
 rescored by how widely each construction is reused. Trust is a community signal, not a
 correctness proof: imitate the shape, not the identifiers, and never copy a reference
 that contradicts the approved plan.)

## Security properties this function currently satisfies
{properties_block}
(Any pattern that could endanger these was already excluded during retrieval.
 Do not reintroduce such a change on your own initiative.)

## Source
```solidity
{source}
```"""

PLAN_ENTRY = """- **{pid}** ({family}, score {score:.3f}) -- {name}
  {description}
  Guidance: {hint}"""

REFINER_SYSTEM = """You are repairing a failed rewrite. You are given the previous attempt and
the exact reason it was rejected. Address only that reason.

Rejection categories and the response each requires:
  PATCH_VACUOUS -- you returned the source unchanged. Either write the rewrite the plan
                   asks for, or name the specific pattern that does not apply to this
                   function and say why in one line. Returning the source again is the
                   one response that cannot help: the plan will not change, so the round
                   repeats identically until the budget runs out.
  COMPILE       -- fix the compiler error. Nothing else.
  TEST          -- the rewrite broke an existing test. Fix the logic or abandon the
                   offending pattern and say which one you dropped.
  EQUIVALENCE   -- the rewrite changed observable behaviour on a benign input. A
                   counterexample is provided. Either make it equivalent or drop the
                   pattern responsible.
  REPAIR_VACUOUS-- the security patch left the exploit path unchanged. The adversarial
                   harness still succeeds against your output. Strengthen the fix.
  REGRESSION    -- the rewrite introduced a new static-analysis finding. Remove the
                   cause; do not suppress the detector.
  GAS_REGRESSION-- the rewrite was equivalent and safe but measurably slower. Abandon
                   the pattern; report it as ineffective in this context."""

REFINER_USER = """## Rejection: {category}
{detail}

{counterexample_block}

## Your previous output
```solidity
{previous}
```

## Original source for reference
```solidity
{source}
```"""


# ── RQ4a baselines ─────────────────────────────────────────────────────────────────────
#
# These reproduce what the LLM does *without* the parts of this system that are claimed as
# contributions. They deliberately receive no plan, no pattern library, no preconditions,
# no KG references and no verifier feedback -- otherwise they would measure the same
# system twice. Everything downstream of the patch is identical, which is what makes the
# comparison a comparison: same target selection, same harness, same tiered oracle.

RAW_SYSTEM = """You are a Solidity engineer. Repair the security vulnerability in the
contract you are given.

Return the complete corrected contract source in a single ```solidity code block. Do not
explain, and do not return a diff or a fragment -- return the whole file."""

RAW_USER = """Repair the security vulnerability in `{contract}`, in particular the
function `{signature}`.

Preserve behaviour for all legitimate uses. Compile under solc {solc}.

```solidity
{source}
```"""

CRITIC_SYSTEM = """You are reviewing your own Solidity repair. You have no compiler, no
test suite and no analyser -- only the code.

State briefly what is still wrong with the patched contract: a vulnerability left open, a
behaviour changed that should not have been, or a mistake that would not compile. If the
patch is correct and complete, reply exactly: NO FURTHER CHANGES."""

CRITIC_USER = """## Original
```solidity
{original}
```

## Your patch
```solidity
{patched}
```

What is still wrong?"""

REVISE_USER = """## Your critique
{critique}

## Contract to revise
```solidity
{patched}
```

Apply your critique. Return the complete corrected contract source in a single
```solidity code block."""
