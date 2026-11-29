<p align="center">
  <img src="docs/assets/himbo.svg" width="220" alt="himbo logo: a pair of sunglasses">
</p>

<h1 align="center">himbo</h1>

<p align="center">
  <b>All of Claude's muscle. None of your secrets.</b><br>
  A privacy router for <a href="https://docs.claude.com/en/docs/claude-code">Claude Code</a>: your subscription does the heavy lifting on a pseudonymized copy, and your private data stays with your local models.
</p>

<p align="center">
  <a href="https://github.com/Iriansr/himbo/actions/workflows/ci.yml"><img src="https://github.com/Iriansr/himbo/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-3776ab" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/dependencies-0-brightgreen" alt="zero dependencies">
  <a href="LICENSE.md"><img src="https://img.shields.io/badge/license-PolyForm%20Noncommercial-f2b705" alt="License: PolyForm Noncommercial"></a>
  <img src="https://img.shields.io/badge/status-early%20(0.1)-orange" alt="status: early">
</p>

<p align="center">
  <a href="#what-claude-sees">Demo</a> ·
  <a href="#quickstart">Quickstart</a> ·
  <a href="#using-himbo">Usage</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#what-himbo-is-not">Limits</a> ·
  <a href="#faq">FAQ</a> ·
  <a href="README.es.md">Español</a>
</p>

---

You run a homelab, a small server for your friends or a box with a couple of GPUs. You want Claude's brains on it, but you don't want your users, IPs, hostnames, passwords and logs to end up in someone else's datacenter.

**himbo** sits at the threshold and decides, for every task:

- 🧠 **Cloud.** Your own `claude` CLI and subscription works on a **pseudonymized copy** of only the files the task needs. Its edits come back translated into your real values, as a patch you review.
- 🏠 **Local.** Anything sensitive goes to **your local model** (llama.cpp, LiteLLM…) with the real data, and never leaves. Not even obfuscated.

> **Why "himbo"?** A himbo is big, strong, kind and blissfully unaware. That is exactly what you want from a cloud model working on your infrastructure: all the muscle, and no idea who you are. 🕶️

## What Claude sees

<table>
<tr><th>What you have</th><th>What Claude sees</th></tr>
<tr><td>

```yaml
# backup job, owner Lucía (lucia@gmail.com)
target: nas-salon.tail4e2a.ts.net
source: mgarcia@192.168.1.40:/home/mgarcia/photos
gateway: 192.168.1.1
restic_password: Qm9v7Rk2LxTz8WpA4nVe
notify: https://ntfy.sh/casa-srv-alerts
```

</td><td>

```yaml
# backup job, owner Name1 (email1@mail.example.invalid)
target: node1.example.invalid
source: user1@198.18.0.40:/home/user1/photos
gateway: 198.18.0.1
restic_password: HIMBO_SECRET_1
notify: https://ntfy.sh/host1-alerts
```

</td></tr>
</table>

That is real output of `himbo pseudo` with the [example dictionary](examples/dictionary.toml). Notice what survives:

- **The structure**: `.40` and the gateway `.1` are still in the same subnet.
- **The identity of each thing**: `user1` is the same user everywhere, and their home directory is still `/home/user1`.
- **The meaning**: it is still clearly a restic password.

Claude can still reason about all of it. When it answers or edits, `user1` turns back into `mgarcia` on your machine. The mapping never leaves it.

## Features

- **🚦 Deterministic routing.** Path rules and keywords decide, never the model: to classify data you have to see it. Unknown files default to `sensitive`.
- **🪞 Obfuscated mirror.** Claude works on a temporary pseudonymized copy of exactly the files you pass, file names included. Nothing else on your disk exists for it.
- **🔁 Reversible pseudonyms.** They are stable across a session, keep case and subnets, and avoid colliding with your text. Claude's diff is translated back and checked with `git apply --check`.
- **🔒 Locked-down Claude Code.** The mirror runs `claude --restricted` (no shell, no web), plus a guard hook that only allows listed tools inside the mirror, and **fails closed** for anything unknown.
- **🧯 A leak check before sending.** After pseudonymizing, every detector runs again. If anything is still flagged, nothing is sent.
- **🤝 Two-way delegation.**
  - Claude can ask your local agent about the real system through an MCP tool, and gets the answer back pseudonymized. This is **off by default** and enabled per task with `--with-local-agent`.
  - The local agent can ask Claude for help, but only after you see exactly what would be sent.
