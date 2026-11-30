from bantay.stats import rate_or_refusal, wilson


def test_wilson_bounds_and_n0():
    lo, hi = wilson(0, 10)
    assert 0.0 <= lo <= hi <= 1.0
    lo, hi = wilson(10, 10)
    assert lo < 1.0 and hi == 1.0
    assert wilson(0, 0) == (0.0, 1.0)


def test_wilson_centres_on_proportion():
    lo, hi = wilson(5, 10)
    assert lo < 0.5 < hi


def test_refusal_bands():
    assert rate_or_refusal(2, 7)["quote"] == "refused"
    assert rate_or_refusal(2, 7)["percent"] is None
    assert rate_or_refusal(4, 19)["quote"] == "counts"
    assert rate_or_refusal(4, 19)["percent"] is None
    out = rate_or_refusal(6, 42)
    assert out["quote"] == "rate"
    assert 14.0 <= out["percent"] <= 15.0
    assert out["lo"] < out["percent"] / 100 < out["hi"]


def test_clamps_impossible_counts():
    out = rate_or_refusal(99, 10)
    assert out["k"] == 10
    assert out["quote"] == "counts"
