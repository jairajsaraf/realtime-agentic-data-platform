#!/usr/bin/env bash
#
# One-time, idempotent host prep for the VPS demo backend (Ubuntu 24.04, Oracle platform image).
# Installs packages, uv + Python 3.12, the `rtdp` service user and `deploy` user, Caddy (official
# apt repo), the systemd unit and drop-in, and opens 80/443 in the image's iptables rules.
# It never writes secrets and never uses ufw.
#
# Usage, from a checkout of this repo on the host:  sudo bash deploy/vps/bootstrap.sh
# Env (optional): REPO_URL (default: this checkout's origin)

set -euo pipefail

DEMO_DIR=/opt/rtdp-demo  # fixed: rtdp-demo.service and host_update.sh use this path
log() { printf '>> %s\n' "$*"; }

[ "$(id -u)" -eq 0 ] || { echo "ERROR: run with sudo." >&2; exit 1; }
command -v apt-get >/dev/null || { echo "ERROR: needs apt-get (Ubuntu)." >&2; exit 1; }

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_URL="${REPO_URL:-$(git -C "$here" remote get-url origin)}"
export DEBIAN_FRONTEND=noninteractive

# --- 1. packages ---
log "Installing packages"
apt-get update -y
apt-get install -y ca-certificates curl git gpg debian-keyring debian-archive-keyring \
  apt-transport-https iptables-persistent

# --- 2. uv + a uv-managed Python 3.12 outside any home (system Python is not 3.12) ---
if ! command -v uv >/dev/null; then
  log "Installing uv"
  curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin UV_NO_MODIFY_PATH=1 sh
fi
export UV_PYTHON_INSTALL_DIR=/opt/uv-python
uv python install 3.12
chmod -R a+rX /opt/uv-python

# --- 3. users ---
id -u rtdp >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin rtdp
id -u deploy >/dev/null 2>&1 || useradd --create-home --shell /bin/bash deploy
deploy_home="$(getent passwd deploy | cut -d: -f6)"
install -d -m 700 -o deploy -g deploy "$deploy_home/.ssh"
[ -f "$deploy_home/.ssh/authorized_keys" ] ||
  install -m 600 -o deploy -g deploy /dev/null "$deploy_home/.ssh/authorized_keys"

# deploy may only restart the unit and read the env file (for the token), nothing else.
sudoers=/etc/sudoers.d/rtdp-deploy
printf '%s\n' \
  'deploy ALL=(root) NOPASSWD: /usr/bin/systemctl restart rtdp-demo, /usr/bin/systemctl is-active rtdp-demo, /usr/bin/cat /etc/rtdp/demo.env' \
  > "$sudoers.tmp"
visudo -cf "$sudoers.tmp" >/dev/null
install -m 440 "$sudoers.tmp" "$sudoers"
rm -f "$sudoers.tmp"

# --- 4. code checkout (owned by deploy; host_update.sh moves it to the deployed SHA) ---
install -d -m 755 -o deploy -g deploy "$DEMO_DIR"
if [ ! -d "$DEMO_DIR/.git" ]; then
  log "Cloning $REPO_URL"
  sudo -u deploy git clone --quiet "$REPO_URL" "$DEMO_DIR"
fi
# A fresh clone sits on the default branch, which may predate deploy/vps/. Move it to the commit
# this script came from (must be pushed), so the first host_update.sh run exists. Later reruns
# leave a deployed checkout alone.
if [ ! -f "$DEMO_DIR/deploy/vps/host_update.sh" ]; then
  src_sha="$(git -C "$here" rev-parse HEAD)"
  sudo -u deploy git -C "$DEMO_DIR" fetch --quiet origin
  sudo -u deploy git -C "$DEMO_DIR" checkout --quiet --detach "$src_sha"
fi

# --- 5. secrets directory (contents are written by the owner, never here) ---
install -d -m 700 -o root -g root /etc/rtdp

# --- 6. Caddy from its official apt repo ---
if ! command -v caddy >/dev/null; then
  log "Installing Caddy"
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' |
    gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' \
    -o /etc/apt/sources.list.d/caddy-stable.list
  chmod o+r /usr/share/keyrings/caddy-stable-archive-keyring.gpg /etc/apt/sources.list.d/caddy-stable.list
  apt-get update -y
  apt-get install -y caddy
fi
install -d /etc/systemd/system/caddy.service.d
install -m 644 "$here/caddy-env.conf" /etc/systemd/system/caddy.service.d/rtdp-env.conf
install -m 644 "$here/Caddyfile" /etc/caddy/Caddyfile

# --- 7. demo unit (enabled, not started: the venv does not exist until host_update.sh runs) ---
install -m 644 "$here/rtdp-demo.service" /etc/systemd/system/rtdp-demo.service
systemctl daemon-reload
systemctl enable rtdp-demo
if [ -f /etc/rtdp/caddy.env ]; then
  systemctl enable caddy
  systemctl restart caddy
else
  systemctl disable --now caddy || true  # needs RTDP_PUBLIC_HOSTNAME first
fi

# --- 8. firewall: add 80/443 to the image's existing iptables INPUT chain, before its REJECT.
# Oracle: do not use ufw on Ubuntu images, and keep the iSCSI rules. Nothing is flushed or removed.
for port in 80 443; do
  if ! iptables -C INPUT -p tcp --dport "$port" -m state --state NEW -j ACCEPT 2>/dev/null; then
    pos="$(iptables -L INPUT --line-numbers -n | awk '$2 == "REJECT" {print $1; exit}')"
    if [ -n "$pos" ]; then
      iptables -I INPUT "$pos" -p tcp --dport "$port" -m state --state NEW -j ACCEPT
    else
      iptables -A INPUT -p tcp --dport "$port" -m state --state NEW -j ACCEPT
    fi
  fi
done
netfilter-persistent save

cat <<MSG

Bootstrap complete (safe to rerun). Next, by hand (no secrets are written by this script):
  1. Create /etc/rtdp/demo.env (root, 0600): RTDP_* settings, see RUNBOOK section M.
  2. Create /etc/rtdp/caddy.env (root, 0600) with the line RTDP_PUBLIC_HOSTNAME=<your hostname>,
     then: sudo systemctl enable --now caddy
  3. Add the CI deploy PUBLIC key to ${deploy_home}/.ssh/authorized_keys as a single line:
       restrict,command="${DEMO_DIR}/deploy/vps/host_update.sh \"\$SSH_ORIGINAL_COMMAND\"" ssh-ed25519 AAAA...
  4. First deploy by hand: sudo -u deploy ${DEMO_DIR}/deploy/vps/host_update.sh <40-hex SHA>
  5. In the OCI console, allow ingress 80/443 (and 22) in the security list.
MSG
