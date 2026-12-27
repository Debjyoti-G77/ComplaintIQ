"""Aggregate-only distribution and rate monitoring."""

import math
from collections import Counter

import numpy as np

MIN_ROWS = 500
MIN_DAYS = 7
SMOOTHING = 0.5
CONFIDENCE_BINS = tuple(round(i / 10, 1) for i in range(11))


def confidence_bin(value):
    if value is None:
        return "missing"
    if not math.isfinite(value) or not 0 <= value <= 1:
        raise ValueError("Invalid calibrated confidence")
    return f"{min(int(value * 10), 9) / 10:.1f}"


def distribution(reference, current, *, minimum=MIN_ROWS):
    categories = sorted(set(reference) | set(current))
    if any(type(count) is not int or count < 0 for counts in (reference, current) for count in counts.values()):
        raise ValueError("Expected nonnegative integer counts")
    n, m = sum(reference.values()), sum(current.values())
    report = {"reference_n": n, "current_n": m, "reference_counts": reference, "current_counts": current,
              "js_divergence_bits": None, "psi": None, "status": "insufficient"}
    if min(n, m) < minimum:
        return report
    p, q = [[(counts.get(key, 0) + SMOOTHING) / (total + SMOOTHING * len(categories)) for key in categories]
            for total, counts in ((n, reference), (m, current))]
    js = max(0.0, sum((a * math.log2(2 * a / (a + b)) + b * math.log2(2 * b / (a + b))) / 2 for a, b in zip(p, q)))
    psi = sum((b - a) * math.log(b / a) for a, b in zip(p, q))
    status = "warning" if js >= 0.05 or psi >= 0.25 else "watch" if js >= 0.02 or psi >= 0.10 else "ok"
    return report | {"js_divergence_bits": js, "psi": psi, "status": status}


def rate_shift(reference, current, *, effect, increase_only=False, minimum=MIN_ROWS):
    """Compare daily (events, observations) blocks with a seeded block bootstrap."""
    if not 0 < effect <= 1 or any(type(k) is not int or type(n) is not int or not 0 <= k <= n
                                   for data in (reference, current) for k, n in data):
        raise ValueError("Invalid rate comparison")
    report = {"status": "insufficient", "difference": None, "interval_95": None, "minimum_effect": effect}
    totals = []
    for name, data in (("reference", reference), ("current", current)):
        n, k = sum(n for k, n in data), sum(k for k, n in data)
        totals.append((n, len([1 for _, count in data if count])))
        report.update({f"{name}_n": n, f"{name}_days": totals[-1][1], f"{name}_rate": k / n if n else None})
    if any(rows < minimum or days < MIN_DAYS for rows, days in totals):
        return report
    rng = np.random.default_rng(42)

    def bootstrap(data):
        array = np.asarray([(k, n) for k, n in data if n])
        totals = array[rng.integers(len(array), size=(2_000, len(array)))].sum(axis=1)
        return totals[:, 0] / totals[:, 1]

    delta = report["current_rate"] - report["reference_rate"]
    left, right = np.quantile(bootstrap(current) - bootstrap(reference), [0.025, 0.975]).tolist()
    relevant = delta >= effect or (not increase_only and delta <= -effect)
    supported = left > 0 if delta >= 0 else right < 0
    return report | {"difference": delta, "interval_95": [left, right],
                     "status": "warning" if relevant and supported else "watch" if relevant else "ok"}


def operational_alerts(snapshot, *, minimum=30):
    requests = Counter()
    for endpoint in snapshot["requests"].values():
        requests.update(endpoint["statuses"])
    tool_counts = Counter()
    for group in snapshot["tools"].values():
        tool_counts.update(group)
    failures = sum(count for status, count in requests.items() if int(status) >= 500)
    result = {}
    for key, count, total in (("api_5xx", failures, requests.total()),
                              ("tool_failures", tool_counts.total() - tool_counts["ok"], tool_counts.total())):
        rate = count / total if total else None
        result[key] = {"events": count, "observations": total, "rate": rate,
                       "status": "insufficient" if total < minimum else "warning" if rate >= .10 else "ok"}
    return result