- **🏠 A local agent that cannot be talked into anything.** It picks read-only checks by name from a fixed catalog and summarizes them with a small local model. The model never writes a command. It comes with a one-step installer for a fenced-in user.
- **🕵️ Optional second opinion.** A *local* LLM can flag names and identifiers your dictionary does not know.
- **📜 Metadata-only audit log.** It records who, when and which files, never the content.
- **🪶 Zero dependencies.** Python standard library only. There is less supply chain to trust in a privacy tool.

## Quickstart

You need Python ≥ 3.11, git, and [Claude Code](https://docs.claude.com/en/docs/claude-code) logged in with your own account (Pro, Max or API).

```bash
pipx install git+https://github.com/Iriansr/himbo
mkdir -p ~/.config/himbo
curl -fsSLo ~/.config/himbo/config.toml     https://raw.githubusercontent.com/Iriansr/himbo/main/examples/config.toml
curl -fsSLo ~/.config/himbo/dictionary.toml https://raw.githubusercontent.com/Iriansr/himbo/main/examples/dictionary.toml
$EDITOR ~/.config/himbo/dictionary.toml   # the names, users and hosts only you know are yours
$EDITOR ~/.config/himbo/config.toml       # your paths, and your local agent
```

Your first three commands, none of which sends anything:

```bash
himbo pseudo scripts/backup.sh                                # 👀 exactly what Claude would see
himbo classify "make it retry 3 times" -f scripts/backup.sh   # 🚦 where it would go, and why
himbo run --dry-run "make it retry 3 times" -f scripts/       # 🪞 build the mirror, then stop
```

## Using himbo

### The interface

himbo is a **command-line tool**. You use it instead of typing `claude` directly whenever private data could be involved. There is no daemon and no server on your machine: each `himbo run` is one task, from start to finish.

| Command | What it does | Sends anything? |
|---|---|---|
| `himbo run "task" -f FILES` | Routes the task. On the cloud route, it runs Claude on the obfuscated mirror and brings back the answer and a patch | Only after showing you what is sent and asking |
| `himbo run -i "task" -f FILES` | Same, but opens the normal **interactive Claude Code** inside the mirror | Same |
| `himbo run --local "task"` | Straight to your local agent: real data, real answer, nothing leaves | No (only to your server) |
| `himbo classify "task" -f FILES` | Shows the route and the tier, and why | No |
| `himbo pseudo FILE` | Prints the pseudonymized version Claude would see | No |
| `himbo scan [--fail] FILES` | Lists what would be pseudonymized; `--fail` for a pre-commit hook | No |
| `himbo agent` | The lite local agent. **It runs on your server** as a forced SSH command; you do not call it directly | n/a |

### A cloud task, start to finish

```text
$ himbo run "make it retry 3 times when the NAS is unreachable" -f scripts/backup.sh
himbo: route=cloud tier=internal
  - 1 file(s), highest tier internal

1 file(s), 276 bytes, 6 pseudonym(s). Task as sent:
  make it retry 3 times when the NAS is unreachable

Send to Claude? [y/N] y

I wrapped the restic call in a retry loop (3 attempts, 30 s apart) that only
runs the notification when the backup succeeds. The target is still user1's
NAS at node1.example.invalid…        ← shown to you as: mgarcia's NAS at nas-salon.tail4e2a.ts.net

Proposed changes (patch at ~/.local/state/himbo/patches/5ebbe43df3cd.patch):
 scripts/backup.sh |   12 ++++++++++--
 1 file changed, 10 insertions(+), 2 deletions(-)
Apply to ~/code/homelab? [y/N] y
himbo: applied. Review with git diff before committing.
```

What happened:
1. himbo decided the route (here, cloud).
2. It showed you exactly what would leave, and asked.
3. Claude worked on `user1` and `node1.example.invalid`.
4. You got the answer and the patch back with `mgarcia` and your real host.

If you say no to applying, the patch stays in `~/.local/state/himbo/patches/` and you can apply it later with `git apply <file>`. Use `-y` to skip the "Send?" question in scripts, and `--apply` or `--no-apply` to decide about the patch up front.

### Interactive mode

`himbo run -i "let's harden the firewall role" -f roles/firewall` opens Claude Code as you know it, but inside the mirror:

- **Claude sees and writes placeholders** (`user1`, `198.18.0.40`…), and so do you inside that session. The translation back happens when you exit, in the patch.
- **If you type a real value**, the prompt hook stops the message before it is sent and offers you the same text with the session's placeholders. Copy that instead.
- There is no shell and no web, and only the files you passed exist: that is the point.
- **When you exit** (`/exit` or Ctrl-D), himbo collects the changes and asks whether to apply the restored patch, as in the non-interactive mode.

### Local tasks, refusals and delegation

```text
$ himbo run --local "any failed SSH logins today?"
himbo: route=local tier=public
Two failed public-key attempts today, both for a known admin key that is not
authorized on this server; no other failures.

[himbo agent: checks ssh_log (keywords)]
```

A sensitive task never goes to the cloud, not even with `--cloud` (exit code 3):

```text
$ himbo run "check this" -f .env --cloud
himbo: refused: this task is sensitive and sensitive data never leaves this machine
  - file ~/code/homelab/.env: sensitive (rule */.env*)
```

Let Claude ask your server about the real system, only for this task (see [delegation](docs/architecture.md#4-delegation-and-escalation-the-two-ways-across)):

```bash
himbo run --with-local-agent "is the GPU power limit in group_vars sensible for the installed card?" -f group_vars/all.yml
```

### `himbo run` options

| Option | Effect |
|---|---|
| `-f FILES` | Files or directories the task needs (directories follow `.gitignore`). Only these end up in the mirror |
| `--root DIR` | The tree those files belong to (default: the git top level, or the current directory) |
| `--cloud` / `--local` | Force a route. `--cloud` is still refused for sensitive tasks |
| `-i` | Interactive Claude Code inside the mirror |
| `--with-local-agent` | Let Claude ask your local agent for this task (off by default) |
| `-y` | Do not ask before sending (for scripts) |
| `--apply` / `--no-apply` | Apply the restored patch without asking, or only save it |
| `--dry-run` | Build the mirror and stop. Nothing is sent and the local agent is not called |
| `--keep` | Keep the session directory afterwards. **It contains the mapping**: delete it when you are done |

Exit codes: `0` ok, `1` error (nothing sent if it happened before sending), `3` refused by policy.

## How it works

<p align="center"><img src="docs/assets/architecture.svg" alt="himbo architecture: your machine, Anthropic and your server, and what crosses between them" width="100%"></p>

The full walkthrough, with sequence diagrams for every flow, is in **[docs/architecture.md](docs/architecture.md)**. In short:

1. **Routing.** Each file gets a tier from glob rules (first match wins; unknown files get `default_tier`). A task's tier is the highest of its files, the paths it mentions and its keywords. Sensitive tasks always run locally.
2. **Mirror.** A temporary `0700` directory under `/tmp`, holding pseudonymized copies of the files. Its git history lives outside it, so Claude never sees it.
3. **Cloud profile.** Your `claude`, started in the mirror with:
   - `--restricted`: code-running tools and web fetch are removed, your user and project settings are ignored, and file tools are confined to the mirror;
   - `--strict-mcp-config`: only himbo's MCP server, and only when you enable `local_agent` for the task;
   - `--settings`: three hooks:
     - **guard**: an allowlist of tools, and paths only inside the mirror; unknown tools are denied;
     - **prompt**: blocks a prompt that contains identifying data and offers the pseudonymized version;
     - **audit**: writes the metadata-only log;
   - telemetry and error reporting turned off.
4. **Delegation.**
   - **Claude → local** (opt-in, `--with-local-agent`). Claude calls `local_agent` with placeholders. himbo restores them, runs your agent and pseudonymizes the answer, which is capped and refused if a detector still fires.
   - **Local → Claude.** The agent prints `HIMBO_ESCALATE: question`. himbo pseudonymizes it, shows it to you and only sends it if you say yes.
5. **Patch.** Claude's edits are diffed, the pseudonyms are restored, and `git apply --check` runs against your real tree. You decide whether to apply it.

### What gets pseudonymized

| Kind | Example | Becomes |
|---|---|---|
| 📖 Your dictionary | `Martín García`, `mgarcia`, `casa-srv` | `Name1`, `user1`, `host1`. Case is kept, accents are ignored |
| 🌐 IPv4 | `192.168.1.40` | `198.18.0.40` (RFC 2544 space, subnets kept) |
| 🌐 IPv6 · MAC | `2a01:4f8::7` · `a4:83:e7:…` | `2001:db8::1` · `02:00:00:00:00:01` |
| ✉️ Email · internal hosts | `ana@gmail.com` · `nas.tail4e2a.ts.net` | `email1@mail.example.invalid` · `node1.example.invalid` |
| 🔑 Secrets | API keys (`sk-`, `ghp_`, `hf_`, `tskey-`, `AKIA`…), JWTs, private keys, password hashes, `password=…` values, high-entropy strings | `HIMBO_SECRET_1` |
| 🕵️ Optional, flagged by your local LLM | names, addresses and IDs your dictionary misses | `term1` |

Left alone, so Claude can still work: loopback addresses, version numbers, timestamps, git SHAs, sha256 digests, `${VARIABLES}` and placeholders.

## Configure

One TOML file; see [`examples/config.toml`](examples/config.toml).

```toml
[policy]
default_tier = "sensitive"     # files that match no rule never leave
default_route = "local"        # tasks with no files and no sensitive signal
confirm_cloud = true           # show what is sent, and ask

[policy.keywords]
sensitive = ["logs", "password", "contraseña", ".env", "backup"]

[[policy.paths]]               # first match wins: sensitive rules first
glob = "*/.env*"
tier = "sensitive"
[[policy.paths]]
glob = "~/code/homelab/*"
tier = "internal"

[local]
command = ["ssh", "-T", "himbo-agent@server"]
```

> 🔐 **Your dictionary is literally the list of what identifies you.** Keep it out of every repository, and use [`scripts/pre-commit`](scripts/pre-commit) to stop its terms from slipping into a commit.

### The local agent

`local.command` is anything that reads a task on stdin and prints an answer. The recommended setup is SSH to your server, with a dedicated user whose key can only run the agent. There are two agents:

| | **Lite agent** (`himbo agent`) | **Full agent** ([`contrib/himbo-agent`](contrib/himbo-agent)) |
|---|---|---|
| How | Picks read-only checks **by name** from a fixed catalog, runs them without a shell, and asks your model to answer from their output | Claude Code against your local model (`ANTHROPIC_BASE_URL`), with read-only tools |
| The model can run commands? | **No.** It can only choose check names | Only the read-only allowlist |
| Model needed | Small: a 3B model on a 2 GB GPU works (OpenAI-compatible API, e.g. OpenWebUI or llama.cpp) | At least 64k context and good tool calling (Qwen3-Coder, gpt-oss) |
| Status | **Tested on a real server** | First version, not yet tested against a local model |

Install the lite agent on the server in one step (run it with sudo; `--uninstall` reverts everything):

```bash
sudo contrib/install-lite-agent.sh --pubkey you.pub --model qwen2.5-3b --key-file openwebui.key
```

It creates a `himbo-agent` user with no password and no sudo, in `systemd-journal` so it can read logs. Then:
- **SSH**: your key can only run the agent (forced command, no tty, no forwarding). The installer only keeps the sshd change if an admin's effective config stays byte-for-byte the same.
- **Firewall**: that user can only reach the model port on loopback.
- **Verification**: it checks all of the above before finishing.

Then point himbo at it:

```toml
[local]
command = ["ssh", "-T", "-o", "BatchMode=yes", "himbo-agent@your-server"]
```

```bash
$ echo "how is the GPU?" | ssh himbo-agent@your-server     # what himbo does for you
The GPU is idle: 10 MiB of 2 GiB used, 13 W of a 60–150 W range.

[himbo agent: checks gpu, gpu_processes (keywords)]
```

## What himbo is not

Honesty is a feature of a privacy tool. Read this before trusting it.

- **Pseudonymization is not anonymization.** It removes the values it detects. Context, structure or the content itself can still identify you. If something must not leave, mark it `sensitive`: then nothing leaves.
- **Detectors miss things**: free-text names not in your dictionary, low-entropy secrets with no keyword, formats nobody anticipated. The local LLM pass reduces this; it does not eliminate it.
- **Anthropic still knows who you are.** It is your account, and Claude Code attaches account details such as your email to requests. himbo hides your data, not your identity.
- **When you enable `local_agent`, its answers go to the cloud**, pseudonymized and capped. Pseudonyms hide values, not facts ("3 failed logins at 03:12"), and they are derived from real data. That is why it is off by default: enable it per task, only when you are fine with that, and configure your agent to answer with conclusions.
- **Hooks are the second layer.** The first one is that the cloud process only has the mirror. Rerun the tests after upgrading Claude Code.
- **While a task runs, the mapping is on disk** in a `0700` session directory, which is deleted afterwards (unless you pass `--keep` or `--dry-run`).
- macOS and Linux only, and early software. Tested so far: the cloud side against the real Claude Code CLI, and the lite agent on one real server (Ubuntu 24.04, OpenWebUI, a 3B model). The full Claude Code local agent has not yet been tested against a local model.

## FAQ

<details>
<summary><b>Does it work with a Pro or Max subscription?</b></summary>

Yes. himbo runs the official `claude` CLI that you already use, logged in with your own account. It never reads, copies or forwards your credentials, and it does not intercept or modify Claude Code's traffic: it only chooses which files Claude can see and which flags it starts with. Check Anthropic's terms for your plan yourself.
</details>

<details>
<summary><b>Can I use it without a local model?</b></summary>

Yes. Without `local.command`, sensitive tasks stop with a clear error instead of going anywhere, and everything else goes through the pseudonymized mirror. That alone is useful.
</details>

<details>
<summary><b>Which local models and servers?</b></summary>

Anything Claude Code can talk to through `ANTHROPIC_BASE_URL`: llama.cpp's `llama-server`, or LiteLLM in front of llama.cpp, vLLM, Ollama… The optional detector only needs an OpenAI-compatible `/v1/chat/completions` endpoint.
</details>

<details>
<summary><b>What if Claude guesses that <code>198.18.0.40</code> was <code>192.168.1.40</code>?</b></summary>

Then it has learnt that you use a private /24 network, like most of the planet. Pseudonyms keep structure on purpose. Whatever must not be inferable should be `sensitive`.
</details>

<details>
<summary><b>Why not a proxy that rewrites all API traffic?</b></summary>

It would cover more, but it would mean intercepting the traffic of a subscription client. The pseudonym translation would also have to work across streamed chunks and tool calls. The mirror is simpler, testable and transparent: you can look at it with `--dry-run`.
</details>

## Development

```bash
python3 -m unittest discover -s tests -v   # fake claude + fake local agent, no network
```

Every guard has a test that fails if the guard is removed. See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

## License

[PolyForm Noncommercial 1.0.0](LICENSE.md): free to use, modify and share for any **noncommercial** purpose, including personal use, research, education, and charities and public institutions. For commercial use, write to sopkasr@gmail.com.

himbo is not affiliated with or endorsed by Anthropic. "Claude" and "Claude Code" are trademarks of Anthropic.
