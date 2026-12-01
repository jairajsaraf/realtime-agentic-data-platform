#!/usr/bin/env bash
#
# Host-side update for the VPS demo backend. Run as the `deploy` user (the CI deploy key's forced
# command passes only the SHA). Fetches and checks out ONE pinned commit, refreshes the venv,
# restarts the unit and waits for /demo/status. Prints no secrets.
#
# Usage: host_update.sh <40-hex commit SHA>
# Env (optional): RTDP_DEMO_DIR (default /opt/rtdp-demo), RTDP_DEMO_ENV_FILE (default /etc/rtdp/demo.env),
#                 RTDP_DEMO_URL (default http://127.0.0.1:7860), RTDP_HEALTH_RETRIES (default 90)

set -euo pipefail

log() { printf '>> %s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

# Wrapped in a function and exited explicitly below: the checkout (this file included) changes
# under us during `git checkout`, and bash reads scripts incrementally.
main() {
  local sha="${1-}"
  [[ "$sha" =~ ^[0-9a-f]{40}$ ]] || die "usage: host_update.sh <40-hex commit SHA>"

  local dir="${RTDP_DEMO_DIR:-/opt/rtdp-demo}"
  local env_file="${RTDP_DEMO_ENV_FILE:-/etc/rtdp/demo.env}"
  local url="${RTDP_DEMO_URL:-http://127.0.0.1:7860}"
  local retries="${RTDP_HEALTH_RETRIES:-90}"
  [ -d "$dir/.git" ] || die "$dir is not a git checkout (run bootstrap.sh first)."
  cd "$dir"

  # Fail closed on local edits (ignored files such as .venv do not count).
  local dirty
  dirty="$(git status --porcelain)" || die "cannot inspect the worktree."
  [ -z "$dirty" ] || die "$dir has uncommitted or untracked changes; refusing to deploy."

  log "Fetching and checking out $sha"
  git fetch --quiet origin
  git checkout --quiet --detach "$sha"
  [ "$(git rev-parse HEAD)" = "$sha" ] || die "checkout did not land on $sha."

  # Managed Python lives outside any home directory so the unprivileged service user can run it.
  export UV_PYTHON_INSTALL_DIR="${UV_PYTHON_INSTALL_DIR:-/opt/uv-python}"
  export UV_PYTHON_PREFERENCE=only-managed
  if ! .venv/bin/python -c 'import sys; sys.exit(sys.version_info[:2] != (3, 12))' 2>/dev/null; then
    log "Creating venv from uv-managed Python 3.12"
    uv venv --python 3.12 --clear .venv
  fi

  local req
  req="$(mktemp)"
  sed "s/__RTDP_COMMIT_SHA__/$sha/" deploy/hf-space/requirements.txt > "$req"
  log "Installing requirements"
  uv pip install --python .venv/bin/python -r "$req" gradio==6.30.0
  rm -f "$req"

  log "Restarting rtdp-demo"
  sudo -n /usr/bin/systemctl restart rtdp-demo

  # The token never reaches argv or the log: it is piped to curl as a header file on stdin.
  local token
  token="$(sudo -n /usr/bin/cat "$env_file" | sed -n 's/^RTDP_DEMO_SERVICE_TOKEN=//p' | tail -n1)"
  token="${token%\"}"; token="${token#\"}"
  [ -n "$token" ] || die "RTDP_DEMO_SERVICE_TOKEN is not set in $env_file."

  local body code attempt=1
  body="$(mktemp)"
  while [ "$attempt" -le "$retries" ]; do
    code="$(printf 'Authorization: Bearer %s\n' "$token" |
      curl -s -o "$body" -w '%{http_code}' --header @- "$url/demo/status" || true)"
    if [ "$code" = 200 ]; then
      log "OK: /demo/status 200 on attempt $attempt."
      rm -f "$body"; return 0
    fi
    # 503 with the readiness JSON: up, but no data yet (live mode before the first poll).
    if [ "$code" = 503 ] && grep -Eq '"status": ?"unavailable"' "$body"; then
      log "OK: service up, read API not ready yet (503 JSON) on attempt $attempt."
      rm -f "$body"; return 0
    fi
    if [ "$code" = 401 ]; then rm -f "$body"; die "/demo/status rejected the token (401)."; fi
    sleep 2
    attempt=$((attempt + 1))
  done
  rm -f "$body"
  sudo -n /usr/bin/systemctl is-active rtdp-demo >&2 || true
  die "/demo/status did not answer after $retries attempts (last HTTP ${code:-none})."
}

main "$@"
exit $?
