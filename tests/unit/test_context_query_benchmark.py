import pytest

from eval.context_query_benchmark import percentile


def test_percentile_uses_nearest_rank_for_latency_samples():
    values = [float(number) for number in range(1, 101)]

    assert percentile(values, 0.50) == 50.0
    assert percentile(values, 0.95) == 95.0


def test_percentile_rejects_empty_samples_and_invalid_quantiles():
    with pytest.raises(ValueError, match="without measurements"):
        percentile([], 0.95)
    with pytest.raises(ValueError, match="between 0 and 1"):
        percentile([1.0], 1.1)
