"""Tariff precision and policy validation without a provider or database."""
from dataclasses import replace

import pytest

from nexaweave_execution.budget import MAX_MONEY, InvalidBudget
from nexaweave_execution.spending import PricePolicy


@pytest.mark.parametrize("role", ["generation", "embedding", "reranking", "vision"])
def test_round_up_once_after_exact_cache_and_item_pricing(role):
    policy = PricePolicy(role, "model-X", "test", "2026-12-20", 250_000, 500_000,
                         cached_per_million=125_000, per_item=2)
    assert policy.maximum(4, 2, 3) == 8
    assert policy.maximum(5, 2, 3) == 9
    assert policy.cost(5, 2, 3, cached_tokens=2) == 8
    expensive_cache = replace(policy, cached_per_million=1_000_000)
    assert expensive_cache.maximum(4, 2) == 7
    assert expensive_cache.fingerprint != policy.fingerprint
    assert replace(policy, revision="rev2").fingerprint != policy.fingerprint


def test_price_uses_no_float_or_integer_wraparound():
    policy = PricePolicy("generation", "test", "test", "v1", 1_000_000, 1)
    assert policy.maximum(MAX_MONEY, 0) == MAX_MONEY
    with pytest.raises(InvalidBudget):
        policy.maximum(MAX_MONEY, 1)
    with pytest.raises(InvalidBudget):
        policy.maximum(0, 0)
    with pytest.raises(InvalidBudget):
        policy.cost(1, 1, cached_tokens=2)


@pytest.mark.parametrize("bad", [None, -1, 1.0, "1", True, 2**63])
def test_no_missing_negative_implicit_or_out_of_range_limits(bad):
    policy = PricePolicy("generation", "test", "test", "v1", 1, 1)
    for field in ("input_per_million", "output_per_million", "per_item"):
        with pytest.raises(InvalidBudget):
            replace(policy, **{field: bad})
    for field in ("input_tokens", "output_tokens", "items"):
        with pytest.raises(InvalidBudget):
            policy.maximum(**{**dict(input_tokens=1, output_tokens=1, items=1), field: bad})


def test_no_free_unknown_or_unlabelled_tariff():
    policy = PricePolicy("embedding", "test", "local", "v1", 0, 0, free=True)
    assert policy.maximum(8, 0) == 0
    for change in (dict(free=False), dict(per_item=1), dict(model=""), dict(revision=None),
                   dict(provider="https://example/?token=x"), dict(role="unknown")):
        with pytest.raises(InvalidBudget):
            replace(policy, **change)
    with pytest.raises(InvalidBudget):
        policy.maximum(8, 0, 0)
