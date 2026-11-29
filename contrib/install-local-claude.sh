#!/usr/bin/env bash
# Give the himbo agent a Claude Code brain that runs on a local model (run with sudo, after
# install-lite-agent.sh).
#
#   sudo contrib/install-local-claude.sh            # CPU defaults: Qwen3-Coder-30B-A3B, llama.cpp
#   sudo contrib/install-local-claude.sh --uninstall
#
# What it does, all reversible with --uninstall:
#   - llama.cpp's llama-server (pinned release, sha256-checked) in /opt/himbo-llm, root-owned;
#   - the model GGUF (pinned revision, sha256-checked) in --models-dir;
#   - unit himbo-llm: llama-server on 127.0.0.1:PORT with the Anthropic Messages API (--jinja),
#     DynamicUser, read-only system, an API key from /etc/himbo (LoadCredential), and
#     IPAddressAllow=localhost so it cannot talk to anything else;
#   - Claude Code (pinned npm version) in /opt/himbo/claude, root-owned;
#   - /etc/himbo/agent.toml: engine = "claude" pointing at that server; the lite engine stays
#     configured and is still used to classify chat messages;
#   - the agent's nftables table also allows PORT on loopback; nothing else changes.
set -euo pipefail

# Pinned artifacts. Bump them together and update the hashes.
LLAMA_TAG=b12774
LLAMA_URL="https://github.com/ggml-org/llama.cpp/releases/download/$LLAMA_TAG/llama-$LLAMA_TAG-bin-ubuntu-x64.tar.gz"
LLAMA_SHA256=ab5837cca2317cfb7ecb5f85b550934e7355cd9df74cdde6e106581457034dbb
MODEL_REPO=unsloth/Qwen3-Coder-30B-A3B-Instruct-GGUF
MODEL_REV=b17cb02dd882d5b6ab62fc777ad2995f19668350
MODEL_FILE=Qwen3-Coder-30B-A3B-Instruct-Q4_K_M.gguf
MODEL_SHA256=fadc3e5f8d42bf7e894a785b05082e47daee4df26680389817e2093056f088ad
MODEL_ALIAS=qwen3-coder
CLAUDE_VERSION=2.1.332

AGENT_USER=himbo-agent
PORT=8091
CTX=65536
THREADS=""
MODELS_DIR=/srv/models
SKIP_TEST=0
UNINSTALL=0

usage() { sed -n '2,6p' "$0"; exit 2; }
while [[ $# -gt 0 ]]; do
  case "$1" in
    --port) PORT="$2"; shift 2 ;;
    --ctx) CTX="$2"; shift 2 ;;
    --threads) THREADS="$2"; shift 2 ;;
    --models-dir) MODELS_DIR="$2"; shift 2 ;;
    --user) AGENT_USER="$2"; shift 2 ;;
    --skip-test) SKIP_TEST=1; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    -h|--help) usage ;;
    *) echo "unknown option: $1" >&2; usage ;;
  esac
done

