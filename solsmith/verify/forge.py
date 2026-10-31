"""Inner loop: compile, test, and measure with Foundry."""
from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from ..config import CONFIG


def fuzz_seed_args() -> list[str]:
    """`--fuzz-seed` and `--threads 1` for every forge invocation that fuzzes.

    The seed alone is not enough, and for a while that was believed otherwise. Forge 1.7
    fuzzes on every logical core by default, and which worker reaches a failing input
    first is a race: a probe that fails on one random input in a thousand failed after
    1,056 runs and then 2,238 runs *under the same seed*. With `--threads 1` the same
    seed fails at the same run every time (132, 132, 132; seed 0x2: 209, 209). The
    `threads` key in foundry.toml does not do this -- only the flag.

    Measured on the reentrancy class before adopting it: single-threaded runs matched
    each other on every field of all 31 rows, *and* matched the multi-threaded run at the
    same seed, so it changes no verdict -- and per-contract time fell about 20%, because
    four corpus workers each running an 8-thread forge had put 32 threads on 8 cores.
    """
    seed = CONFIG.verify.fuzz_seed
    return ["--fuzz-seed", seed, "--threads", "1"] if seed else []


# Sentinel: "forge had no estimate to give", as distinct from "the estimate is unbounded".
_MISSING = object()


@dataclass
class ForgeFeedback:
    compiled: bool = False
    compile_errors: list[str] = field(default_factory=list)
    tests_total: int = 0
    tests_passed: int = 0
    failures: list[dict] = field(default_factory=list)      # {test, reason, trace}
    gas_per_function: dict[str, int] = field(default_factory=dict)
    # Per entrypoint: did one ordinary call succeed? Keyed by the probe's name, so an
    # overload's second entrypoint is `fn_1`. Empty when the probe has no serve calls.
    served: dict[str, bool] = field(default_factory=dict)
    deploy_gas: int | None = None

    @property
    def pass_rate(self) -> float:
        return self.tests_passed / self.tests_total if self.tests_total else 0.0

    def digest(self) -> str:
        """Compact string used for the oscillation check (SolAgent sec 3.3.4)."""
        parts = [f"compiled={self.compiled}", f"pass={self.tests_passed}/{self.tests_total}"]
        parts += sorted(e[:120] for e in self.compile_errors)
        parts += sorted(f"{f.get('test')}:{str(f.get('reason'))[:80]}" for f in self.failures)
        return "|".join(parts)


