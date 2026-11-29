#!/usr/bin/env bash
# Install the lite himbo agent on the machine that holds the real data (run with sudo).
#
#   sudo contrib/install-lite-agent.sh --pubkey you.pub --model qwen2.5-3b [--key-file api.key]
#   sudo contrib/install-lite-agent.sh --uninstall
#
# What it does, all reversible with --uninstall:
#   - system user (default himbo-agent): no password, no sudo, in group systemd-journal so the
#     log checks can read the journal;
#   - himbo copied to /opt/himbo (root-owned, read-only), config and API key in /etc/himbo
#     (root:<user> 0640);
#   - SSH: authorized_keys owned by root with command="...",restrict for YOUR key, plus an
#     sshd drop-in "Match User <user>" with ForceCommand. If the server has a global
#     AllowGroups, the Match block allows the agent's own group. The drop-in is only kept if
#     `sshd -t` passes AND the effective config of an admin is byte-for-byte unchanged;
#     otherwise it is removed and sshd is not reloaded;
#   - nftables: its own table (does not touch yours) so the user can only open TCP to the
#     model endpoint on loopback; everything else from that uid is dropped and logged;
#   - a final check: the agent runs its checks, reaches the endpoint, cannot reach the internet.
set -euo pipefail

AGENT_USER=himbo-agent
PUBKEY=""
MODEL=""
URL="http://127.0.0.1:8080/api/chat/completions"
KEY_FILE=""
PORT=""
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/src"
PY=/usr/bin/python3
UNINSTALL=0

usage() { sed -n '2,6p' "$0"; exit 2; }
while [[ $# -gt 0 ]]; do
  case "$1" in
    --pubkey) PUBKEY="$2"; shift 2 ;;
    --model) MODEL="$2"; shift 2 ;;
    --url) URL="$2"; shift 2 ;;
    --key-file) KEY_FILE="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --user) AGENT_USER="$2"; shift 2 ;;
    --src) SRC="$2"; shift 2 ;;
    --python) PY="$2"; shift 2 ;;
    --uninstall) UNINSTALL=1; shift ;;
    -h|--help) usage ;;
    *) echo "unknown option: $1" >&2; usage ;;
  esac
done

