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


class SlitherUnavailable(RuntimeError):
    """Slither did not produce a result. Distinct from producing an empty one."""


def run_slither(target: Path, solc: str | None = None) -> list[dict]:
    """Every finding Slither reports, or a raise if it could not tell us.

    This returned `[]` on three different things: a clean contract, a crash whose stdout
    would not parse, and a run that reported `success: false`. Only the first is a
    measurement, and collapsing the other two into it corrupts whichever side of the
    delta they land on:

      * a failure on the **baseline** makes `before` empty, so nothing can be `resolved`
        and every finding in the patched source is `introduced` -- the round is rejected
        for a regression it did not cause;
      * a failure on the **patched** source makes `after` empty, so every pre-existing
        finding is reported `resolved` -- which is the "27 findings resolved" line in
        docs/EXPERIMENTS.md, inflated by an analyser that crashed.

    The second is the dangerous one: it manufactures a headline number out of a tool
    failure, and looks exactly like a very good repair. No committed run shows the
    signature -- no contract reaching the planner had an empty baseline, and no
    resolution was recorded against one -- so this is latent rather than a correction to
    published figures. It is still the project's own recurring defect, and the fix is the
    project's own rule: surface the reason instead of defaulting to permissive.
    """
    args = [slither_bin(), str(target), "--json", "-"]
    if solc:
        args += ["--solc-solcs-select", solc]
    p = subprocess.run(args, capture_output=True, text=True, timeout=900)
    try:
        payload = json.loads(p.stdout)
    except json.JSONDecodeError as exc:
        raise SlitherUnavailable(
            f"slither produced no JSON for {Path(target).name}: "
            f"{(p.stderr or p.stdout or '(no output)').strip()[-300:]}") from exc
    if not payload.get("success"):
        raise SlitherUnavailable(
            f"slither reported failure for {Path(target).name}: "
            f"{str(payload.get('error'))[:300]}")
    return payload.get("results", {}).get("detectors", [])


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
