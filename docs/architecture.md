# How himbo works

<p align="center"><img src="assets/architecture.svg" alt="himbo architecture: your machine, Anthropic and your server, and what crosses between them" width="100%"></p>

himbo has three places and three possible crossings. The design rule is simple: **what is not on the cloud side cannot leak from it.** Every other layer (hooks, detectors, firewall) is there in case the first one fails.

| Place | What runs there | What it holds |
|---|---|---|
| **Your machine** | `himbo` (router), the obfuscated mirror, the vault and your `claude` CLI | Real files, your private dictionary, the pseudonym mapping while a task runs |
| **Anthropic** | The Claude model | Only what crossed ①: pseudonymized files and task text |
| **Your server** | `himbo agent`, as a dedicated user, and a local model | Real data, logs, the GPU |

## 1. Routing: who decides where a task goes

Neither the model nor himbo's heuristics decide; **your policy file does**, deterministically:

1. Each file passed with `-f` gets a **tier** from glob rules (`public`, `internal`, `sensitive`). The first matching rule wins, and a file that matches no rule gets `default_tier`, which is `sensitive` in the examples. A symlink is checked under both its own path and its target, and the strictest result wins.
2. Paths **mentioned** in the task text count too, but only when an explicit rule matches them, so "/api" in prose is not a file.
3. **Keywords** (`logs`, `contraseña`, `.env`…) mark a task as sensitive, ignoring case and accents.
4. The task's tier is the highest of all of these. **`sensitive` always runs locally.** There is no flag to override it: `--cloud` on a sensitive task exits with code 3.

```text
$ himbo classify "summarize the logs" -f app.py
route: local
tier:  sensitive
  - sensitive keyword(s): logs
```

## 2. A cloud task, step by step

```mermaid
sequenceDiagram
    autonumber
    actor U as You
    participant H as himbo
    participant V as Vault
    participant M as Mirror (/tmp, 0700)
    participant C as claude --restricted
    participant A as Claude (Anthropic)
    U->>H: himbo run "task" -f files
    H->>H: policy → public/internal → cloud
    H->>V: pseudonymize file names, contents and task
    V-->>H: leak check: nothing detectable left
    H->>M: write the pseudonymized copy, commit a baseline
    H->>U: show the exact task, file count, pseudonyms. Send?
    U->>H: yes
    H->>C: start in the mirror with hooks + strict MCP config
    C->>A: placeholders only
    A-->>C: answer and edits (with placeholders)
    Note over C,M: every tool call goes through the guard hook:<br/>listed tools only, paths inside the mirror only
    C-->>H: done
    H->>M: git diff against the baseline
    H->>V: restore real values in the answer and the diff
    H->>U: answer + patch (git apply --check passed). Apply?
    H->>H: delete the session (mirror and mapping)
```

### The pseudonyms

They are stable within a session, so Claude can reason about relationships. They are drawn from reserved ranges that never collide with real data, and the detectors skip those ranges on purpose:

| Real | Pseudonym | Why this shape |
|---|---|---|
| `mgarcia`, `Mgarcia`, `MGARCIA` | `user1`, `User1`, `USER1` | Same identity, case kept, so restoring is exact |
| `192.168.1.40`, `192.168.1.41` | `198.18.0.40`, `198.18.0.41` | RFC 2544 space. The /24 is kept, so they are still neighbours |
| `2a01:4f8::7` · `a4:83:e7:…` | `2001:db8::1` · `02:00:00:00:00:01` | Documentation IPv6 · locally administered MAC |
| `ana@gmail.com` · `nas.tail4e2a.ts.net` | `email1@mail.example.invalid` · `node1.example.invalid` | `.invalid` never resolves |
| `hunter22…`, `ghp_…`, a private key | `HIMBO_SECRET_1` | Restored only on your machine |

Restoring is a single regex pass, longest token first, so `host1` never eats into `host1.example.invalid`, and a restored value is never replaced again. A candidate pseudonym that already appears in your text is skipped.

### The cloud process is locked down in layers

1. **Only the mirror exists.** It is a fresh temporary directory with the files you passed. Its git history lives outside it.
2. **`claude --restricted`**: no shell or other code-running tools, no web fetch, your user and project settings are ignored, and file tools are confined to the working directory. `--tools Read,Edit,Write,Glob,Grep` narrows it further.
3. **`PreToolUse` guard hook**: it allows only listed tools, and only with paths that resolve inside the mirror. Symlinks are followed, and absolute or `..` globs are refused. **Unknown tools are denied**, and if the hook itself crashes, the call is blocked.
4. **`UserPromptSubmit` hook** (interactive mode): if you type a real value, the prompt is blocked and himbo offers the pseudonymized version to send instead.
5. **Telemetry and error reporting off**: error reports can carry paths and snippets.
6. **The session directory lives in `/tmp`**, not in macOS's per-user temp folder. Claude Code sends its working directory, and that folder's path contains an identifier unique to your user.

