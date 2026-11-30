<p align="center">
  <img src="docs/assets/himbo-mascot.svg" width="168" alt="himbo mascot: a violet pixel character with sunglasses and a six-pack">
</p>

<h1 align="center">himbo</h1>

<p align="center">
  <b>All of Claude's muscle. None of your secrets.</b><br>
  A privacy layer for <a href="https://docs.claude.com/en/docs/claude-code">Claude Code</a>: Claude works on a pseudonymized copy of your files, and what is private stays on your machine or goes to your own local model.
</p>

<p align="center">
  <a href="https://github.com/Iriansr/himbo/actions/workflows/ci.yml"><img src="https://github.com/Iriansr/himbo/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-3776ab" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/dependencies-0-brightgreen" alt="zero dependencies">
  <a href="LICENSE.md"><img src="https://img.shields.io/badge/license-PolyForm%20Noncommercial-f2b705" alt="License: PolyForm Noncommercial"></a>
  <img src="https://img.shields.io/badge/status-early-orange" alt="status: early">
</p>

<p align="center">
  <a href="#what-it-looks-like">Screenshots</a> ·
  <a href="#quickstart">Quickstart</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#local-agent">Local agent</a> ·
  <a href="#limits">Limits</a> ·
  <a href="#faq">FAQ</a> ·
  <a href="README.es.md">Español</a>
</p>

---

You run a homelab, a small server for friends or a box with a couple of GPUs. You want Claude Code on it, but you do not want your users, IP addresses, hostnames, passwords and logs to leave your machine.

Run `himbo` instead of `claude`. You get the real Claude Code, with its interface, commands and shortcuts, but:

- Claude works in a **pseudonymized copy** of your repository. `mgarcia` is `user1` to Claude, `192.168.1.40` is `198.18.0.40`, and sensitive files are not there at all.
- **You read real values.** Claude's answers are translated back as they stream in.
- **Every message is routed on its own.** Messages that need private data are answered by your local model and never reach the cloud.
- **Everything that leaves goes through one local proxy**, which pseudonymizes it again and checks it before sending.

## What it looks like

These screenshots are from a real session on a demo repository with made-up data.

**Claude reads a file and answers. You see the real names.** Claude received `user2@node1.example.invalid`; the proxy restored `mgarcia@nas-salon.tail4e2a.ts.net` on the way back. The status line shows the route, the reason and what has been sent so far.

<p align="center"><img src="docs/assets/screenshots/cloud-turn.png" width="820" alt="A cloud turn: Claude explains a script and the answer shows the real user and host names"></p>

**Claude edits the file, on placeholders.** The edit view shows what Claude actually works with: `user2`, `Name1`, `host1`, `node1.example.invalid`. Its explanation underneath is restored for you.

<p align="center"><img src="docs/assets/screenshots/claude-edits-placeholders.png" width="820" alt="Claude edits the pseudonymized copy; the diff shows placeholders, the explanation shows real values"></p>

**`/himbo:diff` shows the same change with your real values.** It is answered on your machine; nothing is sent. `/himbo:apply` applies it to your repository, or himbo asks when you exit.

<p align="center"><img src="docs/assets/screenshots/himbo-diff.png" width="820" alt="The /himbo:diff command shows the restored patch with real names, emails and hosts"></p>

**`/himbo:why` shows where a message would go, and why, without sending it.** Messages about logs, passwords and other sensitive topics stay local.

<p align="center"><img src="docs/assets/screenshots/himbo-why.png" width="820" alt="The /himbo:why command explains that a message about logs would stay local"></p>

## What Claude sees

| What you have | What Claude sees |
|---|---|
| `# backup job, owner Lucía (lucia@gmail.com)` | `# backup job, owner Name1 (email1@mail.example.invalid)` |
| `target: nas-salon.tail4e2a.ts.net` | `target: node1.example.invalid` |
| `source: mgarcia@192.168.1.40:/home/mgarcia/photos` | `source: user1@198.18.0.40:/home/user1/photos` |
| `gateway: 192.168.1.1` | `gateway: 198.18.0.1` |
| `restic_password: Qm9v7Rk2LxTz8WpA4nVe` | `restic_password: HIMBO_SECRET_1` |

That is the output of `himbo pseudo` with the [example dictionary](examples/dictionary.toml). The structure survives: `.40` and the gateway `.1` are still in the same subnet, `user1` is the same user everywhere, and it is still clearly a restic password. Claude can reason about all of it. The mapping back to real values never leaves your machine.

