# How to self-host

Publish Tracerator on a host you control. Set every deploy variable yourself. This repository does not ship a default hostname.

## Compose on the host

```bash
git clone https://github.com/discoposse/tracerator.git /opt/tracerator
cd /opt/tracerator
cp .env.example .env
# edit .env: HF_TOKEN and any TRACERATOR_*_DIR mounts
docker compose -f docker-compose.prod.yml up -d --build
```

`docker-compose.prod.yml` names the container `tracerator` and publishes `${TRACERATOR_PUBLISH_PORT:-8008}`.

Runs, the SQLite file, and derived AIPerf artifacts are stored in the `tracerator-data` volume at `/app/artifacts`. Later recreates keep that volume. The first deploy that adds the volume starts empty: runs that lived only in an older container's writable layer are not copied.

Put a reverse proxy in front if you need TLS. `deploy/Caddyfile.example` is a starting Caddy site block:

```caddy
tracerator.example.com {
	encode zstd gzip
	reverse_proxy tracerator:8008
}
```

## SSH archive deploy

Required environment: `DEPLOY_HOST`, `DEPLOY_DIR`, `DEPLOY_URL`. Optional: `DEPLOY_USER` (default `root`), `DEPLOY_BARE` (default `${DEPLOY_DIR}.git`).

```bash
export DEPLOY_HOST=host.example
export DEPLOY_DIR=/opt/tracerator
export DEPLOY_URL=https://tracerator.example
./scripts/deploy-prod.sh
```

The script streams `git archive` over SSH. Untracked files, including `.env`, stay on the laptop. On the host, each archive deploy keeps:

- `.env`
- `artifacts/` and `data/` inside the deploy directory
- the basename of `DEPLOY_DATA_DIR`, when that variable is set
- Compose named volumes, including `tracerator-data`

```bash
./scripts/deploy-prod.sh --clear-data
```

`--clear-data` (or `CLEAR_DATA=1`) removes those data directories and runs `docker compose down -v` before recreating the app. `.env` is still kept. Do not combine `--clear-data` with `--bootstrap`.

## Compose overlay

A host can attach Tracerator to a private proxy network and stop publishing port 8008. Keep that wiring in a compose file outside the deploy directory. `deploy/docker-compose.overlay.example.yml` is a starting point. Copy it, for example to `/opt/tracerator-host/docker-compose.overlay.yml`.

```bash
export DEPLOY_COMPOSE_OVERLAY=/opt/tracerator-host/docker-compose.overlay.yml
./scripts/deploy-prod.sh
```

If `DEPLOY_COMPOSE_OVERLAY` is unset, the script uses the only `docker-compose*.yml` file in `DEPLOY_HOST_DIR` (default `/opt/tracerator-host`). More than one match stops the deploy until you set the variable.

The script then runs:

```bash
docker compose -f docker-compose.prod.yml -f /opt/tracerator-host/docker-compose.overlay.yml up -d --build --force-recreate
```

The container name stays `tracerator`. The smoke check requests `http://127.0.0.1:8008/` inside the container, then curls `DEPLOY_URL` from the machine that ran the script.

One-time git remote on the host:

```bash
./scripts/deploy-prod.sh --bootstrap
git push -u prod main
```

The post-receive hook uses the same overlay resolution. It does not delete untracked `.env` or run data, and it does not remove volumes. Re-run `--bootstrap` after you change `DEPLOY_COMPOSE_OVERLAY` so the hook stores the new path. Archive deploys read the variable each time.

## Clear stored runs

`/runs` stays readable without a login. Wiping every stored run is a separate operator action.

Add a long random value to the host `.env` and recreate the container. When `TRACERATOR_ADMIN_TOKEN` is unset, `POST /admin/clear` is disabled and deletes nothing.

```bash
openssl rand -hex 32
```

```bash
curl -fsS -X POST "$DEPLOY_URL/admin/clear" \
  -H "Authorization: Bearer $TRACERATOR_ADMIN_TOKEN"
```

Send the token in the `Authorization` header or in `X-Tracerator-Admin-Token`. A query string is ignored. A missing or wrong token does not delete anything.

On the host, shell access is enough. The CLI does not read the token:

```bash
docker compose -f docker-compose.prod.yml exec app python scripts/clear-runs.py --dry-run
docker compose -f docker-compose.prod.yml exec app python scripts/clear-runs.py
```

Pass the overlay file as a second `-f` when the stack was started with one. `--dry-run` prints counts and deletes nothing.

`TRACERATOR_RUN_RETENTION_SECONDS` is off when unset or `0`. Set `2592000` to drop runs older than 30 days. The app applies that window when `/runs` is listed. Age is the run's creation time. Derived AIPerf directories older than the same window are removed by file modification time.

```bash
python scripts/clear-runs.py --expire
python scripts/clear-runs.py --older-than-seconds 2592000
```

A clear removes run rows, files under `TRACERATOR_RUNS_ROOT`, and directories under `TRACERATOR_AIPERF_ARTIFACT_ROOT`. It leaves bundled traces, the Hugging Face cache, and the trace-card cache in place. That cache is built from trace sources, not from saved runs, and the next `GET /trace-cards` still reads it.

## Extra baselines on the host

Do not copy macOS `/Users/...` paths onto Linux. Fetch LFS payloads next to the checkout or set `TRACERATOR_*_DIR` in the host `.env`.