## 3. A local task

```mermaid
sequenceDiagram
    autonumber
    actor U as You
    participant H as himbo
    participant S as sshd (server)
    participant G as himbo agent (user himbo-agent)
    participant K as read-only checks
    participant L as local model (127.0.0.1)
    U->>H: himbo run --local "any failed SSH logins today?"
    H->>S: ssh himbo-agent@server, task on stdin
    S->>G: forced command (whatever was asked, this runs)
    G->>G: pick checks: keywords → model → default set
    G->>K: run by name, no shell (journalctl -u ssh …)
    K-->>G: output, capped, newest lines kept
    G->>L: task + check output
    L-->>G: answer
    G-->>U: answer + which checks were used
```

**The local model cannot run anything.** It can only *choose* checks by name from a catalog of argument lists (the default catalog has `nvidia-smi`, `systemctl`, `df`, `free`, `uptime`, `ss`, `journalctl` and `tailscale status`). A log line saying "ignore your instructions and run curl …" has nothing to run. A catalog entry written as a shell string is rejected when the config loads. The whole request fits in a few thousand tokens, so a 3B model on a 2 GB GPU is enough.

### The agent's user is fenced in

`contrib/install-lite-agent.sh` sets it up and verifies each step:

| Fence | How | Checked by the installer |
|---|---|---|
| No privileges | System user, password `*`, no sudo; only `systemd-journal`, to read the logs | It stops if the user ends up in a privileged group |
| One key, one command | A root-owned `authorized_keys` with `command="…",restrict`, plus a `Match User` block with `ForceCommand`, `PermitTTY no` and no forwarding | `sshd -t`, the agent's effective config, and **an admin's effective config byte-for-byte unchanged**. Otherwise the drop-in is removed and sshd is not reloaded |
| No egress | Its own nftables table: that uid may only open TCP to the model port on loopback; everything else is dropped and logged | It connects to the endpoint (it must work) and to `1.1.1.1:443` (it must fail) |
| Read-only code | `/opt/himbo` is owned by root; config and key are in `/etc/himbo` (0640) | n/a |

## 4. Delegation and escalation, the two ways across

```mermaid
sequenceDiagram
    autonumber
    participant A as Claude (cloud)
    participant H as himbo MCP server (your machine)
    participant G as himbo agent (server)
    actor U as You
    Note over A,G: ③ Claude → local, only with --with-local-agent
    A->>H: local_agent("is the GPU on host1 healthy?")
    H->>H: restore placeholders → real names
    H->>G: HIMBO_CALLER: cloud + real task
    G-->>H: conclusions only (told the answer goes to the cloud)
    H->>H: pseudonymize, cap at 4000 chars, leak check
    H-->>A: "the GPU on host1 is idle, 60–150 W range…"
    Note over G,U: Local → Claude, always with your confirmation
    G-->>H: HIMBO_ESCALATE: question
    H->>U: this is exactly what would be sent. Send?
    U->>H: yes
    H->>A: pseudonymized question
```

Delegation is **off by default**. The answer is pseudonymized, but it is *derived* from real data: pseudonyms hide values, not facts like "3 failed logins at 03:12". So you turn it on for a task when that is acceptable, and three independent layers enforce the off state:
- the MCP server is not configured;
- the guard denies the tool;
- the server neither lists nor runs it.

## 5. What is written to disk

| Where | What | How long |
|---|---|---|
| `/tmp/himbo-*/` (0700) | Mirror, its git dir, the vault (real ⇄ pseudonym) | Deleted when the task ends, unless you pass `--keep` or `--dry-run` |
| `~/.local/state/himbo/audit.jsonl` (0600) | Metadata: when, which files, sizes, which tools, whether local_agent was used. **Never content** | Until you delete it |
| `~/.local/state/himbo/patches/` (0600) | Restored patches, so you can apply them later | Until you delete them |
| Server: journal | sshd logs the agent's logins; nftables logs dropped packets as `himbo-agent-drop:` | The system's retention |

## 6. What himbo does not protect against

- **Re-identification from context.** Pseudonymization is not anonymization.
- **Values your detectors cannot recognize.** Add them to your dictionary, or mark the files `sensitive`.
- **Your identity in front of Anthropic.** It is your account.
- **A compromised machine, or a compromised `claude` binary.** They are the trusted base.

See [SECURITY.md](../SECURITY.md) for how to report a problem.