say() { printf '\n== %s\n' "$*"; }
ok() { printf '   ok  %s\n' "$*"; }
die() { printf '   FAIL %s\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "run with sudo"
[[ "$AGENT_USER" =~ ^[a-z_][a-z0-9_-]{0,30}$ ]] || die "bad user name: $AGENT_USER"

HOME_DIR="/var/lib/$AGENT_USER"
DROPIN="/etc/ssh/sshd_config.d/60-$AGENT_USER.conf"
UNIT="/etc/systemd/system/$AGENT_USER-egress.service"
NFT_FILE="/etc/himbo/$AGENT_USER.nft"
NFT_TABLE="${AGENT_USER//-/_}"
[[ "$NFT_TABLE" == himbo* ]] || NFT_TABLE="himbo_$NFT_TABLE"
# Name used by the first installs (0.1): uninstall removes it too.
LEGACY_NFT_TABLE="himbo_${AGENT_USER//-/_}"
ADMIN="${SUDO_USER:-root}"

sshd_effective() {  # effective sshd config for a user, as sshd would apply it
  sshd -T -C "user=$1,host=himbo-check,addr=100.64.0.1" 2>/dev/null | sort
}

reload_sshd() {
  if systemctl is-active --quiet ssh; then systemctl reload ssh; fi
}

if [[ $UNINSTALL -eq 1 ]]; then
  say "Uninstalling $AGENT_USER"
  systemctl disable --now "$(basename "$UNIT")" 2>/dev/null || true
  rm -f "$UNIT"; systemctl daemon-reload
  nft delete table inet "$NFT_TABLE" 2>/dev/null || true
  nft delete table inet "$LEGACY_NFT_TABLE" 2>/dev/null || true
  if [[ -f "$DROPIN" ]]; then
    rm -f "$DROPIN"
    sshd -t && reload_sshd
  fi
  if id "$AGENT_USER" >/dev/null 2>&1; then userdel -r "$AGENT_USER" 2>/dev/null || userdel "$AGENT_USER"; fi
  rm -rf /opt/himbo "/etc/himbo"
  ok "removed (user, /opt/himbo, /etc/himbo, sshd drop-in, nftables table, unit)"
  if systemctl list-unit-files himbo-llm.service >/dev/null 2>&1; then
    printf '   note: the local model (himbo-llm) is still installed: contrib/install-local-claude.sh --uninstall\n'
  fi
  exit 0
fi

# -- preflight ----------------------------------------------------------------------------
say "Preflight"
[[ -n "$PUBKEY" && -r "$PUBKEY" ]] || die "--pubkey FILE is required (your public key, e.g. ~/.ssh/id_ed25519.pub)"
[[ -n "$MODEL" ]] || die "--model NAME is required (the id the endpoint lists)"
[[ -f "$SRC/himbo/agent.py" ]] || die "himbo sources not found in $SRC (use --src)"
"$PY" -c 'import sys, tomllib; assert sys.version_info >= (3, 11)' 2>/dev/null || die "$PY must be Python >= 3.11"
command -v nft >/dev/null || die "nft not found"
command -v sshd >/dev/null || die "sshd not found"
key_line="$(grep -E '^(ssh-|sk-|ecdsa-)' "$PUBKEY" | head -1 || true)"
[[ -n "$key_line" ]] || die "$PUBKEY does not look like an SSH public key"
if [[ -z "$PORT" ]]; then
  PORT="$(sed -E 's#^https?://[^:/]+:([0-9]+).*#\1#;t;d' <<<"$URL")"
  [[ -n "$PORT" ]] || PORT=80
fi
[[ "$URL" =~ ^https?://(127\.0\.0\.1|localhost|\[::1\]): ]] || die "--url must be on loopback (the agent's firewall only allows loopback)"
if [[ -n "$KEY_FILE" ]]; then [[ -r "$KEY_FILE" ]] || die "cannot read --key-file $KEY_FILE"; fi
ok "python $("$PY" -c 'import platform; print(platform.python_version())'), endpoint $URL (port $PORT), model $MODEL"
ADMIN_BEFORE="$(sshd_effective "$ADMIN")"
[[ -n "$ADMIN_BEFORE" ]] || die "sshd -T failed: fix the current sshd config first"

# -- user ---------------------------------------------------------------------------------
say "User $AGENT_USER"
if ! id "$AGENT_USER" >/dev/null 2>&1; then
  # /bin/sh: sshd runs the forced command through the user's shell.
  useradd --system --home-dir "$HOME_DIR" --create-home --shell /bin/sh --user-group "$AGENT_USER"
fi
usermod -p '*' "$AGENT_USER"            # no usable password (but not "locked": pubkey works)
usermod -G systemd-journal "$AGENT_USER" # read the journal; replaces any other supplementary group
chmod 0750 "$HOME_DIR"
if id -nG "$AGENT_USER" | tr ' ' '\n' | grep -xE 'sudo|admin|wheel|docker|adm|ssh-admins' >/dev/null; then
  die "$AGENT_USER is in a privileged group"
fi
ok "$(id "$AGENT_USER")"

# -- code and config -----------------------------------------------------------------------
say "Code in /opt/himbo, config in /etc/himbo"
rm -rf /opt/himbo.new && mkdir -p /opt/himbo.new
cp -a "$SRC" /opt/himbo.new/src
find /opt/himbo.new -name __pycache__ -prune -exec rm -rf {} +
chown -R root:root /opt/himbo.new && chmod -R u=rwX,go=rX /opt/himbo.new
rm -rf /opt/himbo && mv /opt/himbo.new /opt/himbo
install -d -o root -g "$AGENT_USER" -m 0750 /etc/himbo
if [[ -n "$KEY_FILE" ]]; then
  install -o root -g "$AGENT_USER" -m 0640 "$KEY_FILE" /etc/himbo/agent.key
elif [[ ! -s /etc/himbo/agent.key ]]; then
  read -rs -p "   API key for $URL (empty if none): " k; echo
  ( umask 027; printf '%s\n' "$k" > /etc/himbo/agent.key ); chgrp "$AGENT_USER" /etc/himbo/agent.key
fi
# Keep what install-local-claude.sh appended (the claude engine), if anything.
engine_part=""
if [[ -f /etc/himbo/agent.toml ]]; then
  engine_part="$(sed -n '/^# --- engine: install-local-claude.sh ---$/,$p' /etc/himbo/agent.toml)"
fi
cat > /etc/himbo/agent.toml <<EOF
# Managed by himbo contrib/install-lite-agent.sh
[agent]
url = "$URL"
model = "$MODEL"
key_file = "/etc/himbo/agent.key"
api_key_env = ""
EOF
if [[ -n "$engine_part" ]]; then printf '%s\n' "$engine_part" >> /etc/himbo/agent.toml; fi
chown root:"$AGENT_USER" /etc/himbo/agent.toml && chmod 0640 /etc/himbo/agent.toml
FORCED="env PYTHONPATH=/opt/himbo/src $PY -P -m himbo --config /etc/himbo/agent.toml agent"
ok "installed"

# -- ssh ------------------------------------------------------------------------------------
say "SSH: your key, forced command only"
install -d -o root -g root -m 0755 "$HOME_DIR/.ssh"
printf 'command="%s",restrict %s\n' "$FORCED" "$key_line" > "$HOME_DIR/.ssh/authorized_keys"
chown root:root "$HOME_DIR/.ssh/authorized_keys" && chmod 0644 "$HOME_DIR/.ssh/authorized_keys"

global_groups="$(sshd -T 2>/dev/null | awk '$1=="allowgroups"{ $1=""; sub(/^ /,""); print }')"
{
  echo "# Managed by himbo contrib/install-lite-agent.sh"
  echo "Match User $AGENT_USER"
  if [[ -n "$global_groups" ]]; then echo "    AllowGroups $global_groups $AGENT_USER"; fi
  echo "    ForceCommand $FORCED"
  echo "    PermitTTY no"
  echo "    AllowTcpForwarding no"
  echo "    AllowAgentForwarding no"
  echo "    X11Forwarding no"
  echo "    PermitTunnel no"
} > "$DROPIN"
chmod 0644 "$DROPIN"

rollback_ssh() { rm -f "$DROPIN"; die "$1 (drop-in removed, sshd NOT reloaded)"; }
sshd -t 2>/dev/null || rollback_ssh "sshd -t rejects the new config"
[[ "$(sshd_effective "$ADMIN")" == "$ADMIN_BEFORE" ]] || rollback_ssh "the effective sshd config of $ADMIN would change"
agent_cfg="$(sshd_effective "$AGENT_USER")"
grep -q "^forcecommand env PYTHONPATH=/opt/himbo/src" <<<"$agent_cfg" || rollback_ssh "ForceCommand does not apply to $AGENT_USER"
if [[ -n "$global_groups" ]]; then
  grep -qE "^allowgroups .*\b$AGENT_USER\b" <<<"$agent_cfg" || rollback_ssh "AllowGroups for $AGENT_USER did not apply"
fi
grep -q "^permittty no" <<<"$agent_cfg" || rollback_ssh "PermitTTY no does not apply to $AGENT_USER"
reload_sshd
ok "admin ($ADMIN) effective config unchanged; $AGENT_USER: forced command, no tty, no forwarding"

# -- egress -----------------------------------------------------------------------------------
# Extra loopback ports added by other installers (install-local-claude.sh adds its model port).
PORTS="$PORT"
if [[ -f /etc/himbo/extra-ports ]]; then
  for p in $(grep -E '^[0-9]+$' /etc/himbo/extra-ports); do PORTS="$PORTS, $p"; done
fi
say "nftables: $AGENT_USER may only reach 127.0.0.1:{ $PORTS }"
cat > "$NFT_FILE" <<EOF
#!/usr/sbin/nft -f
# Managed by himbo contrib/install-lite-agent.sh. Own table: other tables are untouched.
table inet $NFT_TABLE
delete table inet $NFT_TABLE
table inet $NFT_TABLE {
    chain output {
        type filter hook output priority filter; policy accept;
        meta skuid "$AGENT_USER" oifname "lo" tcp dport { $PORTS } accept
        meta skuid "$AGENT_USER" ct state established,related accept
        meta skuid "$AGENT_USER" limit rate 6/minute log prefix "himbo-agent-drop: " level info
        meta skuid "$AGENT_USER" drop
    }
}
EOF
nft -c -f "$NFT_FILE" || die "nft rejects $NFT_FILE"
cat > "$UNIT" <<EOF
# Managed by himbo contrib/install-lite-agent.sh
[Unit]
Description=himbo agent ($AGENT_USER): egress only to the local model endpoint
After=nftables.service
PartOf=nftables.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/nft -f $NFT_FILE
ExecStop=/usr/sbin/nft delete table inet $NFT_TABLE

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now "$(basename "$UNIT")" >/dev/null 2>&1
systemctl restart "$(basename "$UNIT")"
nft list table inet "$NFT_TABLE" >/dev/null || die "table $NFT_TABLE not loaded"
ok "table inet $NFT_TABLE loaded, $(basename "$UNIT") enabled"

# -- verify ------------------------------------------------------------------------------------
say "Verify, as $AGENT_USER"
as_agent() { runuser -u "$AGENT_USER" -- "$@"; }
base="$(sed -E 's#^(https?://[^/]+).*#\1#' <<<"$URL")"
code="$(as_agent "$PY" -c "import urllib.request, urllib.error
try:
    print(urllib.request.urlopen('$base/', timeout=5).status)
except urllib.error.HTTPError as e:
    print(e.code)  # any HTTP answer means the endpoint is reachable
except Exception as e:
    print('ERR', type(e).__name__, e)")"
[[ "$code" =~ ^[0-9]+$ ]] && ok "endpoint reachable ($base answers HTTP $code)" || die "endpoint not reachable from $AGENT_USER: $code"
out="$(as_agent "$PY" -c "import socket
s=socket.socket(); s.settimeout(4)
try:
    s.connect(('1.1.1.1', 443)); print('CONNECTED')
except Exception as e:
    print('blocked:', type(e).__name__)")"
[[ "$out" == blocked:* ]] && ok "internet blocked ($out)" || die "$AGENT_USER can reach the internet: $out"
dry="$(printf 'HIMBO_CALLER: user\nssh logins today and disk' | as_agent env PYTHONPATH=/opt/himbo/src "$PY" -P -m himbo --config /etc/himbo/agent.toml agent --dry-run 2>&1 | head -1)"
ok "agent: $dry"
entries="$(as_agent journalctl -u ssh --since today -n 1 --no-pager -q 2>/dev/null || true)"
if [[ -n "$entries" ]]; then
  ok "journal readable (ssh log has entries)"
else
  printf '   warn the ssh journal is empty or unreadable for %s\n' "$AGENT_USER"
fi

say "Done"
cat <<EOF
On your machine, in ~/.config/himbo/config.toml:
    [local]
    command = ["ssh", "-T", "-o", "BatchMode=yes", "$AGENT_USER@<this host>"]
Undo everything: sudo $0 --uninstall
EOF