say() { printf '\n== %s\n' "$*"; }
ok() { printf '   ok  %s\n' "$*"; }
die() { printf '   FAIL %s\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "run with sudo"
[[ "$PORT" =~ ^[0-9]+$ ]] || die "bad port: $PORT"
UNIT=/etc/systemd/system/himbo-llm.service
CONF=/etc/himbo/agent.toml
MARK="# --- engine: install-local-claude.sh ---"
NFT_FILE="/etc/himbo/$AGENT_USER.nft"
EGRESS="$AGENT_USER-egress.service"

reload_fence() {  # regenerate the agent's allowed ports from extra-ports, keep everything else
  [[ -f "$NFT_FILE" ]] || return 0
  local base ports
  base="$(grep -oE 'tcp dport \{ [0-9]+' "$NFT_FILE" | grep -oE '[0-9]+$' || grep -oE 'tcp dport [0-9]+' "$NFT_FILE" | grep -oE '[0-9]+$')"
  ports="$base"
  if [[ -f /etc/himbo/extra-ports ]]; then
    for p in $(grep -E '^[0-9]+$' /etc/himbo/extra-ports); do [[ "$p" == "$base" ]] || ports="$ports, $p"; done
  fi
  sed -i -E "s/tcp dport (\\{ [^}]* \\}|[0-9]+) accept/tcp dport { $ports } accept/" "$NFT_FILE"
  nft -c -f "$NFT_FILE" || die "nft rejects $NFT_FILE"
  systemctl restart "$EGRESS"
  ok "$AGENT_USER may reach 127.0.0.1:{ $ports }"
}

if [[ $UNINSTALL -eq 1 ]]; then
  say "Uninstalling the local Claude Code engine"
  systemctl disable --now himbo-llm.service 2>/dev/null || true
  rm -f "$UNIT"; systemctl daemon-reload
  rm -rf /opt/himbo-llm /opt/himbo/claude /etc/himbo/llm.key
  if [[ -f "$CONF" ]]; then sed -i "/^$MARK\$/,\$d" "$CONF"; fi
  if [[ -f /etc/himbo/extra-ports ]]; then sed -i "/^$PORT\$/d" /etc/himbo/extra-ports; fi
  reload_fence
  ok "removed (unit, llama-server, Claude Code, engine config). The model file stays in $MODELS_DIR."
  exit 0
fi

say "Preflight"
[[ -f "$CONF" ]] || die "$CONF not found: run install-lite-agent.sh first"
id "$AGENT_USER" >/dev/null 2>&1 || die "user $AGENT_USER not found: run install-lite-agent.sh first"
for c in curl sha256sum tar npm node nft; do command -v "$c" >/dev/null || die "$c not found"; done
[[ "$(uname -m)" == x86_64 ]] || die "these pinned builds are for x86_64"
node -e 'process.exit(parseInt(process.versions.node) >= 18 ? 0 : 1)' || die "Node >= 18 needed"
ss -tlnH "sport = :$PORT" | grep -q . && ! systemctl is-active --quiet himbo-llm.service && die "port $PORT is in use"
[[ -n "$THREADS" ]] || THREADS="$(( $(nproc) > 2 ? $(nproc) - 2 : 1 ))"
mkdir -p "$MODELS_DIR"
need=$(( 20 * 1024 * 1024 ))  # KiB: the model plus margin
[[ -f "$MODELS_DIR/$MODEL_FILE" ]] || [[ "$(df --output=avail -k "$MODELS_DIR" | tail -1)" -gt $need ]] || die "need ~20 GB free in $MODELS_DIR"
ok "$(nproc) cores ($THREADS threads), $(free -g | awk '/Mem:/{print $2}') GB RAM, port $PORT, ctx $CTX"

say "llama-server $LLAMA_TAG"
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
curl -fsSL --retry 3 -o "$tmp/llama.tgz" "$LLAMA_URL"
echo "$LLAMA_SHA256  $tmp/llama.tgz" | sha256sum -c --quiet - || die "llama.cpp checksum mismatch"
mkdir -p "$tmp/x"; tar -xzf "$tmp/llama.tgz" -C "$tmp/x"
bin="$(find "$tmp/x" -type f -name llama-server | head -1)"
[[ -n "$bin" ]] || die "llama-server not in the archive"
rm -rf /opt/himbo-llm; mkdir -p /opt/himbo-llm
cp -a "$(dirname "$bin")"/. /opt/himbo-llm/
chown -R root:root /opt/himbo-llm; chmod -R go-w /opt/himbo-llm
LD_LIBRARY_PATH=/opt/himbo-llm /opt/himbo-llm/llama-server --version >/dev/null 2>&1 || die "llama-server does not start"
ok "/opt/himbo-llm/llama-server"

say "Model $MODEL_FILE"
if [[ -f "$MODELS_DIR/$MODEL_FILE" ]] && echo "$MODEL_SHA256  $MODELS_DIR/$MODEL_FILE" | sha256sum -c --quiet - 2>/dev/null; then
  ok "already there, checksum ok"
else
  echo "   downloading ~18.6 GB from huggingface.co (resumable)…"
  curl -fL --retry 5 -C - -o "$MODELS_DIR/$MODEL_FILE.part" \
    "https://huggingface.co/$MODEL_REPO/resolve/$MODEL_REV/$MODEL_FILE"
  echo "$MODEL_SHA256  $MODELS_DIR/$MODEL_FILE.part" | sha256sum -c --quiet - || die "model checksum mismatch (delete $MODELS_DIR/$MODEL_FILE.part and retry)"
  mv "$MODELS_DIR/$MODEL_FILE.part" "$MODELS_DIR/$MODEL_FILE"
  chmod 0444 "$MODELS_DIR/$MODEL_FILE"
  ok "downloaded, checksum ok"
fi

say "Unit himbo-llm"
if [[ ! -s /etc/himbo/llm.key ]]; then
  ( umask 027; head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' > /etc/himbo/llm.key )
fi
chown "root:$AGENT_USER" /etc/himbo/llm.key; chmod 0640 /etc/himbo/llm.key
cat > "$UNIT" <<EOF
# Managed by himbo contrib/install-local-claude.sh
[Unit]
Description=himbo local model (llama-server, Anthropic Messages API on loopback)
After=network.target

[Service]
DynamicUser=yes
LoadCredential=llm.key:/etc/himbo/llm.key
Environment=LD_LIBRARY_PATH=/opt/himbo-llm
ExecStart=/opt/himbo-llm/llama-server -m $MODELS_DIR/$MODEL_FILE --alias $MODEL_ALIAS \\
  --host 127.0.0.1 --port $PORT --jinja -c $CTX -t $THREADS -np 1 --cache-reuse 256 \\
  --api-key-file \${CREDENTIALS_DIRECTORY}/llm.key
IPAddressAllow=localhost
IPAddressDeny=any
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
NoNewPrivileges=yes
ReadOnlyPaths=$MODELS_DIR
Nice=5
Restart=on-failure

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable himbo-llm.service >/dev/null 2>&1
systemctl restart himbo-llm.service
echo "   loading the model (can take a minute)…"
for _ in $(seq 1 180); do
  code="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/health" || true)"
  [[ "$code" == 200 ]] && break; sleep 2
done
[[ "$code" == 200 ]] || die "llama-server not healthy (journalctl -u himbo-llm)"
ok "listening on 127.0.0.1:$PORT"

say "Claude Code $CLAUDE_VERSION in /opt/himbo/claude"
rm -rf /opt/himbo/claude
npm install -g --silent --no-fund --no-audit --prefix /opt/himbo/claude "@anthropic-ai/claude-code@$CLAUDE_VERSION" >/dev/null
chown -R root:root /opt/himbo/claude; chmod -R go-w /opt/himbo/claude
/opt/himbo/claude/bin/claude --version | grep -q "$CLAUDE_VERSION" || die "claude did not install"
ok "$(/opt/himbo/claude/bin/claude --version)"

say "Agent config: engine = claude"
sed -i "/^$MARK\$/,\$d" "$CONF"
cat >> "$CONF" <<EOF
$MARK
engine = "claude"
claude_bin = "/opt/himbo/claude/bin/claude"
claude_base_url = "http://127.0.0.1:$PORT"
claude_model = "$MODEL_ALIAS"
claude_key_file = "/etc/himbo/llm.key"
EOF
grep -qx "$PORT" /etc/himbo/extra-ports 2>/dev/null || echo "$PORT" >> /etc/himbo/extra-ports
chmod 0644 /etc/himbo/extra-ports
reload_fence
ok "$CONF updated"

if [[ $SKIP_TEST -eq 0 ]]; then
  say "Test, as $AGENT_USER (on CPU the first answer can take several minutes)"
  start=$(date +%s)
  out="$(printf 'HIMBO_CALLER: user\nHow much free disk space is there on /? Answer in one sentence.' \
    | runuser -u "$AGENT_USER" -- env PYTHONPATH=/opt/himbo/src HOME="/var/lib/$AGENT_USER" \
      /usr/bin/python3 -P -m himbo --config "$CONF" agent 2>&1 | tail -5)" || true
  ok "$(( $(date +%s) - start ))s:"
  printf '%s\n' "$out" | sed 's/^/      /'
fi

say "Done"
cat <<EOF
On your machine, raise the wait in ~/.config/himbo/config.toml:
    [local]
    timeout = 1500
Back to the lite engine: sudo $0 --uninstall
EOF
