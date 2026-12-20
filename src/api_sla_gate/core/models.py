"""Data models shared by the collector, evaluators and reporters."""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from .errors import ConfigError

Scope = Literal["overall", "endpoint"]

LATENCY_FIELDS = ("p50_ms", "p90_ms", "p95_ms", "p99_ms", "max_ms", "avg_ms")


@dataclass(frozen=True)
class Sample:
    """One measured call.

    - endpoint: label of the call, e.g. "GET /health"
    - duration_ms: wall-clock duration in milliseconds
    - ok: whether the call counts as successful
    - status_code: HTTP status, if any
    - error: error description for failed calls, if any
    - timestamp: Unix time when the call finished
    - warmup: whether the probe was a warm-up excluded from statistics
    """

    endpoint: str
    duration_ms: float
    ok: bool = True
    status_code: int | None = None
    error: str | None = None
    timestamp: float = field(default_factory=time.time)
    warmup: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SLABudget:
    """Thresholds for one test or endpoint. None means "not checked".

    Latency values are upper bounds in milliseconds. max_error_rate and min_availability
    are fractions between 0 and 1 (0.01 = 1 %).
    """

    p50_ms: float | None = None
    p90_ms: float | None = None
    p95_ms: float | None = None
    p99_ms: float | None = None
    max_ms: float | None = None
    avg_ms: float | None = None
    max_error_rate: float | None = None
    min_availability: float | None = None
    min_samples: int = 1

    def __post_init__(self) -> None:
        for name in LATENCY_FIELDS:
            value = getattr(self, name)
            if value is not None and (not isinstance(value, int | float) or value < 0):
                raise ConfigError(f"{name} must be a non-negative number, got {value!r}")
        for name in ("max_error_rate", "min_availability"):
            value = getattr(self, name)
            if value is not None and not 0 <= value <= 1:
                raise ConfigError(f"{name} must be between 0 and 1, got {value!r}")
        if not isinstance(self.min_samples, int) or self.min_samples < 0:
            raise ConfigError(
                f"min_samples must be a non-negative integer, got {self.min_samples!r}"
            )

    @classmethod
    def from_mapping(cls, values: dict[str, Any]) -> SLABudget:
        known = set(LATENCY_FIELDS) | {"max_error_rate", "min_availability", "min_samples"}
        unknown = set(values) - known
        if unknown:
            raise ConfigError(
                f"Unknown SLA budget option(s): {', '.join(sorted(unknown))}. "
                f"Known: {', '.join(sorted(known))}"
            )
        clean = {k: v for k, v in values.items() if v is not None}
        return cls(**clean)

    def thresholds(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for name in (*LATENCY_FIELDS, "max_error_rate", "min_availability"):
            value = getattr(self, name)
            if value is not None:
                out[name] = float(value)
        return out

    def is_empty(self) -> bool:
        return not self.thresholds()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Stats:
    """Summary statistics of a set of samples. Latencies are in milliseconds."""

    count: int
    errors: int
    error_rate: float
    availability: float
    min_ms: float | None
    avg_ms: float | None
    p50_ms: float | None
    p90_ms: float | None
    p95_ms: float | None
    p99_ms: float | None
    max_ms: float | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Breach:
    """One violated threshold."""

    scope: str
    """"overall" or the endpoint label."""
    metric: str
    """Evaluator id, e.g. "p95_ms"."""
    threshold: float
    actual: float | None
    message: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class EvaluationResult:
    """Outcome of checking one test's samples against its budget."""

    test_id: str
    budget: SLABudget | None
    overall: Stats
    endpoints: dict[str, Stats]
    breaches: list[Breach] = field(default_factory=list)
    enforced: bool = True
    outcome: str | None = None
    """Outcome of the check itself, when the caller tracks one."""

    @property
    def passed(self) -> bool:
        return not self.breaches

    @property
    def verdict(self) -> str:
        if self.budget is None:
            return "measured"
        if not self.enforced:
            return "not enforced"
        return "pass" if self.passed else "fail"

    def to_dict(self) -> dict[str, Any]:
        return {
            "test_id": self.test_id,
            "verdict": self.verdict,
            "outcome": self.outcome,
            "enforced": self.enforced,
            "budget": self.budget.to_dict() if self.budget else None,
            "overall": self.overall.to_dict(),
            "endpoints": {k: v.to_dict() for k, v in self.endpoints.items()},
            "breaches": [b.to_dict() for b in self.breaches],
        }
