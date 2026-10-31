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
from collections import Counter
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
    p = subprocess.run(args, capture_output=True, check=False, text=True, timeout=900)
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


def _keyed(findings: list[dict]) -> dict[tuple, dict]:
    """Findings by key, with an occurrence index so co-located ones stay distinct.

    `_key` is `(check, enclosing function)` and deliberately carries no line numbers,
    which the patch itself shifts. The cost was multiplicity: a function with three
    `unchecked-send` findings had one key, so `{_key(f): f for f in findings}` kept the
    last and silently discarded two. Measured over five corpus contracts, **55 of 216
    findings (25%) collapsed** -- `BECToken.sol` lost 13 of 27, and
    `king_of_the_ether_throne.sol` folded three distinct `unchecked-send` findings in
    `claimThrone` into one.

    Both halves of the delta were wrong as a result, and one of them unsoundly:

      * `resolved` undercounts. Fixing one of three co-located findings leaves the key
        present, so it reports zero resolved; fixing all three reports one.
      * `introduced` can **miss a real regression**. A patch that adds a second
        `unchecked-send` to a function that already has one produces a key that is
        already in `before`, so it lands in `unchanged` and `has_regression` stays False.
        Tier 1 then passes a patch that introduced the very class of bug it is meant to
        catch.

    The index rather than the node text. Slither's second element is the offending
    expression -- `msg.sender.send(valuePaid)` -- which distinguishes these three
    perfectly and is line-free, but it is *patch-sensitive*: renaming a local turns one
    finding into a resolved-plus-introduced pair, and reports a repair that did not
    happen. An occurrence index is stable under any edit that does not change how many
    findings of that kind the function has, which is exactly the property the delta needs.

    It does mean identity within a group is positional: resolving the first of three is
    recorded as the third going away. The dicts in `resolved` are then the wrong member
    of an interchangeable group, and the counts -- which is what `has_regression`,
    `repair_confirmed` and every reported figure use -- are right.
    """
    out: dict[tuple, dict] = {}
    seen: Counter = Counter()
    for f in findings:
        base = _key(f)
        out[(*base, seen[base])] = f
        seen[base] += 1
    return out


def security_delta(before: list[dict], after: list[dict]) -> SlitherDelta:
    b = _keyed(before)
    a = _keyed(after)
    return SlitherDelta(
        introduced=[a[k] for k in a.keys() - b.keys()],
        resolved=[b[k] for k in b.keys() - a.keys()],
        unchanged=[a[k] for k in a.keys() & b.keys()],
    )


# Slither is not a function of its input. On an unchanged `lucky_doubler`,
# `controlled-array-length` reports one finding or two from run to run, through its taint
# analysis and with the hash seed fixed; one file of the 139 it analyses here, six runs
# each. The occurrence index in `_keyed` turns that second finding into an "introduced"
# on one round and a "resolved" on the next, and the round's fate moved with it.
SLITHER_SAMPLES = 4


def stable_delta(before: list[list[dict]], after: list[list[dict]]) -> SlitherDelta:
    """`security_delta` over several runs of each side, counting only what they agree on.

    Introduced means every run of the patch has it and no run of the original did;
    resolved, the other way about. A finding some runs report and others do not is
    neither, whichever side it flickers on. One run a side is exactly `security_delta`.
    """
    b, a = [_keyed(s) for s in before], [_keyed(s) for s in after]
    b_ever = {k: f for s in b for k, f in s.items()}
    a_ever = {k: f for s in a for k, f in s.items()}
    b_always = set.intersection(*(set(s) for s in b))
    a_always = set.intersection(*(set(s) for s in a))
    return SlitherDelta(
        introduced=[a_ever[k] for k in a_always - b_ever.keys()],
        resolved=[b_ever[k] for k in b_always - a_ever.keys()],
        unchanged=[a_ever[k] for k in a_ever.keys() & b_ever.keys()],
    )


def sampled_delta(baseline: list[list[dict]], target: Path, solc: str | None,
                  first: list[dict]) -> SlitherDelta:
    """The delta against `target`, sampled further only if one run says something moved.

    Most rounds change no finding, and those cost nothing extra. A round that appears to
    is the one whose verdict or count depends on Slither agreeing with itself.
    """
    delta = stable_delta(baseline, [first])
    if not (delta.introduced or delta.resolved):
        return delta
    more = [run_slither(target, solc) for _ in range(SLITHER_SAMPLES - 1)]
    return stable_delta(baseline, [first, *more])


def repair_confirmed(delta: SlitherDelta, targeted_detectors: list[str]) -> bool:
    """Every detector the round set out to fix must now be silent."""
    still_firing = {f.get("check") for f in delta.unchanged}
    return not (set(targeted_detectors) & still_firing)