class ForgeRunner:
    # Generated differential harnesses live here. They deploy the original and patched
    # contract side by side, so they are excluded from the inner loop: the inner loop
    # asks "do the author's tests still pass", and the equivalence harness is neither
    # the author's nor a pass/fail signal about the patch alone.
    HARNESS_GLOB = "test/solsmith/*"

    def __init__(self, project_root: Path, bin_path: str | None = None,
                 contract_source: str | Path | None = None):
        # Resolved, because every subprocess here runs with cwd=self.root: a relative
        # root would be re-resolved against itself for any path handed to forge.
        self.root = Path(project_root).resolve()
        self.bin = bin_path or CONFIG.tools.forge
        # Path of the contract under test, relative to the root. The harness deploys
        # copies of that contract under its own name, so a bare name is ambiguous and
        # `forge inspect` refuses it.
        self.contract_source = str(contract_source) if contract_source else None

    def _qualify(self, contract: str) -> str:
        if self.contract_source and ":" not in contract:
            return f"{self.contract_source}:{contract}"
        return contract

    def _run(self, args: list[str], timeout: int = 600) -> subprocess.CompletedProcess:
        return subprocess.run(
            [self.bin, *args], cwd=self.root, capture_output=True, check=False,
            text=True, timeout=timeout,
        )

    def build(self) -> tuple[bool, list[str]]:
        """Compile the project; (compiled, error messages).

        The exit code is not the answer. `forge build --json` exits 0 on a compile error
        and reports it inside the JSON as `"severity": "error"` (checked against forge
        1.x on a deliberate syntax error, 2026-10-04). Trusting the exit code meant no
        non-compiling patch was ever caught here: each reached `forge test`, which could
        not parse its own output, and was filed as "measurement failed" -- 10 rule-library
        and 102 LLM rounds on the 2026-09 campaign.
        """
        p = self._run(["build", "--json"])
        try:
            report = json.loads(p.stdout)
        except json.JSONDecodeError:
            report = None
        if isinstance(report, dict):
            errors = [e for e in report.get("errors") or []
                      if isinstance(e, dict) and e.get("severity") == "error"]
            if errors:
                return False, [(e.get("formattedMessage") or e.get("message") or "")[:4000]
                               for e in errors]
            if p.returncode == 0:
                return True, []
        elif p.returncode == 0:
            return True, []
        errs = re.findall(r"Error \(\d+\):[^\n]*(?:\n\s+[^\n]*)*", p.stdout + p.stderr)
        return False, errs or [(p.stderr or p.stdout)[-4000:]]

    def test(self) -> ForgeFeedback:
        fb = ForgeFeedback()
        fb.compiled, fb.compile_errors = self.build()
        if not fb.compiled:
            return fb

        argv = ["test", "--json", "--no-match-path", self.HARNESS_GLOB, *fuzz_seed_args()]
        p = self._run(argv)
        combined = p.stdout + p.stderr
        if "No tests found" in combined:
            # A contract supplied without a suite is the normal case for `solsmith
            # optimise`, not an error: the scaffolded project has no author tests by
            # construction. Recording a synthetic failure here rejected every round of
            # every such run, because "no test signal" and "the tests broke" arrived at
            # the caller as the same thing. Correctness for these contracts comes from
            # the differential harness instead, which is a stronger relation anyway.
            return fb
        try:
            results = json.loads(p.stdout)
        except json.JSONDecodeError:
            # Output that is not JSON is forge failing to report, not a test failing. It
            # used to be recorded as a failed pseudo-test `<parse>`, which the caller files
            # as "tests regressed" -- the patch blamed for an infrastructure fault. With
            # four corpus workers on an 8 GB machine a forge process occasionally dies
            # mid-run, and on 2026-09-25 that rejected four correct repairs in one seed's
            # run of the reentrancy class; re-run, all four verified. Retried once, then
            # raised, so the caller files it as a measurement failure.
            p = self._run(argv)
            combined = p.stdout + p.stderr
            try:
                results = json.loads(p.stdout)
            except json.JSONDecodeError:
                raise RuntimeError(
                    f"forge test produced no parseable output twice (exit {p.returncode}): "
                    f"{' '.join(combined.split())[-300:]}") from None

        for payload in results.values():
            for name, r in payload.get("test_results", {}).items():
                fb.tests_total += 1
                if r.get("status") == "Success":
                    fb.tests_passed += 1
                else:
                    fb.failures.append({
                        "test": name,
                        "reason": r.get("reason"),
                        "trace": (r.get("decoded_logs") or [])[:5],
                    })
        return fb

    # Deterministic tests report a single figure; fuzz tests report a distribution.
    #   VaultTest:test_x() (gas: 63173)
    #   VaultTest:testFuzz_y(uint96) (runs: 256, μ: 67235, ~: 66970)
    _SNAP_FIXED = re.compile(r"^(\S+)\s+\(gas:\s*(\d+)\)")
    _SNAP_FUZZ = re.compile(r"^(\S+)\s+\(runs:\s*\d+,\s*μ:\s*(\d+),\s*~:\s*(\d+)\)")

    def served(self) -> dict[str, bool]:
        """Whether each entrypoint served one ordinary call, from the gas probe's
        `testServe_*` tests (see `harness_gen.render_serve_probes`).

        `-vv` is what puts emitted logs into forge's JSON. A run that cannot be read
        returns {} -- no information, so no function is excluded from the gas delta --
        rather than guessing in either direction.
        """
        p = self._run(["test", "--json", "-vv", "--match-test", "testServe_",
                       "--no-match-path", self.HARNESS_GLOB, *fuzz_seed_args()])
        try:
            results = json.loads(p.stdout)
        except json.JSONDecodeError:
            return {}
        out: dict[str, bool] = {}
        for payload in results.values():
            for name, r in payload.get("test_results", {}).items():
                if not name.startswith("testServe_"):
                    continue
                fn = name[len("testServe_"):].split("(")[0]
                logs = [str(x) for x in (r.get("decoded_logs") or [])]
                flag = next((x.split(":")[-1].strip() for x in logs
                             if x.startswith("served")), None)
                if flag in ("0", "1"):
                    out[fn] = flag == "1"
        return out

    def snapshot(self) -> dict[str, int]:
        """Per-test gas from `forge snapshot`. The ground truth behind every ESS value.

        Deliberately not an LLM estimate and not a static heuristic -- GasAgent's own
        results show 11% of contracts get *worse* when suggested edits are trusted
        without measurement.

        Fuzz tests are recorded at their **median**, not their mean. The mean is dragged
        by the tail of expensive branches, and the tail moves between runs as the seed
        changes; comparing two means across a patch measures the sampler as much as the
        patch. The median is what a `--fuzz-seed`-free re-run reproduces -- and since
        2026-09-24 the seed is fixed (`CONFIG.verify.fuzz_seed`), so a re-run
        reproduces the whole distribution.
        """
        # The harness must be excluded here for the same reason as in `test()`, and it
        # is easy to miss: `snapshot` accepts the same filters but applies none by
        # default, so a generated harness left on disk silently adds its own tests to
        # the gas column and every delta is then computed over a different denominator.
        out_file = self.root / ".gas-snapshot"
        proc = self._run(["snapshot", "--snap", str(out_file),
                          "--no-match-path", self.HARNESS_GLOB,
                          *fuzz_seed_args()])
        if not out_file.exists():
            raise RuntimeError(
                f"forge snapshot wrote no file at {out_file}: "
                f"{(proc.stderr or proc.stdout)[-500:]}"
            )

        gas: dict[str, int] = {}
        for line in out_file.read_text().splitlines():
            # The serve calls are a yes/no about the contract, not a gas figure; a refused
            # call is cheap, so letting them into this column would recreate the very
            # saving-by-refusal they exist to catch.
            if ":testServe_" in line:
                continue
            m = self._SNAP_FIXED.match(line)
            if m:
                gas[m.group(1)] = int(m.group(2))
                continue
            m = self._SNAP_FUZZ.match(line)
            if m:
                gas[m.group(1)] = int(m.group(3))
        return gas

    def deploy_gas(self, contract: str) -> int | None:
        """Creation cost from solc's own estimate.

        `None` means the estimate is genuinely unavailable -- solc reports `infinite` for
        constructors whose cost is unbounded, and `null` for artifacts it cannot analyse.
        A *failed* invocation raises instead of returning `None`: the two were previously
        indistinguishable, and since `measure_delta` renders a missing value as
        `deploy=n/a`, a broken toolchain read exactly like a patch that changed nothing.

        Forge answers `inspect` from the build cache, and an **incremental** rebuild
        writes an artifact without solc's `evm.gasEstimates` section -- `inspect` then
        prints a bare `null` for a contract that compiled perfectly well. Only a forced
        full recompile restores the field, so a `null` triggers one and a retry rather
        than being reported as "no estimate". Paying `--force` unconditionally would add
        a full recompile to every measured round; paying it on the miss does not.
        """
        ident = self._qualify(contract)
        val = self._inspect_creation_cost(ident)
        if val is _MISSING:
            self._run(["build", "--force"])
            val = self._inspect_creation_cost(ident)
        return None if val is _MISSING else cast("int | None", val)

    def _inspect_creation_cost(self, contract: str) -> int | None | object:
        """Creation cost, `None` if genuinely unbounded, `_MISSING` if absent."""
        p = self._run(["inspect", contract, "gasEstimates"])
        if p.returncode != 0:
            raise RuntimeError(
                f"forge inspect {contract} failed: {(p.stderr or p.stdout)[-500:]}")
        try:
            data = json.loads(p.stdout)
        except json.JSONDecodeError as exc:
            raise RuntimeError(
                f"forge inspect {contract} returned non-JSON: {p.stdout[:300]}") from exc

        if not isinstance(data, dict):
            return _MISSING                      # solc emitted `null`
        val = (data.get("creation") or {}).get("totalCost")
        if val is None:
            return _MISSING
        if val == "infinite":
            return None                          # unbounded, and that is a real answer
        return int(val)

    def measure(self, contract: str | None = None,
                stop_on_failure: bool = False) -> ForgeFeedback:
        """Run the tests, then measure gas -- unless `stop_on_failure` and a test failed.

        `forge snapshot` re-runs the suite and raises when any test fails, so measuring a
        patch that broke the author's tests raised *here*, before the caller's "tests
        regressed" check could see `fb.failures`. The round was filed as "measurement
        failed", which the corpus runner documents as the toolchain declining to measure
        -- "neither a fault in the patch nor a verdict about it" -- when the patch had in
        fact broken the tests: its constructor reverting in `setUp` is the usual case.
        The LLM arm carried 49 such rejections against the rule library's 10.

        Patched rounds pass `stop_on_failure=True` so a failing suite is reported as what
        it is. The baseline does not, and behaves exactly as before: an original whose
        tests fail still stops the contract, with the same funnel stage.
        """
        source = getattr(self, "contract_source", None)
        if contract and source:
            from . import harness_gen

            harness_gen.refresh_gas_probe(self.root, contract.split(":")[-1],
                                          self.root / source)
        fb = self.test()
        if fb.compiled and not (stop_on_failure and fb.failures):
            fb.gas_per_function = self.snapshot()
            fb.served = self.served()
            if contract:
                fb.deploy_gas = self.deploy_gas(contract)
        return fb
