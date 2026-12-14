#!/usr/bin/env bash
# Deploy an exact git revision of Tracerator over SSH.
#
# Required environment:
#   DEPLOY_HOST   SSH host
#   DEPLOY_DIR    remote checkout directory, for example /opt/tracerator
#   DEPLOY_URL    public URL used for the smoke check
#
# Optional environment:
#   DEPLOY_USER              default: root
#   DEPLOY_BARE              default: ${DEPLOY_DIR}.git
#   DEPLOY_COMPOSE_OVERLAY   absolute path on the remote host to a compose overlay
#   DEPLOY_HOST_DIR          directory scanned when DEPLOY_COMPOSE_OVERLAY is unset
#                            default: /opt/tracerator-host
#   DEPLOY_DATA_DIR          extra data directory whose basename is kept in DEPLOY_DIR
#   CLEAR_DATA               set to 1 to drop preserved data and named volumes
#
# Usage:
#   DEPLOY_HOST=host.example DEPLOY_DIR=/opt/tracerator DEPLOY_URL=https://tracerator.example \
#     ./scripts/deploy-prod.sh              # deploy origin/main
#   ./scripts/deploy-prod.sh HEAD           # deploy current commit
#   ./scripts/deploy-prod.sh abc1234        # deploy a specific SHA
#   ./scripts/deploy-prod.sh --clear-data   # also drop preserved run data and volumes
#   ./scripts/deploy-prod.sh --bootstrap    # one-time: bare repo + post-receive hook
#
# The archive deploy keeps the remote .env, artifacts/, data/, and Compose
# named volumes. --clear-data removes those data directories and runs
# `docker compose down -v` before recreating the app. .env is still kept.
#
# When DEPLOY_COMPOSE_OVERLAY is unset, a single docker-compose*.yml file in
# DEPLOY_HOST_DIR is used as the overlay. Multiple matches abort the deploy.
#
# Only committed files are shipped (via git archive). Untracked local files
# (.venv, artifacts, .env) never leave the workstation.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPT_PATH="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/$(basename "${BASH_SOURCE[0]}")"
cd "$ROOT"

DEPLOY_USER="${DEPLOY_USER:-root}"
DEPLOY_HOST="${DEPLOY_HOST:-}"
DEPLOY_DIR="${DEPLOY_DIR:-}"
DEPLOY_URL="${DEPLOY_URL:-}"
DEPLOY_BARE="${DEPLOY_BARE:-}"
DEPLOY_HOST_DIR="${DEPLOY_HOST_DIR:-/opt/tracerator-host}"
REMOTE="${DEPLOY_USER}@${DEPLOY_HOST}"

usage() {
  awk '
    NR == 1 { next }
    /^#/ { sub(/^# ?/, ""); print; next }
    { exit }
  ' "$0"
  exit "${1:-0}"
}

