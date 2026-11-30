# How himbo works

himbo has three places. The design rule is simple: **what is not on the cloud side cannot leak from it.** Every other layer (proxy, hooks, sandbox, detectors, firewall) is there in case the one before it fails.

| Place | What runs there | What it holds |
|---|---|---|
| **Your machine** | `himbo`, the pseudonymized copy, the vault, the proxy and your `claude` CLI | Real files, your private dictionary, the pseudonym mapping while a session runs |
| **Anthropic** | The Claude model | Only pseudonymized requests |
| **Your server** | `himbo agent`, as a dedicated user, and a local model | Real data, logs, the GPU |

There are two ways to work:

- **`himbo`** (the default): the real Claude Code, interactive, in a pseudonymized copy of your whole repository, behind a local proxy that routes every message. Section 0.
- **`himbo run`**: one task on the files you pass, with a confirmation before anything is sent and no proxy. Sections 1 to 3.

## 0. `himbo`: Claude Code behind the proxy

```mermaid
sequenceDiagram
    autonumber
    actor U as You
    participant C as claude --restricted (in the copy)
    participant G as guard hook
    participant P as himbo proxy (127.0.0.1)
    participant L as local agent (server)
    participant A as Anthropic
    U->>C: types a message (real values)
    C->>P: POST /<secret>/v1/messages
    P->>P: route the typed message: policy rules, then the local classifier
    alt local (sensitive, or the classifier says so, or it fails)
        P->>L: the message, over SSH
        L-->>P: answer from real data
        P-->>C: answer, marked as local
        Note over P: later cloud requests carry a placeholder instead of this exchange
    else cloud
        P->>P: pseudonymize system, messages, tool results, tool definitions; refuse images; leak check
        P->>A: placeholders only
        A-->>P: streamed answer and tool calls (placeholders)
        P-->>C: text and reasoning restored while streaming; tool calls unchanged
        C->>G: Read / Edit / Bash on the copy
        G-->>C: allowed inside the copy; the file is filled in, pseudonymized, right before it is read
    end
    U->>P: /himbo:diff, /himbo:apply (answered locally)
    P->>U: restored patch, applied to your real tree when you ask
```

What each piece guarantees:

| Piece | Guarantee | How it is checked |
|---|---|---|
| The copy (`/tmp/himbo-*/mirror`, `0700`) | Every allowed file is listed under a pseudonymized name; sensitive files are not listed. Contents are written, pseudonymized and re-checked against the policy, at the moment Claude reads them. No real git history | Tests on the lazy copy, including a file that becomes a symlink to a secret after the session started |
| `claude --restricted` | Your user and project settings, plugins and MCP servers are ignored; `bypassPermissions` is refused; only the tools himbo names exist | Flags built in one place (`code.command`) |
| Claude Code's sandbox for Bash | Writes only in the copy; reads of your home, your real tree and himbo's session files denied by the OS; network: strict allowlist, every host denied, so there is no prompt to accept; no unsandboxed fallback | End-to-end test with the real CLI: reading the vault, `curl` and reading the real tree all fail, and the network block must say "deny list" or "not on the allow list", never "user denied" |
| Guard hook | File tools only inside the copy; unknown tools denied; a crashing hook blocks | Unit tests and mutation checks |
| Proxy | The only way out: a per-session secret path, only message and token-count requests carry a body, everything pseudonymized and leak-checked, images refused | Unit and HTTP tests, and the end-to-end test that checks that no real value reaches a fake Anthropic API |

The proxy also adds this machine's identifiers to the session dictionary when it starts (your user name, home directory, repository path, temporary directory), because Claude Code writes some of them into its own requests, for example in the sandbox description of the Bash tool.

Reasoning blocks are signed by the API and sent back by Claude Code on the next request. The proxy restores them for display, remembers the exact original, and sends the original back. If it does not have the original, it pseudonymizes the block anyway: a rejected signature is better than a real value leaving.

## 1. Routing: who decides where a task goes (`himbo run`)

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
| `~/.claude/projects/-private-tmp-himbo-*` | Claude Code's own transcript of a `himbo` session: what you typed and the restored answers, so real values | Until you delete it |
| `~/.local/state/himbo/audit.jsonl` (0600) | Metadata: when, which files, sizes, which tools, whether local_agent was used. **Never content** | Until you delete it |
| `~/.local/state/himbo/patches/` (0600) | Restored patches, so you can apply them later | Until you delete them |
| Server: journal | sshd logs the agent's logins; nftables logs dropped packets as `himbo-agent-drop:` | The system's retention |

## 6. What himbo does not protect against

- **Re-identification from context.** Pseudonymization is not anonymization.
- **Values your detectors cannot recognize.** Add them to your dictionary, or mark the files `sensitive`.
- **Your identity in front of Anthropic.** It is your account.
- **A compromised machine, or a compromised `claude` binary.** They are the trusted base.

See [SECURITY.md](../SECURITY.md) for how to report a problem.
