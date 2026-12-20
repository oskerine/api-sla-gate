"""Evaluation engine: turn samples + budget into an EvaluationResult."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from .evaluators import Evaluator, evaluators
from .models import Breach, EvaluationResult, Sample, SLABudget, Stats
from .stats import compute_stats, group_by_endpoint


def check_stats(
    stats: Stats,
    budget: SLABudget,
    scope: str,
    rules: Iterable[Evaluator] | None = None,
) -> list[Breach]:
    """Run every evaluator on one set of stats."""
    breaches: list[Breach] = []
    for rule in rules if rules is not None else evaluators:
        message = rule.check(stats, budget)
        if message:
            threshold = getattr(budget, rule.id, None)
            actual = getattr(stats, rule.id, None)
            breaches.append(
                Breach(
                    scope=scope,
                    metric=rule.id,
                    threshold=float(threshold) if isinstance(threshold, int | float) else 0.0,
                    actual=float(actual) if isinstance(actual, int | float) else None,
                    message=message,
                )
            )
    return breaches


def evaluate(
    test_id: str,
    samples: Sequence[Sample],
    budget: SLABudget | None,
    *,
    per_endpoint: bool = True,
    enforced: bool = True,
    outcome: str | None = None,
) -> EvaluationResult:
    """Check samples against a budget, overall and (by default) for each endpoint label.

    Per-endpoint checks run only when the test measured more than one endpoint label;
    min_samples is checked for the test as a whole only. Samples marked warmup
    (warm-up probes) are excluded from every statistic and breach check.
    """
    samples = [s for s in samples if not s.warmup]
    overall = compute_stats(samples)
    groups = group_by_endpoint(samples)
    endpoints = {name: compute_stats(items) for name, items in groups.items()}
    result = EvaluationResult(
        test_id=test_id,
        budget=budget,
        overall=overall,
        endpoints=endpoints,
        enforced=enforced,
        outcome=outcome,
    )
    if budget is None:
        return result
    result.breaches.extend(check_stats(overall, budget, "overall"))
    if per_endpoint and len(groups) > 1:
        for name, stats in endpoints.items():
            result.breaches.extend(
                b for b in check_stats(stats, budget, name) if b.metric != "min_samples"
            )
    return result


def format_ms(value: float | None) -> str:
    return "-" if value is None else f"{value:.1f}"


def format_breaches(result: EvaluationResult, samples: Sequence[Sample] = ()) -> str:
    """Human-readable failure message with a per-endpoint breakdown."""
    lines = [f"SLA budget breached in {result.test_id}:"]
    for b in result.breaches:
        lines.append(f"  [{b.scope}] {b.message}")
    lines.append("")
    lines.append("Measured:")
    rows = [("overall", result.overall)]
    if len(result.endpoints) > 1 or "overall" not in result.endpoints:
        rows.extend(result.endpoints.items())
    lines.append(format_table(rows))
    failed = [s for s in samples if not s.ok and not s.warmup]
    if failed:
        lines.append("")
        lines.append(
            "Failed calls: "
            + "; ".join(
                f"{s.endpoint} -> "
                + (f"HTTP {s.status_code}" if s.status_code is not None else (s.error or "error"))
                for s in failed[:5]
            )
            + (f" (+{len(failed) - 5} more)" if len(failed) > 5 else "")
        )
    lines.append("")
    lines.append(
        "Hint: relax the budget in the config, investigate the slow or failing endpoint, "
        "or run with --sla-disable to record without enforcing."
    )
    return "\n".join(lines)


TABLE_HEADER = ("scope", "n", "err", "min", "avg", "p50", "p95", "p99", "max")


def format_table(rows: Sequence[tuple[str, Stats]], indent: str = "  ") -> str:
    """Fixed-width table of stats (latencies in ms)."""
    body = [
        (
            name,
            str(s.count),
            str(s.errors),
            format_ms(s.min_ms),
            format_ms(s.avg_ms),
            format_ms(s.p50_ms),
            format_ms(s.p95_ms),
            format_ms(s.p99_ms),
            format_ms(s.max_ms),
        )
        for name, s in rows
    ]
    widths = [
        max(len(TABLE_HEADER[i]), *(len(r[i]) for r in body)) if body else len(TABLE_HEADER[i])
        for i in range(len(TABLE_HEADER))
    ]
    widths[0] = min(max(widths[0], 8), 60)

    def line(cells: Sequence[str]) -> str:
        return (
            indent
            + "  ".join(
                (c[:w].ljust(w) if i == 0 else c.rjust(w))
                for i, (c, w) in enumerate(zip(cells, widths, strict=True))
            ).rstrip()
        )

    out = [line(TABLE_HEADER), indent + "  ".join("-" * w for w in widths)]
    out.extend(line(r) for r in body)
    return "\n".join(out)
