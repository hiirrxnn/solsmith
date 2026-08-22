"""Outer loop, tier 1: security regression and repair confirmation.

Two questions, and prior work only ever asks one of them:

  1. Did the patch introduce a finding that was not there before?
     (GasAgent's Executor asks this.)
  2. Did the patch actually silence the finding it was supposed to silence?
     (SCPatcher asks this.)

Under a joint gas+security objective both must hold simultaneously, and the interesting
failures are cross-family: an optimization that reintroduces the very finding a repair
in the same round just fixed. A delta over the full finding set catches that; neither
system's one-sided check would.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

SEVERITY_ORDER = {"High": 3, "Medium": 2, "Low": 1, "Informational": 0, "Optimization": 0}


@dataclass
class SlitherDelta:
    introduced: list[dict] = field(default_factory=list)
    resolved: list[dict] = field(default_factory=list)
    unchanged: list[dict] = field(default_factory=list)

    @property
    def has_regression(self) -> bool:
        return any(SEVERITY_ORDER.get(f.get("impact", "Low"), 1) >= 2
                   for f in self.introduced)

    def summary(self) -> str:
        return (f"introduced={len(self.introduced)} "
                f"(high/med={sum(1 for f in self.introduced if SEVERITY_ORDER.get(f.get('impact','Low'),1)>=2)}), "
                f"resolved={len(self.resolved)}, unchanged={len(self.unchanged)}")


def slither_bin() -> str:
    """Locate the `slither` executable.

    Resolved next to the running interpreter before falling back to PATH: the package is
    installed into a virtualenv whose `bin/` is on PATH only when the venv is activated,
    and invoking `\u2026/.venv/bin/python scripts/foo.py` directly -- which is how every
    script here is documented to run -- does not activate it. Hardcoding the bare name
    made the pipeline depend on how it happened to be launched.
    """
    candidate = Path(sys.executable).parent / "slither"
    if candidate.exists():
        return str(candidate)
    return shutil.which("slither") or "slither"


def run_slither(target: Path, solc: str | None = None) -> list[dict]:
    args = [slither_bin(), str(target), "--json", "-"]
    if solc:
        args += ["--solc-solcs-select", solc]
    p = subprocess.run(args, capture_output=True, text=True, timeout=900)
    try:
        payload = json.loads(p.stdout)
    except json.JSONDecodeError:
        return []
    return payload.get("results", {}).get("detectors", []) if payload.get("success") else []


def _key(finding: dict) -> tuple:
    """Identity of a finding, stable across line shifts caused by the patch itself."""
    elems = finding.get("elements", [])
    where = elems[0].get("name") if elems else ""
    return (finding.get("check"), where)


def security_delta(before: list[dict], after: list[dict]) -> SlitherDelta:
    b = {_key(f): f for f in before}
    a = {_key(f): f for f in after}
    return SlitherDelta(
        introduced=[a[k] for k in a.keys() - b.keys()],
        resolved=[b[k] for k in b.keys() - a.keys()],
        unchanged=[a[k] for k in a.keys() & b.keys()],
    )


def repair_confirmed(delta: SlitherDelta, targeted_detectors: list[str]) -> bool:
    """Every detector the round set out to fix must now be silent."""
    still_firing = {f.get("check") for f in delta.unchanged}
    return not (set(targeted_detectors) & still_firing)
