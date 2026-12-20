# api-sla-gate

Declarative API smoke, contract and SLA gates for CI. Describe your endpoints in a YAML or JSON file, and `api-sla-gate` probes each one, checks status codes, headers, JSON paths and JSON Schema, measures latency percentiles and error rates against SLA budgets, and writes terminal, JSON and Markdown reports. Use it as a GitHub Action or as a command-line tool.

It is the CI companion of [pytest-sla](https://github.com/oskerine/pytest-sla) and uses the same sample, budget, statistics and breach model and the same nearest-rank percentiles.

## Features

- YAML or JSON config with defaults for `base_url`, `headers`, `timeout_ms`, `probes`, `concurrency` and `sla`
- `${ENV_VAR}` and `${ENV_VAR:-default}` interpolation; values taken from the environment are redacted from all output
- Functional assertions: `status` (exact, list, `2xx`, `200-299`), response `headers` (`contains`, `equals`, `regex`, `exists`), `json_path` rules (`exists`, `equals`, `not_equals`, `contains`, `gt`, `gte`, `lt`, `lte`, `type`, `regex`), and a built-in `json_schema` subset (`type`, `required`, `properties`, `items`, `enum`, `minimum`, `maximum`, `minLength`, `maxLength`, `pattern`)
- SLA budgets per check: `p50_ms`, `p90_ms`, `p95_ms`, `p99_ms`, `max_ms`, `avg_ms`, `max_error_rate`, `min_availability`
- Markdown job summary, sticky pull request comment (one comment, updated on every run), step outputs
- Extensible registries for assertions, SLA evaluators and reporters
- Runtime dependency: only PyYAML. HTTP requests and GitHub API calls use the standard library.

## GitHub Actions

```yaml
name: API gate
on:
  pull_request:
  push:
    branches: [main]

permissions:
  contents: read
  pull-requests: write   # only needed for pr-comment

jobs:
  api-sla:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: oskerine/api-sla-gate@v0.1.0
        with:
          config: sla-gate.yml
          pr-comment: "true"
        env:
          API_TOKEN: ${{ secrets.API_TOKEN }}
```

The action is composite: it sets up Python, installs the package bundled with the action, and runs the CLI. No Docker build.

### Inputs

| Input | Default | Description |
| --- | --- | --- |
| `config` | `sla-gate.yml` | Path to the YAML or JSON config |
| `base-url` | `""` | Override `base_url` from the config |
| `report-json` | `api-sla-gate-report.json` | JSON report path |
| `report-md` | `api-sla-gate-report.md` | Markdown report path |
| `step-summary` | `"true"` | Append the Markdown summary to the job summary |
| `pr-comment` | `"false"` | Create or update one summary comment on the pull request |
| `github-token` | `${{ github.token }}` | Token for the pull request comment |
| `python-version` | `"3.12"` | Python used to run the gate |
| `version` | `""` | Install this version from PyPI instead of the bundled package |
| `fail-on-error` | `"true"` | Fail the step when a check fails; set `"false"` to only read the outputs |

### Outputs

| Output | Description |
| --- | --- |
| `passed` | `'true'` when every check passed, otherwise `'false'` |
| `total-checks` | Number of checks that ran |
| `failed-checks` | Number of checks that failed |
| `report-json` | Path to the JSON report |
| `report-md` | Path to the Markdown report |

## Config file

```yaml
base_url: ${API_BASE_URL:-https://staging.example.com}
headers:
  Authorization: Bearer ${API_TOKEN}
timeout_ms: 5000
probes: 10
sla:
  p95_ms: 800
  max_error_rate: 0.01

checks:
  - name: health
    path: /health
    probes: 20
    assert:
      status: 200
      json_path:
        - path: status
          equals: ok
    sla:
      p95_ms: 300

  - name: list products
    path: /api/products
    assert:
      status: 2xx
      headers:
        content-type: application/json
      json_schema:
        type: object
        required: [items]
        properties:
          items:
            type: array
            items:
              type: object
              required: [id]
              properties:
                id: { type: integer }
```

See [examples/sla-gate.yml](examples/sla-gate.yml) for a longer example.

### Top-level keys

| Key | Default | Description |
| --- | --- | --- |
| `base_url` | none | Prefix for relative `path` values |
| `headers` | `{}` | Headers sent with every request |
| `timeout_ms` | `10000` | Timeout per request |
| `probes` | `1` | Requests per check |
| `warmup` | `0` | Leading probes per check excluded from statistics and assertions |
| `concurrency` | `1` | Parallel requests per check |
| `sla` | none | Default budget, merged with each check's `sla` |
| `checks` (or `endpoints`) | required | List of checks |

### Check keys

| Key | Description |
| --- | --- |
| `name` | Label in reports (default: method and path) |
| `method` | `GET` (default), `POST`, `PUT`, `PATCH`, `DELETE`, `HEAD`, `OPTIONS` |
| `path` or `url` | Relative path joined with `base_url`, or a full URL |
| `headers` | Extra headers, override top-level headers with the same name |
| `json` / `body` | JSON request body (sets `Content-Type: application/json`) or a raw body |
| `probes`, `concurrency`, `timeout_ms` | Override the defaults |
| `warmup` | Override the top-level warm-up count; defaults to the top-level `warmup` |
| `assert` | Functional assertions |
| `sla` | Budget for this check; `sla: false` disables the default budget |

With `warmup: N`, the first N probes of a check (in scheduling order) are executed and kept in the
JSON `samples` list with `"warmup": true`, but are excluded from every statistic: percentiles,
averages, error rate, availability, `min_samples`, assertion failures and the failed-calls list.
This is useful for cold-start requests. `warmup` must be a non-negative integer smaller than
`probes`; when `concurrency` is greater than 1, warm-up probes may run in parallel with measured
ones.

### How results are decided

- A probe is an **error** for SLA purposes when the request fails (timeout, connection error) or its status is an error. If the check asserts a status, a status that satisfies the assertion is not an error, even a 4xx such as an asserted 404. Otherwise any status of 400 or higher is an error.
- A check **fails** when any probe fails a functional assertion, when a response has status 400 or higher and no `status` assertion is given, when a request gets no response, or when its SLA budget is breached.
- Percentiles use the **nearest-rank** method: for n sorted durations and percentile p, the result is the value at rank ceil(p / 100 * n). With few probes, high percentiles are close to the maximum.
- Redirects are not followed.
- `max_error_rate` and `min_availability` are fractions between 0 and 1.

### Secrets

`${VAR}` in the config is replaced with the environment variable. Every value that came from the environment is treated as a secret and replaced with `***` in terminal output, report files, the job summary and the pull request comment. Prefer passing tokens through headers rather than URLs.

## CLI

```bash
pip install api-sla-gate
api-sla-gate run sla-gate.yml
api-sla-gate run sla-gate.yml --base-url http://localhost:8000 \
  --report-json reports/sla.json --report-md reports/sla.md
```

| Option | Description |
| --- | --- |
| `--base-url URL` | Override `base_url` |
| `--report-json PATH` | JSON report path (default `api-sla-gate-report.json`, empty to skip) |
| `--report-md PATH` | Markdown report path (default `api-sla-gate-report.md`, empty to skip) |
| `--step-summary [auto\|true\|false]` | Write to `$GITHUB_STEP_SUMMARY` (default `auto`: when the variable is set) |
| `--pr-comment [true\|false]` | Upsert the pull request comment using `GITHUB_TOKEN`, `GITHUB_REPOSITORY` and the event payload |
| `--quiet` | Do not print the terminal report |

Exit codes: `0` all checks passed, `1` assertion or SLA breach, `2` config or usage error.

## Pull request comment

With `pr-comment: "true"`, the gate posts one comment marked with `<!-- api-sla-gate -->` and updates that same comment on later runs, so pushes do not add new comments. The workflow needs `pull-requests: write`. Outside pull request runs the comment is skipped.

```markdown
## API SLA gate: failed

2 check(s), 1 passed, 1 failed: gate failed.

| Check | Result | n | Errors | p50 | p95 | p99 | Max | Error rate | Budget |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| health | PASS | 20 | 0 | 41.2 | 88.0 | 95.3 | 95.3 | 0.00% | p95_ms<=300 |
| list products | FAIL | 10 | 2 | 120.4 | 640.1 | 640.1 | 640.1 | 20.00% | p95_ms<=800, max_error_rate=1.00% |

### Failures

- **list products** (GET https://staging.example.com/api/products)
  - status: status 500, expected 2xx (2/10 probes)
  - sla: error rate 20.00 % (2/10) exceeds 1.00 %
```

## Custom assertions, evaluators and reporters

The registries are part of the Python API. Register from your own wrapper script or plugin module and then call the CLI from the same process:

```python
from typing import Any

from api_sla_gate import SLABudget, Stats, register_assertion, register_evaluator, register_reporter
from api_sla_gate.cli import main
from api_sla_gate.core.assertions import Response
from api_sla_gate.core.runner import GateResult


class MaxBodyBytes:
    id = "max_body_bytes"  # usable as assert: {max_body_bytes: 10000}

    def validate(self, spec: Any) -> None:
        if not isinstance(spec, int):
            raise ValueError("max_body_bytes must be an integer")

    def check(self, response: Response, spec: Any) -> list[str]:
        if len(response.body) > spec:
            return [f"body is {len(response.body)} bytes, limit is {spec}"]
        return []


class MaxSpread:
    id = "max_spread_ms"

    def check(self, stats: Stats, budget: SLABudget) -> str | None:
        if stats.max_ms is not None and stats.min_ms is not None:
            if stats.max_ms - stats.min_ms > 1000:
                return "latency spread above 1000 ms"
        return None


class CsvReporter:
    id = "csv"

    def render(self, result: GateResult) -> str:
        rows = [f"{c.check.name},{c.verdict}" for c in result.checks]
        return "name,verdict\n" + "\n".join(rows) + "\n"


register_assertion(MaxBodyBytes())
register_evaluator(MaxSpread())  # custom rules run for every check that has a budget
register_reporter(CsvReporter())
raise SystemExit(main(["run", "sla-gate.yml"]))
```

Built-in assertions: `status`, `headers`, `json_path`, `json_schema`. Built-in evaluators: `p50_ms`, `p90_ms`, `p95_ms`, `p99_ms`, `max_ms`, `avg_ms`, `max_error_rate`, `min_availability`, `min_samples`. Built-in reporters: `terminal`, `json`, `markdown`.

## Notes and limitations

- Probes are smoke checks, not a load test. `concurrency` sends a few parallel requests, but this tool does not generate sustained load.
- Latencies are measured from the runner and include network time. Hosted CI runners vary, so leave headroom in budgets.
- The JSON Schema support covers the keywords listed above; other keywords are ignored.

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md).

## Roadmap

- Baseline comparison against a saved JSON report
- Per-check retries for transient connection errors
- JUnit XML reporter
- Publishing releases to GitHub Marketplace

## Related projects

- [pytest-sla](https://github.com/oskerine/pytest-sla): latency and error-rate SLA gates inside pytest
- [n8n-nodes-qa-toolkit](https://github.com/oskerine/n8n-nodes-qa-toolkit): QA and API-testing nodes for n8n, including an SLA monitor
- [pytest-mailosaur](https://github.com/oskerine/pytest-mailosaur): pytest fixtures for Mailosaur email and SMS testing

## License

[MIT](LICENSE) (c) 2026 Al Tikhonou
