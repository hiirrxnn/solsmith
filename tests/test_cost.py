"""RQ6 cost accounting: an unpriced run must not report that repairs are free.

`ContractResult.usd_cost` was declared, averaged into `Metrics.mean_usd`, printed in
every row of the Pareto sweep -- and never assigned. So the cost of a repair read `0.0`
at every alpha. These tests pin the distinction the fix turns on: *free* and *unknown*
are different answers, and only one of them is a number.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solsmith.eval.cost import DEFAULT_PRICES, PRICES_ENV, price_for, usd_cost
from solsmith.eval.metrics import ContractResult, aggregate


def test_an_unpriced_model_costs_an_unknown_amount_not_zero():
    assert usd_cost("some-model-nobody-priced", 10_000, 1_000) is None


def test_spending_no_tokens_costs_zero_even_when_unpriced():
    """The deterministic arm makes no API calls. That is measured, not missing."""
    assert usd_cost("some-model-nobody-priced", 0, 0) == 0.0
    assert usd_cost("", 0, 0) == 0.0


def test_prompt_and_completion_are_priced_separately():
    """A blended rate would be wrong in the direction that matters.

    Completion tokens cost roughly 4x prompt tokens, and a patch prompt is mostly input
    while a refusal is mostly output -- so the two cannot share a rate.
    """
    p = price_for("deepseek-chat")
    assert p is not None
    assert p.completion_per_m > p.prompt_per_m
    assert usd_cost("deepseek-chat", 1_000_000, 0) != usd_cost("deepseek-chat", 0, 1_000_000)


def test_a_versioned_model_id_matches_its_family():
    """`gemini-flash-lite-latest` is what the corpus runs actually used."""
    p = price_for("gemini-flash-lite-latest")
    assert p is not None
    assert p.prompt_per_m == DEFAULT_PRICES["gemini-flash-lite"]["prompt"]


def test_the_longest_matching_key_wins():
    """`gemini-2.0-flash` must not be priced by a shorter, cheaper `gemini-flash` entry."""
    a = price_for("gemini-2.0-flash-001")
    b = price_for("gemini-flash-lite-preview")
    assert a is not None and b is not None
    assert a.prompt_per_m != b.prompt_per_m


def test_prices_can_be_overridden_without_editing_source(tmp_path, monkeypatch):
    """A price table baked into source is a number that rots silently."""
    f = tmp_path / "prices.json"
    f.write_text(json.dumps({"deepseek-chat": {"prompt": 99.0, "completion": 99.0}}))
    monkeypatch.setenv(PRICES_ENV, str(f))
    assert usd_cost("deepseek-chat", 1_000_000, 0) == pytest.approx(99.0)


def test_a_malformed_price_file_raises_rather_than_falling_back(tmp_path, monkeypatch):
    """Silently using the defaults would report a cost from prices nobody chose."""
    f = tmp_path / "prices.json"
    f.write_text("{not json")
    monkeypatch.setenv(PRICES_ENV, str(f))
    with pytest.raises(ValueError, match="model prices"):
        usd_cost("deepseek-chat", 100, 100)


# ------------------------------------------------------------------ aggregation

def test_one_unpriced_contract_makes_the_mean_unknown():
    """Averaging the priced subset would report part of a run as all of it."""
    priced = ContractResult(name="a", usd_cost=0.10)
    unpriced = ContractResult(name="b", usd_cost=None)
    assert aggregate([priced, priced]).mean_usd == pytest.approx(0.10)
    assert aggregate([priced, unpriced]).mean_usd is None


def test_a_fully_priced_run_reports_a_mean():
    rs = [ContractResult(name="a", usd_cost=0.02), ContractResult(name="b", usd_cost=0.04)]
    assert aggregate(rs).mean_usd == pytest.approx(0.03)


def test_default_cost_is_unknown_not_zero():
    """The default that caused the bug, asserted so it cannot come back."""
    assert ContractResult(name="a").usd_cost is None
    assert aggregate([ContractResult(name="a")]).mean_usd is None


def test_the_shipped_price_file_is_usable(tmp_path, monkeypatch):
    """`.model-prices.json` documents itself with a `_comment`, which is not a model."""
    shipped = Path(__file__).resolve().parents[1] / ".model-prices.json"
    if not shipped.exists():
        pytest.skip("no shipped price table in this checkout")
    monkeypatch.setenv(PRICES_ENV, str(shipped))
    assert price_for("deepseek-chat") is not None
    # Matching is by substring, so an unskipped `_comment` key would match the literal
    # string "_comment" and then blow up reading `entry["prompt"]` off a string.
    assert price_for("_comment") is None


# ------------------------------------------------------------------ empty denominators

def test_a_rate_over_zero_rounds_is_unknown_not_zero():
    """`sepr = 0.0` reads as the strict-equivalence relation never once holding.

    On the bench sweep that is exactly what it printed, and the truth was that no
    pure-optimization round had been attempted. Same defect as `usd_cost`, in the metric
    that names the thesis's core claim.
    """
    m = aggregate([ContractResult(name="a", compiled=True)])
    assert m.sepr is None
    assert m.cepr is None
    assert m.orr is None
    assert m.err is None


def test_a_rate_over_real_rounds_is_a_number():
    ok = ContractResult(name="b", compiled=True, equivalence_mode="STRICT",
                        equivalence_verified=True)
    bad = ContractResult(name="c", compiled=True, equivalence_mode="STRICT",
                         equivalence_verified=False)
    assert aggregate([ok, bad]).sepr == pytest.approx(0.5)


def test_an_unverified_contract_is_not_counted_as_a_failed_strict_check():
    """`equivalence_mode` defaulted to "STRICT", so a contract whose rounds were all
    rejected joined SEPR's denominator and dragged it down without ever running one."""
    rejected = ContractResult(name="d", compiled=True)          # no mode established
    ok = ContractResult(name="e", compiled=True, equivalence_mode="STRICT",
                        equivalence_verified=True)
    assert aggregate([rejected, ok]).sepr == pytest.approx(1.0)


# --------------------------------------------- unmeasured gas is not a measured zero

def test_a_sweep_that_measured_no_gas_reports_none_not_zero():
    """`+0.0000%` is how a run that measured plenty and found no change prints.

    A sweep where no contract produced a gas ratio at all printed the same thing, so the
    RQ5 frontier could read as flat when it was empty -- and flatness is the finding that
    table exists to report. Same distinction `orr`, `sepr` and `mean_usd` already make.
    """
    m = aggregate([ContractResult(name="a", compiled=True)])
    assert m.mean_runtime_ratio is None
    assert m.mean_deploy_ratio is None


def test_a_measured_zero_still_reads_as_zero():
    """The control: `None` must mean unmeasured, not 'no change'."""
    m = aggregate([ContractResult(name="a", compiled=True,
                                  deploy_gas_before=100, deploy_gas_after=100,
                                  runtime_gas_before=100, runtime_gas_after=100)])
    assert m.mean_runtime_ratio == pytest.approx(0.0)
    assert m.mean_deploy_ratio == pytest.approx(0.0)


def test_the_pareto_renderer_says_n_a_rather_than_raising():
    import sys
    from pathlib import Path as _P

    sys.path.insert(0, str(_P(__file__).resolve().parents[1] / "scripts"))
    from pareto_table import signed

    assert signed(None) == "n/a"
    assert signed(0.0) == "+0.0000%"
    assert signed(-0.001403) == "-0.1403%"
