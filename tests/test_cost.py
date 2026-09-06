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
