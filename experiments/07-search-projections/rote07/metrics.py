"""Ranking metrics over binary relevance, and distribution summaries.

recall@k is normalized by min(|relevant|, k), so a query with more relevant
groups than k can still reach 1.0. MRR is 1/rank of the first relevant group
within the returned list (0 when none is returned). nDCG@k uses binary gains
and the ideal ranking of min(|relevant|, k) relevant groups.
"""

import math
import statistics


def ranking(ranked, relevant, ks=(1, 10, 100)):
    rel = set(relevant)
    out = {}
    first = next((i for i, g in enumerate(ranked) if g in rel), None)
    out["mrr"] = 0.0 if first is None else 1.0 / (first + 1)
    for k in ks:
        top = ranked[:k]
        denom = min(len(rel), k)
        out[f"recall@{k}"] = (sum(1 for g in top if g in rel) / denom) if denom else 0.0
    dcg = sum(1.0 / math.log2(i + 2) for i, g in enumerate(ranked[:10]) if g in rel)
    idcg = sum(1.0 / math.log2(i + 2) for i in range(min(len(rel), 10)))
    out["ndcg@10"] = dcg / idcg if idcg else 0.0
    return out


def mean(values):
    return statistics.fmean(values) if values else None


def pct(values, q):
    if not values:
        return None
    v = sorted(values)
    return v[min(len(v), max(1, math.ceil(q * len(v)))) - 1]


def dist(values):
    if not values:
        return {"n": 0}
    return {"n": len(values), "p50": pct(values, 0.5), "p95": pct(values, 0.95),
            "p99": pct(values, 0.99), "max": max(values), "mean": statistics.fmean(values)}