# --- remote-lib ---
# Shared by archive deploys and the post-receive hook. Keep this block free of
# workstation-only state. The hook and the remote shell source it as written.
resolve_compose_overlay() {
  if [[ -n "${DEPLOY_COMPOSE_OVERLAY:-}" ]]; then
    if [[ ! -f "$DEPLOY_COMPOSE_OVERLAY" ]]; then
      echo "DEPLOY_COMPOSE_OVERLAY is not a file: ${DEPLOY_COMPOSE_OVERLAY}" >&2
      return 1
    fi
    printf '%s\n' "$DEPLOY_COMPOSE_OVERLAY"
    return 0
  fi
  local dir="${DEPLOY_HOST_DIR:-/opt/tracerator-host}"
  if [[ ! -d "$dir" ]]; then
    return 0
  fi
  local -a matches=()
  local entry
  while IFS= read -r -d '' entry; do
    matches+=("$entry")
  done < <(
    shopt -s nullglob
    local candidate
    for candidate in "$dir"/docker-compose*.yml "$dir"/docker-compose*.yaml; do
      printf '%s\0' "$candidate"
    done
  )
  if ((${#matches[@]} == 0)); then
    return 0
  fi
  if ((${#matches[@]} > 1)); then
    echo "Multiple compose overlays in ${dir}. Set DEPLOY_COMPOSE_OVERLAY to one file." >&2
    printf '  %s\n' "${matches[@]}" >&2
    return 1
  fi
  printf '%s\n' "${matches[0]}"
}

compose_file_args() {
  local overlay="${1-}"
  printf '%s\n' -f docker-compose.prod.yml
  if [[ -n "$overlay" ]]; then
    printf '%s\n' -f "$overlay"
  fi
}

preserved_data_names() {
  printf '%s\n' artifacts
  printf '%s\n' data
  if [[ -n "${DEPLOY_DATA_DIR:-}" ]]; then
    basename -- "$DEPLOY_DATA_DIR"
  fi
}

prune_deploy_tree() {
  local dir="$1"
  local clear_data="${2:-0}"
  [[ -d "$dir" ]] || return 0
  local keep_list
  keep_list="$(preserved_data_names)"
  (
    shopt -s dotglob nullglob
    local entry base
    for entry in "$dir"/*; do
      base="${entry##*/}"
      [[ "$base" == ".env" ]] && continue
      if [[ "$clear_data" != "1" ]] && grep -Fxq -- "$base" <<<"$keep_list"; then
        continue
      fi
      rm -rf -- "$entry"
    done
  )
}
# --- end remote-lib ---

assert_safe_path() {
  local label="$1"
  local value="$2"
  local allow_empty="${3:-0}"
  if [[ -z "$value" ]]; then
    if [[ "$allow_empty" == "1" ]]; then
      return 0
    fi
    echo "${label} is required." >&2
    exit 1
  fi
  if [[ ! "$value" =~ ^/[A-Za-z0-9._/-]+$ ]]; then
    echo "${label} must be an absolute path using letters, numbers, dots, underscores, and hyphens." >&2
    exit 1
  fi
}

require_deploy_env() {
  local missing=()
  [[ -n "$DEPLOY_HOST" ]] || missing+=("DEPLOY_HOST")
  [[ -n "$DEPLOY_DIR" ]] || missing+=("DEPLOY_DIR")
  [[ -n "$DEPLOY_URL" ]] || missing+=("DEPLOY_URL")
  if ((${#missing[@]})); then
    echo "Set ${missing[*]} before deploying. This script has no default host." >&2
    exit 1
  fi
  if [[ ! "$DEPLOY_HOST" =~ ^[A-Za-z0-9._:-]+$ ]]; then
    echo "DEPLOY_HOST contains unsupported characters." >&2
    exit 1
  fi
  if [[ -z "$DEPLOY_BARE" ]]; then
    DEPLOY_BARE="${DEPLOY_DIR}.git"
  fi
  assert_safe_path DEPLOY_DIR "$DEPLOY_DIR"
  assert_safe_path DEPLOY_BARE "$DEPLOY_BARE"
  assert_safe_path DEPLOY_HOST_DIR "$DEPLOY_HOST_DIR"
  assert_safe_path DEPLOY_COMPOSE_OVERLAY "${DEPLOY_COMPOSE_OVERLAY:-}" 1
  assert_safe_path DEPLOY_DATA_DIR "${DEPLOY_DATA_DIR:-}" 1
  REMOTE="${DEPLOY_USER}@${DEPLOY_HOST}"
}

ssh_remote() {
  ssh -o BatchMode=yes -o ConnectTimeout=15 "$REMOTE" "$@"
}

require_tools() {
  local missing=()
  for cmd in git ssh docker; do
    command -v "$cmd" >/dev/null 2>&1 || missing+=("$cmd")
  done
  if ((${#missing[@]})); then
    echo "Missing required tools: ${missing[*]}" >&2
    exit 1
  fi
}

warn_if_dirty() {
  local ref="$1"
  if [[ "$ref" == "HEAD" ]] && [[ -n "$(git status --porcelain)" ]]; then
    echo "Working tree is dirty. Only committed files are deployed." >&2
  fi
}

resolve_ref() {
  git rev-parse --verify "$1^{commit}"
}

remote_assignments() {
  printf 'DEPLOY_DIR=%q ' "$DEPLOY_DIR"
  printf 'DEPLOY_HOST_DIR=%q ' "$DEPLOY_HOST_DIR"
  printf 'CLEAR_DATA=%q ' "${CLEAR_DATA:-0}"
  printf 'DEPLOY_SHA=%q ' "${DEPLOY_SHA:-}"
  printf 'DEPLOY_REF=%q ' "${DEPLOY_REF:-}"
  printf 'DEPLOY_STAMP=%q ' "${DEPLOY_STAMP:-}"
  if [[ -n "${DEPLOY_COMPOSE_OVERLAY:-}" ]]; then
    printf 'DEPLOY_COMPOSE_OVERLAY=%q ' "$DEPLOY_COMPOSE_OVERLAY"
  fi
  if [[ -n "${DEPLOY_DATA_DIR:-}" ]]; then
    printf 'DEPLOY_DATA_DIR=%q ' "$DEPLOY_DATA_DIR"
  fi
}

run_remote() {
  local body group_status ssh_status
  body="$(mktemp)"
  cat >"$body"
  set +e
  {
    sed -n '/^# --- remote-lib ---$/,/^# --- end remote-lib ---$/p' "$SCRIPT_PATH"
    cat "$body"
  } | ssh_remote "$(remote_assignments)bash -s"
  local pipe_group=${PIPESTATUS[0]} pipe_ssh=${PIPESTATUS[1]}
  set -e
  rm -f "$body"
  group_status=$pipe_group
  ssh_status=$pipe_ssh
  [[ "$group_status" -eq 0 && "$ssh_status" -eq 0 ]]
}

render_post_receive_hook() {
  printf '%s\n' '#!/usr/bin/env bash' 'set -euo pipefail'
  printf 'DEPLOY_DIR=%q\n' "$DEPLOY_DIR"
  echo 'export DEPLOY_DIR'
  printf 'DEPLOY_BARE=%q\n' "$DEPLOY_BARE"
  echo 'export DEPLOY_BARE'
  printf 'DEPLOY_HOST_DIR=%q\n' "$DEPLOY_HOST_DIR"
  echo 'export DEPLOY_HOST_DIR'
  if [[ -n "${DEPLOY_COMPOSE_OVERLAY:-}" ]]; then
    printf 'DEPLOY_COMPOSE_OVERLAY=%q\n' "$DEPLOY_COMPOSE_OVERLAY"
    echo 'export DEPLOY_COMPOSE_OVERLAY'
  fi
  if [[ -n "${DEPLOY_DATA_DIR:-}" ]]; then
    printf 'DEPLOY_DATA_DIR=%q\n' "$DEPLOY_DATA_DIR"
    echo 'export DEPLOY_DATA_DIR'
  fi
  sed -n '/^# --- remote-lib ---$/,/^# --- end remote-lib ---$/p' "$SCRIPT_PATH"
  cat <<'EOF'
while read -r oldrev newrev refname; do
  branch="${refname#refs/heads/}"
  [[ "$branch" == "main" || "$branch" == "master" ]] || continue
  echo "Deploying ${branch} (${newrev}) to ${DEPLOY_DIR}"
  mkdir -p "$DEPLOY_DIR"
  GIT_WORK_TREE="$DEPLOY_DIR" GIT_DIR="$DEPLOY_BARE" git checkout -f "$branch"
  printf '%s\n' "$newrev" "$branch" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$DEPLOY_DIR/.deployed-revision"
  cd "$DEPLOY_DIR"
  overlay_file="$(mktemp)"
  if ! resolve_compose_overlay >"$overlay_file"; then
    rm -f "$overlay_file"
    exit 1
  fi
  overlay="$(cat "$overlay_file")"
  rm -f "$overlay_file"
  if [[ -n "$overlay" ]]; then
    echo "Compose overlay: ${overlay}"
  else
    echo "No compose overlay. Using docker-compose.prod.yml only."
  fi
  mapfile -t files < <(compose_file_args "$overlay")
  docker compose "${files[@]}" up -d --build --force-recreate
  docker exec tracerator python -c 'import urllib.request; urllib.request.urlopen("http://127.0.0.1:8008/")'
  echo "Deploy complete."
done
EOF
}

render_bootstrap_script() {
  echo 'set -euo pipefail'
  printf 'DEPLOY_DIR=%q\n' "$DEPLOY_DIR"
  printf 'DEPLOY_BARE=%q\n' "$DEPLOY_BARE"
  cat <<'EOS'
mkdir -p "$(dirname "$DEPLOY_DIR")"
if [[ -d "$DEPLOY_DIR" && ! -d "$DEPLOY_DIR/.git" ]]; then
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  backup="${DEPLOY_DIR}.pre-git-${stamp}"
  echo "Moving existing flat copy to ${backup}"
  mv "$DEPLOY_DIR" "$backup"
fi
if [[ ! -d "$DEPLOY_BARE" ]]; then
  git init --bare "$DEPLOY_BARE"
fi
mkdir -p "$DEPLOY_BARE/hooks"
cat > "$DEPLOY_BARE/hooks/post-receive" <<'ENDHOOK'
EOS
  render_post_receive_hook
  cat <<'EOS'
ENDHOOK
chmod +x "$DEPLOY_BARE/hooks/post-receive"
echo "Bare repo ready at ${DEPLOY_BARE}"
EOS
}

bootstrap_git_remote() {
  require_deploy_env
  echo "Bootstrapping git-backed deploy on ${REMOTE}:${DEPLOY_DIR} ..."
  local script
  script="$(mktemp)"
  render_bootstrap_script >"$script"
  ssh_remote "bash -s" <"$script"
  rm -f "$script"

  if git remote get-url prod >/dev/null 2>&1; then
    git remote set-url prod "${REMOTE}:${DEPLOY_BARE}"
  else
    git remote add prod "${REMOTE}:${DEPLOY_BARE}"
  fi
  echo "Local git remote 'prod' → ${REMOTE}:${DEPLOY_BARE}"
  echo "First deploy:  git push -u prod main"
}

deploy_archive() {
  require_deploy_env
  local ref="$1"
  local clear_data="$2"
  local sha
  sha="$(resolve_ref "$ref")"
  local short
  short="$(git rev-parse --short "$sha")"
  local subject
  subject="$(git log -1 --pretty=%s "$sha")"

  warn_if_dirty "$ref"

  CLEAR_DATA="$clear_data"
  DEPLOY_SHA="$sha"
  DEPLOY_REF="$ref"
  DEPLOY_STAMP="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

  echo "Deploying ${short} — ${subject}"
  echo "  host: ${REMOTE}:${DEPLOY_DIR}"
  echo "  url:  ${DEPLOY_URL}"
  if [[ -n "${DEPLOY_COMPOSE_OVERLAY:-}" ]]; then
    echo "  overlay: ${DEPLOY_COMPOSE_OVERLAY}"
  else
    echo "  overlay: auto-detect in ${DEPLOY_HOST_DIR}"
  fi
  if [[ "$clear_data" == "1" ]]; then
    echo "  data: clearing preserved data directories and compose volumes"
  else
    echo "  data: keeping .env, artifacts/, data/, and compose volumes"
  fi

  run_remote <<'EOF'
set -euo pipefail
mkdir -p "$DEPLOY_DIR"
if [[ -e "$DEPLOY_DIR/.git" ]]; then
  echo "${DEPLOY_DIR} is a git work tree (after --bootstrap)." >&2
  echo "Use: git push prod main" >&2
  exit 1
fi
prune_deploy_tree "$DEPLOY_DIR" "${CLEAR_DATA:-0}"
EOF

  echo "Streaming git archive ${short} ..."
  git archive --format=tar "$sha" | ssh_remote "tar -xf - -C '${DEPLOY_DIR}'"

  run_remote <<'EOF'
set -euo pipefail
cd "$DEPLOY_DIR"
printf '%s\n' "$DEPLOY_SHA" "$DEPLOY_REF" "$DEPLOY_STAMP" > .deployed-revision
overlay_file="$(mktemp)"
if ! resolve_compose_overlay >"$overlay_file"; then
  rm -f "$overlay_file"
  exit 1
fi
overlay="$(cat "$overlay_file")"
rm -f "$overlay_file"
if [[ -n "$overlay" ]]; then
  echo "Compose overlay: ${overlay}"
else
  echo "No compose overlay. Using docker-compose.prod.yml only."
fi
mapfile -t files < <(compose_file_args "$overlay")
if [[ "${CLEAR_DATA:-0}" == "1" ]]; then
  echo "Removing project volumes..."
  docker compose "${files[@]}" down -v --remove-orphans
fi
echo "Building image and recreating tracerator ..."
docker compose "${files[@]}" up -d --build --force-recreate
docker ps --filter name=tracerator --format 'table {{.Names}}\t{{.Status}}\t{{.Image}}'
docker exec tracerator python -c 'import urllib.request; print("in-container", urllib.request.urlopen("http://127.0.0.1:8008/").status)'
EOF

  echo "Checking public site ..."
  local html
  html="$(curl -fsS --max-time 30 "${DEPLOY_URL}")"
  if ! grep -q 'Tracerator' <<<"$html"; then
    echo "Public URL responded but did not look like Tracerator HTML." >&2
    exit 1
  fi
  echo "OK — ${DEPLOY_URL} is serving ${short}"
}

main() {
  local clear_data=0
  local bootstrap=0
  local -a positionals=()
  if [[ "${CLEAR_DATA:-0}" == "1" ]]; then
    clear_data=1
  fi
  while [[ $# -gt 0 ]]; do
    case "$1" in
      -h|--help) usage 0 ;;
      --clear-data) clear_data=1; shift ;;
      --bootstrap) bootstrap=1; shift ;;
      --) shift; positionals+=("$@"); break ;;
      -*)
        echo "Unknown option: $1" >&2
        exit 1
        ;;
      *) positionals+=("$1"); shift ;;
    esac
  done
  if [[ "$bootstrap" == "1" && "$clear_data" == "1" ]]; then
    echo "--clear-data cannot be combined with --bootstrap." >&2
    exit 1
  fi
  if [[ "$bootstrap" == "1" && ${#positionals[@]} -gt 0 ]]; then
    echo "--bootstrap does not take a revision." >&2
    exit 1
  fi
  if [[ ${#positionals[@]} -gt 1 ]]; then
    echo "Pass one revision." >&2
    exit 1
  fi
  require_tools
  if [[ "$bootstrap" == "1" ]]; then
    bootstrap_git_remote
    return
  fi
  local ref="${positionals[0]:-origin/main}"
  if [[ "$ref" == "origin/main" ]] && ! git rev-parse --verify origin/main >/dev/null 2>&1; then
    echo "origin/main not found locally; fetching..."
    git fetch origin main
  fi
  deploy_archive "$ref" "$clear_data"
}

if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
  main "$@"
fi
