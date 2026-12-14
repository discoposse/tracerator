# HTTP API

Flask app in `app.py`. UI origin is http://localhost:8008.

## Runs

| Method | Path | Purpose |
|--------|------|---------|
| GET, POST | `/runs` | List or create. Listing stays open without a login |
| GET, PATCH, DELETE | `/runs/<id>` | Read, rename, or delete |
| POST | `/admin/clear` | Delete every stored run and derived artifact. Requires `Authorization: Bearer` matching `TRACERATOR_ADMIN_TOKEN`. Disabled when that variable is unset |
| POST | `/runs/<id>/generate` | Generate and persist a trace |
| POST | `/runs/<id>/validate` | AIPerf analyze or replay |
| POST | `/runs/<id>/upload` | Attach a results file or `artifact_dir` JSON |
| GET | `/runs/<id>/download` | Zip bundle |
| GET | `/runs/<id>/inspect` | Enriched view-models |
| GET | `/runs/<id>/trace-card` | Trace card JSON |

## Sources and catalogs

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/sources` | Discovered baselines |
| GET | `/sources/lightinferra-golden/options` | Turn-1 warm / Turn-2 resume suites, models, contexts, defaults |
| GET | `/traces` | Trace card grid. `/profiles` redirects here |
| GET | `/traces/<id>` | Trace profile page |
| GET | `/traces/<id>/trace.jsonl` | Bundled JSONL download, when one exists |
| GET | `/trace-cards` | Built-in cards. First build streams each trace and writes `artifacts/cache/builtin-trace-cards.json`. Later requests read that file. `ETag` and `Cache-Control: public, max-age=300`. The cache is rebuilt when a trace file, saved profile, or builder source changes |

Legacy `/generate`, `/manifest`, and `/aiperf/*` routes remain for scripts.

The golden source id is `lightinferra-golden`. Its label is Turn-1 warm / Turn-2 resume.