## Quickstart

You need macOS or Linux, Python 3.11 or newer, git, and [Claude Code](https://docs.claude.com/en/docs/claude-code) logged in with your own account (Pro, Max or API).

```bash
pipx install git+https://github.com/Iriansr/himbo
mkdir -p ~/.config/himbo
curl -fsSLo ~/.config/himbo/config.toml     https://raw.githubusercontent.com/Iriansr/himbo/main/examples/config.toml
curl -fsSLo ~/.config/himbo/dictionary.toml https://raw.githubusercontent.com/Iriansr/himbo/main/examples/dictionary.toml
$EDITOR ~/.config/himbo/dictionary.toml   # the names, users and hosts that identify you
$EDITOR ~/.config/himbo/config.toml       # which paths are internal or sensitive, and your local agent
```

Check what Claude would see before sending anything:

```bash
himbo pseudo scripts/backup.sh           # the pseudonymized version of a file
himbo classify "make it retry" -f scripts/backup.sh   # where a task would go, and why
```

Then, inside your repository:

```bash
himbo
```

Claude Code asks whether you trust the folder on every session: the pseudonymized copy is a new folder each time.

### In a session

Use Claude Code as usual. himbo adds these commands. They are answered on your machine and never sent:

| Command | What it does |
|---|---|
| `/himbo:why <message>` | Shows the route a message would take, and why |
| `/himbo:local <message>` | Sends the message to your local agent only |
| `/himbo:cloud <message>` | Sends it to Claude. Still kept local if it is sensitive |
| `/himbo:diff` | Shows Claude's changes with your real values |
| `/himbo:apply` | Applies those changes to your repository |

The status line shows the route of the last message, why, how much has been sent, how many pseudonyms are in use, and how many files Claude has changed. When you exit, himbo asks whether to apply unapplied changes; if you say no, the patch is saved in `~/.local/state/himbo/patches/`.

To continue later, run `himbo` again. Do not use the `claude --resume` line that Claude Code prints on exit: that would talk to Anthropic directly, without himbo.

### Other commands

| Command | What it does |
|---|---|
| `himbo` | Claude Code behind the proxy, as above |
| `himbo run "task" -f FILES` | One task, without the interactive interface. Shows what will be sent, asks, and returns the answer and a patch |
| `himbo run --local "task"` | Straight to your local agent |
| `himbo chat` | A simpler line-based chat with the same per-message routing |
| `himbo classify "task" -f FILES` | The route and the reason, without sending anything |
| `himbo pseudo FILE` | The pseudonymized version of a file |
| `himbo scan [--fail] FILES` | What would be pseudonymized. `--fail` makes it usable as a pre-commit hook |
| `himbo agent` | The local agent. It runs on your server, behind SSH |

## How it works

```text
 you ── Claude Code (real, unmodified) ── working directory: pseudonymized copy of your repo
                │
                │ every API request (ANTHROPIC_BASE_URL)
                ▼
        himbo proxy, on 127.0.0.1 with a per-session secret path
          · routes the message you typed: policy rules, then your local model
          · pseudonymizes everything again, refuses images, leak-checks
          · restores the streamed answer for you
                ├──▶ api.anthropic.com          (placeholders only)
                └──▶ your local agent over SSH  (real data, never leaves your network)
```

Each layer assumes the one before it can fail.

1. **Pseudonymized copy.** Claude Code runs in a temporary `0700` directory under `/tmp` that lists your allowed files under pseudonymized names. Contents are filled in, pseudonymized and checked against the policy again, at the moment Claude reads them. Files the policy marks sensitive are not listed at all. Your real git history is not there.
2. **`claude --restricted`.** Your user and project settings, plugins and MCP servers are ignored. Only himbo's settings apply, and `bypassPermissions` is refused.
3. **Sandboxed Bash.** Commands run in Claude Code's sandbox. They can write only in the copy, cannot read your home directory, your real repository or himbo's session files, and have no network: every host is denied by policy, so no permission prompt can open it, and there is no unsandboxed fallback. You approve each command as usual.
4. **Guard hook.** File tools only work inside the copy. Unknown tools are denied, and if the hook itself fails, the call is blocked.
5. **The proxy.** It is the only way out. It refuses requests without the session's secret path, and the only requests with a body it forwards are messages and token counts. For each message request:
   - **Routing.** The message you typed is checked against your policy: sensitive keywords keep it local. Messages the rules do not settle are classified by your local model, never by the cloud one. If the classifier does not answer, the message stays local. Local answers come back into the same conversation and are replaced by a placeholder in every later request to the cloud.
   - **Pseudonymizing.** System prompt, messages, tool results and tool definitions, including paths of your machine that Claude Code itself writes into them. Then every detector runs again, and if anything is still flagged, the request is not sent.
   - **Restoring.** Text and visible reasoning are translated back while streaming, without splitting a placeholder across two chunks. Tool calls are left as they are, because they must match the copy. The model's signed reasoning is sent back exactly as it was written.

The single-task mode (`himbo run`) works differently: a copy of only the files you pass, no Bash, no proxy, and a confirmation before anything is sent. It is described step by step in [docs/architecture.md](docs/architecture.md).

### What gets pseudonymized

| Kind | Example | Becomes |
|---|---|---|
| Your dictionary | `Martín García`, `mgarcia`, `casa-srv` | `Name1`, `user1`, `host1`. Case is kept, accents are ignored |
| This machine | your user name, home directory, repository path | `user1`, `path1` |
| IPv4 | `192.168.1.40` | `198.18.0.40`, in the RFC 2544 range, with subnets kept |
| IPv6, MAC | `2a01:4f8::7`, `a4:83:e7:…` | `2001:db8::1`, `02:00:00:00:00:01` |
| Email, internal hosts | `ana@gmail.com`, `nas.tail4e2a.ts.net` | `email1@mail.example.invalid`, `node1.example.invalid` |
| Secrets | API keys (`sk-`, `ghp_`, `hf_`, `tskey-`, `AKIA`…), JWTs, private keys, password hashes, `password=…` values, high-entropy strings | `HIMBO_SECRET_1` |
| Optional: flagged by your local model | names, addresses and IDs your dictionary misses | `term1` |

Left alone so Claude can still work: loopback addresses, version numbers, timestamps, git SHAs, sha256 digests and `${VARIABLES}`.

## Configure

One TOML file; see [`examples/config.toml`](examples/config.toml).

```toml
[policy]
default_tier = "sensitive"     # files that match no rule are never shown to Claude

[policy.keywords]
sensitive = ["logs", "password", "contraseña", ".env", "backup"]

[[policy.paths]]               # first match wins: put sensitive rules first
glob = "*/.env*"
tier = "sensitive"
[[policy.paths]]
glob = "~/code/homelab/*"
tier = "internal"

[local]
command = ["ssh", "-T", "-o", "BatchMode=yes", "himbo-agent@your-server"]
```

Your dictionary is the list of what identifies you. Keep it out of every repository, and use [`scripts/pre-commit`](scripts/pre-commit) to stop its terms from reaching a commit.

## Local agent

`local.command` is any program that reads a message on stdin and prints an answer. The recommended setup is SSH to your server, as a dedicated user whose key can only run the agent. It has two engines:

| | Lite engine (default) | Claude Code engine |
|---|---|---|
| How it works | Picks read-only checks by name from a fixed catalog, runs them without a shell and asks a small model to answer from their output | The real Claude Code on the server, pointed at your local model (llama.cpp's `llama-server` speaks the Anthropic Messages API) |
| What the model can run | Nothing. It only chooses check names | A read-only allowlist (`journalctl`, `systemctl status`, `nvidia-smi`, `df`…). The agent's own key and config are denied |
| Model | A 3B model on a 2 GB GPU is enough | Needs about 64k context and reliable tool calling, for example Qwen3-Coder-30B-A3B or gpt-oss-20b |
| Installer | `contrib/install-lite-agent.sh` | `contrib/install-local-claude.sh`, after the lite one |
| Tested | On a real server (Ubuntu 24.04, OpenWebUI, a 3B model) | With the real Claude Code against a scripted model; not yet with a real local model |

The lite engine also classifies messages for the proxy: it answers with one word, LOCAL or CLOUD, in a few seconds.

Install it on the server (run with sudo; `--uninstall` reverts everything):

```bash
sudo contrib/install-lite-agent.sh --pubkey you.pub --model qwen2.5-3b --key-file openwebui.key
```

The installer creates a `himbo-agent` user with no password and no sudo, in `systemd-journal` so it can read logs, and checks each fence before finishing:

- **SSH.** Your key can only run the agent: forced command, no tty, no forwarding. The sshd change is kept only if an administrator's effective configuration stays exactly the same.
- **Firewall.** That user can only reach the model port on loopback; everything else is dropped and logged.

For the Claude Code engine, `contrib/install-local-claude.sh` then installs pinned, checksum-verified builds of llama.cpp, the model and Claude Code, and runs the model as a sandboxed service that can only talk to localhost.

```bash
$ echo "how is the GPU?" | ssh himbo-agent@your-server
The GPU is idle: 10 MiB of 2 GiB used, 13 W of a 60–150 W range.

[himbo agent: checks gpu, gpu_processes (keywords)]
```

## What is written to disk

| Where | What | How long |
|---|---|---|
| `/tmp/himbo-*/` (`0700`) | The pseudonymized copy, the mapping between real values and placeholders, session state | Deleted when you exit |
| `~/.claude/projects/-private-tmp-himbo-*` | Claude Code's own transcript of the session. It contains what you typed and the restored answers, so **real values** | Until you delete it |
| `~/.local/state/himbo/audit.jsonl` (`0600`) | Metadata: when, sizes, routes, tools. Never content | Until you delete it |
| `~/.local/state/himbo/patches/` (`0600`) | Restored patches you did not apply | Until you delete them |

## Limits

- **Pseudonymization is not anonymization.** It replaces the values it detects. Context and content can still identify you. If something must not leave, mark it sensitive: then nothing about it leaves.
- **Detectors miss things**: names that are not in your dictionary, low-entropy secrets with no keyword, unusual formats. The optional local-model detector reduces this; it does not eliminate it.
- **Anthropic still knows who you are.** It is your account. himbo hides your data, not your identity.
- **Local answers are derived from real data.** They are never sent to the cloud by the proxy, but if you enable `--with-local-agent` in `himbo run`, Claude may ask your agent and receive pseudonymized conclusions. That is off by default.
- **Claude works on a copy.** Dependencies that are not in git (`node_modules`, virtual environments), services and your git history are not available, so builds and integration tests may not run there. Edits show placeholders; `/himbo:diff` shows them with real values.
- **Images and documents are refused**, because they cannot be pseudonymized.
- **The welcome logo is Claude Code's.** himbo changes the colours, spinner text, tips and status line through Claude Code's own settings, and does not modify Claude Code.
- macOS and Linux only. Early software: upgrade Claude Code and rerun the tests.

## FAQ

<details>
<summary><b>Does it work with a Pro or Max subscription?</b></summary>

Yes. himbo starts the official `claude` CLI that you already use, logged in with your own account, and points it at a proxy on your machine with `ANTHROPIC_BASE_URL`. The proxy forwards Claude Code's requests to `api.anthropic.com` with the same credentials header, after pseudonymizing their content. It never stores your credentials. Check Anthropic's terms for your plan yourself.
</details>

<details>
<summary><b>Can I use it without a local model?</b></summary>

Yes. Without `local.command`, messages are routed by your policy rules only, and sensitive ones get a short local reply instead of an answer. Everything else still goes through the pseudonymized copy and the proxy.
</details>

<details>
<summary><b>What if Claude guesses that <code>198.18.0.40</code> was <code>192.168.1.40</code>?</b></summary>

Then it has learnt that you use a private /24 network, like most people. Placeholders keep structure on purpose. Whatever must not be inferable should be marked sensitive.
</details>

<details>
<summary><b>Why a copy and a proxy, and not just one of them?</b></summary>

With only a proxy, a single detection miss leaks a real value. With the copy, real values are not even in the process Claude Code runs in, and the proxy pseudonymizes and checks everything a second time. The copy also keeps your real git history and sensitive files out of reach.
</details>

## Development

```bash
python3 -m unittest discover -s tests -v                # no network, no account
HIMBO_E2E=1 python3 -m unittest discover -s tests -v    # also runs the real Claude Code, against fake APIs
```

Every protection has a test that fails if it is removed. The end-to-end tests run the real Claude Code CLI against a fake Anthropic API that records everything it receives, and check that no real value arrives. See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

## License

[PolyForm Noncommercial 1.0.0](LICENSE.md): free to use, modify and share for any noncommercial purpose, including personal use, research, education, and charities and public institutions. For commercial use, write to sopkasr@gmail.com.

himbo is not affiliated with or endorsed by Anthropic. "Claude" and "Claude Code" are trademarks of Anthropic.
