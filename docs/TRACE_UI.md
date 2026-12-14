# Tracerator UI

Browser pages and the HTTP surface. Procedures live in [How to run the UI](how-to/run-the-ui.md).

Default origin: http://localhost:8008

Runs persist in SQLite (`artifacts/tracerator.db`, override `TRACERATOR_DB`). Trace files live under `artifacts/runs/{id}/` (`TRACERATOR_RUNS_ROOT`). Derived AIPerf work directories live under `TRACERATOR_AIPERF_ARTIFACT_ROOT`.

`/runs` stays readable without a login. An operator wipes stored runs with `POST /admin/clear` or `scripts/clear-runs.py`. See [How to self-host](how-to/self-host.md). `TRACERATOR_RUN_RETENTION_SECONDS` can drop old runs when the list is loaded. Unset, nothing expires.

`/traces` loads cards from `GET /trace-cards`. That response is cached on disk and reused until a trace file or saved profile changes. The cold build streams each source instead of keeping the whole dataset in memory.

Every page is a Jinja template in `site/templates/` rendered inside `base.html`. That file is the only top menu: a Carbon UI Shell header. Colors and type come from `site/css/tokens.css`. See [UI guidelines](ui-guidelines.md).

## Pages

| Path | Contents |
|------|----------|
| `/` | Workspace. List, search, filter runs. **New run** creates a draft. |
| `/runs/<id>/view` | Run detail. Alias `/run/<id>`. |
| `/traces` | Trace cards and per-trace profiles. `/profiles` redirects here. |
| `/traces/<id>` | Full profile for one trace. |
| `/workflows` | Start a run from a trace. The canvas comes later. |
| `/compare` | Up to five manifests or replay results, or saved runs. HTML/PNG export. |
| `/study` | Trace-driven sizing study. |

Run detail stepper:

1. Generate — baseline, scenario, scale, reuse bias, ISL profile. Writes `trace.jsonl` and `manifest.json`.
2. Validate — AIPerf `analyze-trace`.
3. Replay / Download — subset replay, zip download, or upload of `replay_result.json`.
4. Inspect — Overview, Workload, Timeline, Prefix, Waterfall, Events, Results, Data.
5. Narrative — auto-built markdown.

Golden source controls appear when the baseline is **Turn-1 warm / Turn-2 resume**. See [How to generate an external-KV golden trace](how-to/generate-an-external-kv-golden-trace.md).

HTTP paths: [HTTP API](reference/http-api.md).

Generated traces are simulations. They preserve selected source characteristics. They are not exact production profiles.
