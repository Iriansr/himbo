# Contributing

Thanks for wanting to help. Issues and pull requests are welcome, in English or Spanish.

## Setup

```bash
python3 -m unittest discover -s tests -v    # Python >= 3.11, no dependencies
HIMBO_E2E=1 python3 -m unittest discover -s tests -p 'test_local_claude_e2e.py'   # also the real Claude Code against a fake local model
ln -s ../../scripts/pre-commit .git/hooks/pre-commit
export HIMBO_DICTIONARY=~/.config/himbo/dictionary.toml
```

The pre-commit hook stops commits that contain a term from **your** private dictionary. Never put real names, hosts, addresses or keys in tests or examples: use made-up ones (`mgarcia`, `casa-srv`, `192.168.1.40`).

## Rules for changes

- **No runtime dependencies.** Fewer dependencies means less supply chain to trust in a privacy tool.
- **New behavior comes with a test, and the test must fail if the behavior is removed.** For anything that guards data (detectors, guard, mirror, routing), add the case that would leak.
- **Fail closed.** When in doubt (unknown tool, detector error, unparseable input), block.
- Commit messages: `type(scope): description` (`feat`, `fix`, `docs`, `test`, `ci`…).
- Actions in workflows are pinned by full commit SHA.

## License of contributions

himbo is licensed under PolyForm Noncommercial 1.0.0. By submitting a contribution, you agree that:
1. it is licensed to everyone under that same license; and
2. you also grant the project author (Irián, GitHub `Iriansr`) a perpetual, worldwide, irrevocable, royalty-free right to use, modify, sublicense and relicense your contribution under other terms, including commercial licenses, so the project can offer them.

You keep the copyright of your contribution. If you cannot agree to point 2, say so in the pull request before it is merged.
