#!/usr/bin/env python3
"""BUILD_ORDER step 2's acceptance check: reproduce a known saving by hand.

    python scripts/validate_measurement.py bench/vault

The rule the build order sets is that no automated gas number is trusted until a
hand-applied optimization with a predictable effect has been measured and the measured
effect matches the prediction. This script is that check, kept runnable so it can be
re-run whenever the Foundry version moves.

The optimization is `gas.storage_to_memory_cache` on `Vault.ratio`, which reads
`totalDeposits` twice on the non-zero path. Caching it in memory should:

  * save roughly two warm SLOADs (~200 gas) on any test reaching the non-zero path;
  * cost a few gas on the early-return path, where the value is loaded and never reused;
  * raise deployment cost slightly, because the cached local adds bytecode.

All three are directional predictions made before measuring, which is the point.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.measure.gas import measure_delta
from solsmith.verify.forge import ForgeRunner

ORIGINAL = """        if (totalDeposits == 0) {
            return 0;
        }
        return (x * totalDeposits) / (totalDeposits + 1);"""

CACHED = """        uint256 total = totalDeposits;
        if (total == 0) {
            return 0;
        }
        return (x * total) / (total + 1);"""


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "bench/vault")
    src = root / "src" / "Vault.sol"
    # A generated harness defines two more contracts called `Vault`, so the runner is
    # told which source is the subject; a leftover harness would otherwise make
    # `forge inspect Vault` ambiguous and fail the run for an unrelated reason.
    shutil.rmtree(root / "test" / "solsmith", ignore_errors=True)
    runner = ForgeRunner(root, contract_source=Path("src") / "Vault.sol")
    original = src.read_text()

    try:
        before = runner.measure("Vault")
        if not before.compiled or before.failures:
            print(f"baseline is not green: {before.digest()}", file=sys.stderr)
            return 1

        patched = original.replace(ORIGINAL, CACHED)
        if patched == original:
            print("hand patch did not apply -- fixture drifted", file=sys.stderr)
            return 1
        src.write_text(patched)

        after = runner.measure("Vault")
        delta = measure_delta(before, after)
    finally:
        src.write_text(original)
        runner.build()          # leave the tree compiled against the original again

    print(f"tests   {before.tests_passed}/{before.tests_total} -> "
          f"{after.tests_passed}/{after.tests_total}")
    print(f"deploy  {before.deploy_gas} -> {after.deploy_gas}")
    print(f"delta   {delta.summary()}")
    print("per test:")
    for fn, d in sorted(delta.per_function.items(), key=lambda t: t[1]):
        if d:
            print(f"  {d:+6d}  {fn}")

    checks = {
        "tests still pass": after.tests_passed == after.tests_total and after.compiled,
        "some test got cheaper": any(d < 0 for d in delta.per_function.values()),
        "runtime_delta reflects the saving": (delta.runtime_delta or 0) < 0,
        "delta is recognised as an improvement": delta.improved,
        "deployment cost rose": (delta.deploy_delta or 0) > 0,
    }
    print()
    for label, ok in checks.items():
        print(f"  [{'PASS' if ok else 'FAIL'}] {label}")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
