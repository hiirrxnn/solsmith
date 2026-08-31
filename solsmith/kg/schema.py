"""SolSmith Knowledge Graph schema.

Departure from SCPatcher (Li et al., 2026): their KG stores *code* triples
(contract/function/variable/modifier + calls/owns/returns) and ranks candidates by
Global Usage Frequency. Ours adds three things they do not have:

  1. A `Pattern` layer spanning BOTH families (gas + vulnerability) in one graph.
  2. Applicability as *structure*: `REQUIRES -> Precondition` turns retrieval into a
     hard graph filter instead of a cosine-similarity threshold (cf. GasAgent's 0.7
     cutoff on jina embeddings).
  3. The gas/security tension as first-class edges: `MAY_VIOLATE` and `ESTABLISHES`
     link patterns to `SecurityProperty` nodes, so a gas rewrite that endangers a
     property the contract currently holds is excluded at *retrieval* time rather
     than caught post-hoc by the Executor.

`Instance` nodes carry empirically measured gas deltas from Foundry snapshots.
These, not LLM claims and not usage popularity, drive ranking (see retrieval/scoring).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class PatternFamily(str, Enum):
    GAS = "GAS"       # rewrite intended to reduce gas, must preserve behaviour
    VULN = "VULN"     # rewrite intended to remove a vulnerability, must change behaviour
                      # on exactly the exploit path and nowhere else


class EquivalenceMode(str, Enum):
    """The correctness relation a patch must satisfy. This is the joint-scope crux.

    A gas optimization is only valid if the patched contract is indistinguishable from
    the original on *every* input. A security repair is only valid if it is
    indistinguishable on every *benign* input and demonstrably different on at least
    one adversarial input -- a repair that preserves strict equivalence has not
    repaired anything.

    No prior system distinguishes these. SCPatcher re-runs Slither; GasAgent runs
    undifferentiated fuzzing; SolAgent checks that unit tests pass.
    """
    STRICT = "STRICT"            # forall inputs: C == C'
    CONDITIONAL = "CONDITIONAL"  # forall benign: C == C';  exists adversarial: C != C'


class PatternScope(str, Enum):
    """Whether a pattern rewrites one function or the contract's declarations.

    Discovered while running the analyser over real fixtures: `immutable_or_constant`,
    `struct_packing` and `bitmap_role_packing` operate on state-variable and struct
    declarations, not on function bodies. Treating them as function-scoped offered the
    same rewrite once per function in the contract -- three duplicate proposals for one
    edit. Scope makes the distinction explicit so contract-level patterns are planned
    once.
    """
    FUNCTION = "FUNCTION"
    CONTRACT = "CONTRACT"


@dataclass
class GuardedViolation:
    """A MAY_VIOLATE edge that only fires under stated structural conditions.

    An unguarded edge is too blunt. `storage_to_memory_cache` can go stale under re-entry
    -- but only if the function actually makes an external call. Applied unconditionally,
    the safety exclusion refused the optimization on every pure `view` function in the
    fixtures, which is where it is unambiguously safe and most worth having.

    `when` lists precondition ids that must ALL hold for the tension to be real. An empty
    list means the edge always fires.
    """
    property: str
    when: list[str] = field(default_factory=list)

    def fires(self, active_preconditions: set[str]) -> bool:
        return all(w in active_preconditions for w in self.when)


class Severity(str, Enum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    INFORMATIONAL = "INFORMATIONAL"


@dataclass
class Precondition:
    """A structural predicate over the target function, evaluable from the Slither IR.

    `evaluator` names a callable registered in retrieval.constraints.REGISTRY.
    Keeping these as graph nodes (rather than inline code) means a pattern's
    applicability is queryable in Cypher and a failed application can be attributed
    to a specific precondition when writing negative feedback back into the graph.
    """
    id: str
    description: str
    evaluator: str
    params: dict = field(default_factory=dict)


@dataclass
class SecurityProperty:
    id: str
    name: str
    description: str
    # Slither detector ids whose absence witnesses this property holding.
    witness_detectors: list[str] = field(default_factory=list)


@dataclass
class Instance:
    """One measured before/after application of a pattern.

    deploy_delta / runtime_delta are signed: negative means gas was saved.
    Populated by measure.gas from `forge snapshot`, never by the LLM.
    """
    id: str
    pattern_id: str
    code_before: str
    code_after: str
    solc_version: str
    deploy_delta: int | None = None
    runtime_delta: int | None = None
    equivalence_verified: bool = False
    equivalence_tier: str | None = None   # "T1_SLITHER" | "T2_FUZZ" | "T3_SYMBOLIC"
    source_repo: str | None = None


@dataclass
class Pattern:
    id: str
    family: PatternFamily
    name: str
    description: str
    equivalence_mode: EquivalenceMode
    scope: PatternScope = PatternScope.FUNCTION
    solc_min: str = "0.4.0"
    solc_max: str = "0.9.0"
    severity: Severity | None = None          # VULN family only
    requires: list[str] = field(default_factory=list)          # Precondition ids
    may_violate: list[GuardedViolation] = field(default_factory=list)
    establishes: list[str] = field(default_factory=list)       # SecurityProperty ids
    conflicts_with: list[str] = field(default_factory=list)    # Pattern ids
    enables: list[str] = field(default_factory=list)           # Pattern ids
    subsumes: list[str] = field(default_factory=list)          # Pattern ids
    rewrite_hint: str = ""                                     # guidance handed to the patcher agent
    tags: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------------------
# Cypher DDL
# --------------------------------------------------------------------------------------

SCHEMA_DDL: list[str] = [
    # --- uniqueness ---
    "CREATE CONSTRAINT pattern_id IF NOT EXISTS FOR (p:Pattern) REQUIRE p.id IS UNIQUE",
    "CREATE CONSTRAINT precond_id IF NOT EXISTS FOR (c:Precondition) REQUIRE c.id IS UNIQUE",
    "CREATE CONSTRAINT secprop_id IF NOT EXISTS FOR (s:SecurityProperty) REQUIRE s.id IS UNIQUE",
    "CREATE CONSTRAINT instance_id IF NOT EXISTS FOR (i:Instance) REQUIRE i.id IS UNIQUE",
    "CREATE CONSTRAINT contract_id IF NOT EXISTS FOR (c:Contract) REQUIRE c.id IS UNIQUE",
    "CREATE CONSTRAINT function_id IF NOT EXISTS FOR (f:Function) REQUIRE f.id IS UNIQUE",
    "CREATE CONSTRAINT statevar_id IF NOT EXISTS FOR (v:StateVar) REQUIRE v.id IS UNIQUE",
    "CREATE CONSTRAINT modifier_id IF NOT EXISTS FOR (m:Modifier) REQUIRE m.id IS UNIQUE",
    # --- lookup indexes ---
    "CREATE INDEX pattern_family IF NOT EXISTS FOR (p:Pattern) ON (p.family)",
    "CREATE INDEX function_sig IF NOT EXISTS FOR (f:Function) ON (f.signature)",
    # --- vector index over function embeddings (semantic tie-break only) ---
    """CREATE VECTOR INDEX function_embedding IF NOT EXISTS
       FOR (f:Function) ON (f.embedding)
       OPTIONS {indexConfig: {`vector.dimensions`: 768,
                              `vector.similarity_function`: 'cosine'}}""",
]

# Relationship vocabulary, documented for reference and used by store.py.
RELATIONSHIPS = {
    # ---- pattern layer ----
    "REQUIRES":       ("Pattern", "Precondition",     "pattern is applicable only if precondition holds"),
    "MAY_VIOLATE":    ("Pattern", "SecurityProperty", "applying this may break the property, subject to the edge's `when` guard"),
    "ESTABLISHES":    ("Pattern", "SecurityProperty", "applying this makes the property hold (repair)"),
    "CONFLICTS_WITH": ("Pattern", "Pattern",          "mutually exclusive in one round; spans families"),
    "ENABLES":        ("Pattern", "Pattern",          "applying source unlocks or amplifies target"),
    "SUBSUMES":       ("Pattern", "Pattern",          "source is a strict generalisation of target (dedup)"),
    "EVIDENCE_FOR":   ("Instance", "Pattern",         "measured application, carries deploy/runtime deltas"),
    "FAILED_IN":      ("Pattern", "Precondition",     "contextual negative result; carries failure count"),
    # ---- code layer (Slither-derived; Heimdallr-style dependency graph) ----
    "INHERITS":       ("Contract", "Contract",  "C3 linearisation order; how CALLS reaches a base"),
    "DECLARES":       ("Contract", "Function",  ""),
    "OWNS":           ("Contract", "StateVar",  ""),
    "CALLS":          ("Function", "Function",  ""),
    "READS":          ("Function", "StateVar",  ""),
    "WRITES":         ("Function", "StateVar",  ""),
    "GUARDED_BY":     ("Function", "Modifier",  ""),
    "CONTAINS_LOOP":  ("Function", "Loop",      ""),
    "EXT_CALL":       ("Function", "ExternalCall", ""),
    "HOLDS":          ("Function", "SecurityProperty", "property currently satisfied by this function"),
}
