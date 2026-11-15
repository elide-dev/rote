"""Nearest-rank percentiles and distributions."""

import math
import statistics


def pct(values, q):
    if not values:
        return None
    v = sorted(values)
    return v[min(len(v), max(1, math.ceil(q * len(v)))) - 1]


def dist(values):
    if not values:
        return {"n": 0}
    return {"n": len(values), "p50": pct(values, 0.5), "p95": pct(values, 0.95),
            "max": max(values), "mean": statistics.fmean(values)}
