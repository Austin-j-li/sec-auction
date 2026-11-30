# CLAUDE.md

All project rules, authority boundaries, verification rules, and workflow policies live in [AGENTS.md](AGENTS.md). Follow [AGENTS.md](AGENTS.md) as the single project rule file.

Claude-specific operational note: when invoking Codex non-interactively on the VM, close stdin (`codex exec ... < /dev/null`) so it does not block waiting for input.
