"""Loading and validating YAML/JSON gate configs, with environment interpolation."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .errors import ConfigError
from .models import SLABudget

METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")

_ENV_RE = re.compile(
    r"\$\{(?P<braced>[A-Za-z_][A-Za-z0-9_]*)(?::-(?P<default>[^}]*))?\}"
    r"|(?<!\$)\$(?P<bare>[A-Za-z_][A-Za-z0-9_]*)"
    r"|\$\$"
)


class Secrets:
    """Values taken from environment variables, redacted from every report and log line.

    Values shorter than 4 characters are not redacted, because they would also match
    ordinary words and numbers throughout the output.
    """

    def __init__(self) -> None:
        self._values: set[str] = set()

    def add(self, value: str) -> None:
        # Very short values would match ordinary text everywhere, so they are not redacted.
        if len(value) >= 4:
            self._values.add(value)

    def redact(self, text: str) -> str:
        for value in sorted(self._values, key=len, reverse=True):
            text = text.replace(value, "***")
        return text

    def __len__(self) -> int:
        return len(self._values)


def interpolate(text: str, env: Mapping[str, str], secrets: Secrets, where: str) -> str:
    """Replace ${VAR}, ${VAR:-default} and $VAR with environment values.

    Every substituted value is registered as a secret so it never appears in output.
    A missing variable without a default is a config error. Write $$ for a literal $.
    """

    def replace(match: re.Match[str]) -> str:
        if match.group(0) == "$" * 2:
            return "$"
        name = match.group("braced") or match.group("bare")
        if name in env:
            value = env[name]
            secrets.add(value)
            return value
        default = match.group("default")
        if match.group("braced") and default is not None:
            return default
        raise ConfigError(f"{where}: environment variable {name} is not set")

    return _ENV_RE.sub(replace, text)


def _interpolate_tree(node: Any, env: Mapping[str, str], secrets: Secrets, where: str) -> Any:
    if isinstance(node, str):
        return interpolate(node, env, secrets, where)
    if isinstance(node, list):
        return [_interpolate_tree(item, env, secrets, where) for item in node]
    if isinstance(node, dict):
        return {k: _interpolate_tree(v, env, secrets, where) for k, v in node.items()}
    return node


@dataclass
class AssertionSpec:
    """Functional assertions for one check. extra holds custom registered assertions."""

    status: Any = None
    headers: dict[str, Any] = field(default_factory=dict)
    json_path: list[dict[str, Any]] = field(default_factory=list)
    json_schema: dict[str, Any] | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def is_empty(self) -> bool:
        return (
            self.status is None
            and not self.headers
            and not self.json_path
            and self.json_schema is None
            and not self.extra
        )


@dataclass
class Check:
    name: str
    method: str
    url: str
    """Full URL after joining base_url and path. May contain interpolated secrets."""
    display_url: str
    """URL shown in reports, with secrets redacted."""
    headers: dict[str, str]
    body: bytes | None
    probes: int
    concurrency: int
    timeout_ms: float
    assertions: AssertionSpec
    budget: SLABudget | None
    warmup: int = 0
    """Leading probes executed for warm-up but excluded from statistics/assertions."""


@dataclass
class GateConfig:
    base_url: str | None
    checks: list[Check]
    secrets: Secrets
    source: str


def _mapping(value: Any, where: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"{where} must be a mapping")
    return {str(k): v for k, v in value.items()}


def _positive_number(value: Any, where: str, *, integer: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ConfigError(f"{where} must be a number, got {value!r}")
    if integer and not isinstance(value, int):
        raise ConfigError(f"{where} must be an integer, got {value!r}")
    if value <= 0:
        raise ConfigError(f"{where} must be greater than 0, got {value!r}")
    return float(value)


def _non_negative_int(value: Any, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ConfigError(f"{where} must be a non-negative integer, got {value!r}")
    return value


def _budget(default: dict[str, Any], override: Any, where: str) -> SLABudget | None:
    merged = dict(default)
    if override is not None:
        if override is False:
            return None
        merged.update(_mapping(override, f"{where}.sla"))
    if not merged:
        return None
    try:
        return SLABudget.from_mapping(merged)
    except ConfigError as exc:
        raise ConfigError(f"{where}.sla: {exc}") from None


def _assertions(value: Any, where: str) -> AssertionSpec:
    data = _mapping(value, f"{where}.assert")
    spec = AssertionSpec()
    for key, item in data.items():
        if key == "status":
            spec.status = item
        elif key == "headers":
            spec.headers = _mapping(item, f"{where}.assert.headers")
        elif key == "json_path":
            if isinstance(item, dict):
                item = [item]
            if not isinstance(item, list) or not all(isinstance(x, dict) for x in item):
                raise ConfigError(f"{where}.assert.json_path must be a list of mappings")
            spec.json_path = [dict(x) for x in item]
        elif key == "json_schema":
            spec.json_schema = _mapping(item, f"{where}.assert.json_schema")
        else:
            spec.extra[key] = item
    return spec


def _join_url(base_url: str | None, path: str | None, url: str | None, where: str) -> str:
    if url and path:
        raise ConfigError(f"{where}: use either path or url, not both")
    if url:
        if not url.startswith(("http://", "https://")):
            raise ConfigError(f"{where}: url must start with http:// or https://")
        return url
    if path is None:
        raise ConfigError(f"{where}: path or url is required")
    if path.startswith(("http://", "https://")):
        return path
    if not base_url:
        raise ConfigError(f"{where}: path {path!r} needs a base_url (config or --base-url)")
    return base_url.rstrip("/") + "/" + path.lstrip("/")


def load_config_data(path: str | Path) -> dict[str, Any]:
    """Read a YAML or JSON config file into a dict."""
    file = Path(path)
    if not file.is_file():
        raise ConfigError(f"Config file not found: {file}")
    text = file.read_text(encoding="utf-8")
    try:
        data = json.loads(text) if file.suffix.lower() == ".json" else yaml.safe_load(text)
    except (yaml.YAMLError, json.JSONDecodeError) as exc:
        raise ConfigError(f"Cannot parse {file}: {exc}") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{file}: the config must be a mapping at the top level")
    return {str(k): v for k, v in data.items()}


TOP_LEVEL_KEYS = {
    "base_url",
    "headers",
    "timeout_ms",
    "probes",
    "warmup",
    "concurrency",
    "sla",
    "checks",
    "endpoints",
}
CHECK_KEYS = {
    "name",
    "method",
    "path",
    "url",
    "headers",
    "body",
    "json",
    "probes",
    "warmup",
    "concurrency",
    "timeout_ms",
    "assert",
    "sla",
}


def parse_config(
    data: dict[str, Any],
    *,
    base_url: str | None = None,
    env: Mapping[str, str] | None = None,
    source: str = "<config>",
) -> GateConfig:
    """Validate a config mapping and build the checks to run."""
    env = os.environ if env is None else env
    secrets = Secrets()
    unknown = set(data) - TOP_LEVEL_KEYS
    if unknown:
        raise ConfigError(
            f"{source}: unknown top-level key(s): {', '.join(sorted(unknown))}. "
            f"Known: {', '.join(sorted(TOP_LEVEL_KEYS))}"
        )
    data = _interpolate_tree(data, env, secrets, source)
    if base_url is not None:
        data["base_url"] = interpolate(base_url, env, secrets, "--base-url")

    top_base = data.get("base_url")
    if top_base is not None and not isinstance(top_base, str):
        raise ConfigError(f"{source}: base_url must be a string")
    if top_base and not top_base.startswith(("http://", "https://")):
        raise ConfigError(f"{source}: base_url must start with http:// or https://")

    top_headers = {k: str(v) for k, v in _mapping(data.get("headers"), "headers").items()}
    top_timeout = _positive_number(data.get("timeout_ms", 10000), "timeout_ms")
    top_probes = int(_positive_number(data.get("probes", 1), "probes", integer=True))
    top_warmup = _non_negative_int(data.get("warmup", 0), "warmup")
    top_conc = int(_positive_number(data.get("concurrency", 1), "concurrency", integer=True))
    top_sla = _mapping(data.get("sla"), "sla")

    if "checks" in data and "endpoints" in data:
        raise ConfigError(f"{source}: use either checks or endpoints, not both")
    raw_checks = data.get("checks", data.get("endpoints"))
    if not isinstance(raw_checks, list) or not raw_checks:
        raise ConfigError(f"{source}: checks must be a non-empty list")

    checks: list[Check] = []
    names: set[str] = set()
    for index, raw in enumerate(raw_checks):
        where = f"checks[{index}]"
        if not isinstance(raw, dict):
            raise ConfigError(f"{where} must be a mapping")
        item = {str(k): v for k, v in raw.items()}
        unknown = set(item) - CHECK_KEYS
        if unknown:
            raise ConfigError(
                f"{where}: unknown key(s): {', '.join(sorted(unknown))}. "
                f"Known: {', '.join(sorted(CHECK_KEYS))}"
            )
        method = str(item.get("method", "GET")).upper()
        if method not in METHODS:
            raise ConfigError(f"{where}: unsupported method {method!r}")
        path = item.get("path")
        url = item.get("url")
        for label, value in (("path", path), ("url", url)):
            if value is not None and not isinstance(value, str):
                raise ConfigError(f"{where}: {label} must be a string")
        full_url = _join_url(top_base, path, url, where)
        name = str(item.get("name") or f"{method} {path or url}")
        if name in names:
            raise ConfigError(f"{where}: duplicate check name {name!r}")
        names.add(name)
        where = f"check {name!r}"

        headers = dict(top_headers)
        headers.update({k: str(v) for k, v in _mapping(item.get("headers"), where).items()})

        if "body" in item and "json" in item:
            raise ConfigError(f"{where}: use either body or json, not both")
        body: bytes | None = None
        if "json" in item:
            body = json.dumps(item["json"]).encode("utf-8")
            if not any(k.lower() == "content-type" for k in headers):
                headers["Content-Type"] = "application/json"
        elif "body" in item:
            raw_body = item["body"]
            body = (
                raw_body.encode("utf-8")
                if isinstance(raw_body, str)
                else json.dumps(raw_body).encode("utf-8")
            )

        probes = int(
            _positive_number(item.get("probes", top_probes), f"{where}.probes", integer=True)
        )
        conc = int(
            _positive_number(
                item.get("concurrency", top_conc), f"{where}.concurrency", integer=True
            )
        )
        timeout = _positive_number(item.get("timeout_ms", top_timeout), f"{where}.timeout_ms")
        warmup = _non_negative_int(item.get("warmup", top_warmup), f"{where}.warmup")
        if warmup >= probes:
            raise ConfigError(
                f"{where}.warmup must be smaller than probes ({probes}), got {warmup}"
            )
        checks.append(
            Check(
                name=name,
                method=method,
                url=full_url,
                display_url=secrets.redact(full_url),
                headers=headers,
                body=body,
                probes=probes,
                concurrency=min(conc, probes),
                timeout_ms=timeout,
                assertions=_assertions(item.get("assert"), where),
                budget=_budget(top_sla, item.get("sla"), where),
                warmup=warmup,
            )
        )
    return GateConfig(base_url=top_base, checks=checks, secrets=secrets, source=source)


def load_config(
    path: str | Path,
    *,
    base_url: str | None = None,
    env: Mapping[str, str] | None = None,
) -> GateConfig:
    return parse_config(load_config_data(path), base_url=base_url, env=env, source=str(path))
