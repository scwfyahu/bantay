"""Small-number statistics: say the count, not a fake percentage."""
from __future__ import annotations

import math


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n <= 0:
        return (0.0, 1.0)
    k = max(0, min(int(k), int(n)))
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def rate_or_refusal(k: int, n: int) -> dict:
    """n<10 refuses; 10<=n<30 counts only; n>=30 may quote a rate with a Wilson interval."""
    k = max(0, min(int(k), int(n)))
    if n < 10:
        return {"quote": "refused", "n": n, "k": k, "percent": None,
                "lo": None, "hi": None,
                "message": "too few cases (n=%d) to quote a rate" % n}
    if n < 30:
        return {"quote": "counts", "n": n, "k": k, "percent": None,
                "lo": None, "hi": None,
                "message": "%d of %d cases; counts only, no percentage" % (k, n)}
    lo, hi = wilson(k, n)
    return {"quote": "rate", "n": n, "k": k, "percent": round(100.0 * k / n, 1),
            "lo": round(lo, 3), "hi": round(hi, 3),
            "message": "%d of %d (%.1f%%, 95%% CI %.1f-%.1f)" % (
                k, n, 100.0 * k / n, 100 * lo, 100 * hi)}
