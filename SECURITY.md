# Security

## Reporting a vulnerability

Please **do not open a public issue**. Use GitHub's private vulnerability reporting (*Security → Report a vulnerability* on this repository) or write to sopkasr@gmail.com. Include what you did, what you expected and what leaked or was allowed. A fix or an answer comes as soon as possible: this is a personal project.

Especially interesting:
- any way for data to reach the cloud profile without being pseudonymized;
- any way for the cloud profile to read outside the mirror or to run commands;
- a `sensitive` file or task that ends up in the cloud;
- a restored patch that writes outside the tree.

## Threat model, in short

**Protects against**: your private data (identifiers, secrets, sensitive files) reaching a cloud model provider by accident, because an agent read the wrong file, a log ended up in context or a prompt included an address.

**Does not protect against**:
- **The provider knowing who you are.** You use your own account.
- **Re-identification from context** in what you do send. Pseudonymization is not anonymization.
- **Data the detectors cannot recognize.** Keep it out with `sensitive` rules.
- **A compromised local machine.** The mapping and the real data are there.
- **A malicious or compromised `claude` binary.** himbo relies on `--restricted` and on hooks being honored. The guard fails closed for unknown tools, but it cannot defend against the CLI itself.

**Layers**, from strongest to weakest:
1. What is not in the mirror cannot be read.
2. `claude --restricted` removes code-running tools and confines file tools.
3. The `PreToolUse` hook allows only listed tools and paths inside the mirror.
4. The residual detector check before anything is sent.
5. The optional local-LLM detector.
