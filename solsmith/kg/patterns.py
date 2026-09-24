"""Load the seed pattern library from JSON into typed objects / the graph store."""
from __future__ import annotations

import json
from pathlib import Path

from .schema import (
    EquivalenceMode,
    GuardedViolation,
    Pattern,
    PatternFamily,
    PatternScope,
    Precondition,
    SecurityProperty,
    Severity,
)


def _parse_violations(raw: list) -> list[GuardedViolation]:
    """Accept "prop" or {"property": "prop", "when": [...]}.

    The bare-string form is kept for the many patterns whose tension is unconditional;
    it simply produces an empty guard.
    """
    out = []
    for item in raw or []:
        if isinstance(item, str):
            out.append(GuardedViolation(property=item))
        else:
            out.append(GuardedViolation(property=item["property"],
                                        when=item.get("when", [])))
    return out

PATTERN_ROOT = Path(__file__).resolve().parents[2] / "patterns"


def load_security_properties(root: Path = PATTERN_ROOT) -> list[SecurityProperty]:
    data = json.loads((root / "security_properties.json").read_text())
    return [SecurityProperty(**d) for d in data]


def load_preconditions(root: Path = PATTERN_ROOT) -> list[Precondition]:
    data = json.loads((root / "preconditions.json").read_text())
    return [Precondition(id=d["id"], description=d["description"],
                         evaluator=d["evaluator"], params=d.get("params", {}))
            for d in data]


def load_patterns(root: Path = PATTERN_ROOT) -> list[Pattern]:
    out: list[Pattern] = []
    for path in sorted(root.rglob("seed_*.json")):
        for d in json.loads(path.read_text()):
            out.append(Pattern(
                id=d["id"],
                family=PatternFamily(d["family"]),
                name=d["name"],
                description=d["description"],
                equivalence_mode=EquivalenceMode(d["equivalence_mode"]),
                scope=PatternScope(d.get("scope", "FUNCTION")),
                solc_min=d.get("solc_min", "0.4.0"),
                solc_max=d.get("solc_max", "0.9.0"),
                severity=Severity(d["severity"]) if d.get("severity") else None,
                requires=d.get("requires", []),
                may_violate=_parse_violations(d.get("may_violate")),
                establishes=d.get("establishes", []),
                conflicts_with=d.get("conflicts_with", []),
                enables=d.get("enables", []),
                subsumes=d.get("subsumes", []),
                rewrite_hint=d.get("rewrite_hint", ""),
                tags=d.get("tags", []),
            ))
    return out


def validate(patterns: list[Pattern], preconds: list[Precondition],
             props: list[SecurityProperty]) -> list[str]:
    """Referential integrity check. Run in CI -- a dangling edge silently disables a filter."""
    errs: list[str] = []
    pid = {p.id for p in patterns}
    cid = {c.id for c in preconds}
    sid = {s.id for s in props}
    # Every precondition must have a registered evaluator. Without this the failure is
    # silent and doubly damaging: `active_preconditions` cannot evaluate it, so the
    # precondition reads as *false*, S1 stops filtering on it, and the same set is the
    # context key for contextual negative feedback -- so failures get attached to a
    # context that does not describe the function they happened in.
    from ..retrieval.constraints import REGISTRY

    for c in preconds:
        if c.evaluator not in REGISTRY:
            errs.append(
                f"{c.id}: no evaluator registered for {c.evaluator!r} -- it would read "
                f"as false everywhere, silently disabling the filter that uses it")

    for p in patterns:
        for r in p.requires:
            if r not in cid:
                errs.append(f"{p.id}: unknown precondition {r}")
        for gv in p.may_violate:
            if gv.property not in sid:
                errs.append(f"{p.id}: unknown security property {gv.property}")
            for w in gv.when:
                if w not in cid:
                    errs.append(f"{p.id}: MAY_VIOLATE guard names unknown precondition {w}")
        for r in p.establishes:
            if r not in sid:
                errs.append(f"{p.id}: unknown security property {r}")
        for r in p.conflicts_with + p.enables + p.subsumes:
            if r not in pid:
                errs.append(f"{p.id}: unknown pattern {r}")
        # CONFLICTS_WITH means "mutually exclusive in one round", and mutual exclusion is
        # symmetric by definition. `gas.immutable_or_constant` was named by
        # `vuln.unguarded_initializer` and did not name it back -- you cannot both add an
        # initializer that writes state after construction and promote that state to
        # `immutable`, so the relation holds both ways and only one direction said so.
        #
        # `_feasible` happens to catch it regardless, because it tests every member of a
        # subset against its own conflict list, so nothing was mis-planned. What breaks is
        # everything that reads the *graph*: `MATCH (a)-[:CONFLICTS_WITH]->(b)` is
        # directed, so a query starting from the gas pattern finds nothing, and a figure
        # drawn from the graph shows a one-way arrow for a symmetric relation.
        for conflict_id in p.conflicts_with:
            other = next((o for o in patterns if o.id == conflict_id), None)
            if other is not None and p.id not in other.conflicts_with:
                errs.append(
                    f"{p.id}: conflicts_with {conflict_id}, which does not name it back -- mutual "
                    f"exclusion is symmetric, so declare it on both")
        if p.family is PatternFamily.GAS and p.equivalence_mode is not EquivalenceMode.STRICT:
            errs.append(f"{p.id}: gas patterns must require STRICT equivalence")
        if p.family is PatternFamily.VULN and p.equivalence_mode is not EquivalenceMode.CONDITIONAL:
            errs.append(f"{p.id}: repair patterns must require CONDITIONAL equivalence")
    return errs
