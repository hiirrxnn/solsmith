"""Every Slither detector must register, because a skipped one is a silent blind spot.

`SolidityFacts._run_detectors` walks `slither.detectors.all_detectors`, registers each
class with an `ARGUMENT`, and skips any that raises:

    try:
        sl.register_detector(cls)
    except Exception:
        continue

Nothing records the skip. A detector that stopped registering -- a Slither upgrade
changing a base class, a renamed attribute -- would take its whole vulnerability class
with it: `findings_before` drops, the funnel looks the same, and the corpus quietly stops
being able to see, say, reentrancy at all. Every downstream number is computed from those
findings, including `security_delta` and which contracts are even selected for repair.

All 102 register today, so the `continue` is defensive rather than active, and this test
exists to keep it that way. It pins the count rather than the names: a new Slither release
legitimately adds detectors, and a test that forbade that would be turned off. A *drop* is
the thing that cannot be allowed to pass silently.
"""
from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures" / "Staking.sol"

# What registered when this was written. Raise it when Slither adds detectors; never
# lower it without saying which class of vulnerability the corpus can no longer see.
KNOWN_GOOD = 102


def _candidates() -> list[type]:
    from slither.detectors import all_detectors

    return [c for c in (getattr(all_detectors, n) for n in dir(all_detectors))
            if isinstance(c, type) and hasattr(c, "ARGUMENT")]


def test_every_detector_class_registers():
    if not FIXTURE.exists():                                    # pragma: no cover
        pytest.skip("fixture not present")
    try:
        from slither import Slither
    except ImportError:                                         # pragma: no cover
        pytest.skip("slither not installed")

    try:
        sl = Slither(str(FIXTURE))
    except Exception as exc:              # noqa: BLE001  # pragma: no cover
        # Broad on purpose: any compilation failure here is an environment problem
        # (missing solc, wrong version) and must skip rather than fail the suite.
        pytest.skip(f"no solc for the fixture: {type(exc).__name__}")

    failed = []
    for cls in _candidates():
        try:
            sl.register_detector(cls)
        except Exception as exc:                                # noqa: BLE001
            failed.append(f"{cls.__name__}: {type(exc).__name__}: {exc}"[:120])

    assert not failed, (
        "these detectors no longer register, so the corpus cannot see what they "
        "find and `_run_detectors` skips them without a word:\n  "
        + "\n  ".join(failed))


def test_the_detector_count_has_not_dropped():
    """Catches the case the loop above cannot: a detector that vanished from the module
    entirely, which raises nothing because there is nothing left to register."""
    n = len(_candidates())
    assert n >= KNOWN_GOOD, (
        f"slither exposes {n} detectors, down from {KNOWN_GOOD}. Findings will fall and "
        f"the funnel will not say why -- identify what was removed before lowering this."
    )
