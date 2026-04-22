# agents-orchestrator

A CLI-driven orchestrator for running multiple [Cursor](https://cursor.com) AI agents in parallel. It reads a JSON task file (with per-task prompts, models, and workspace paths), generates individual shell scripts, and executes them concurrently up to a configurable slot limit — all headless, with PTY-emulated logs. Supports git worktree pooling (a fixed pool of N worktrees per repo, round-robin assigned, with automatic branch creation, reset, and auto-commit), slot-aware scheduling (a task only starts when its worktree is free), automatic rewriting of absolute paths in prompts to point at the worktree instead of the main repo, and a registry/resume system that lets you pick up any completed or failed task exactly where the agent left off.

## Versions

| Version | Key change |
|---------|-----------|
| [v0](v0/) | Basic FIFO queue, parallel agent execution, headless logging |
| [v1](v1/) | Worktree pooling, slot-aware scheduling, registry + resume |
| [v2-current](v2-current/) | Prompt path rewriting (auto-replace absolute paths with worktree paths) |

See each version's README for detailed documentation.

## Quick Start

```bash
# 1. Edit agent-tasks.json with your tasks
# 2. Run the orchestrator
osascript v2-current/run-agents.applescript

# 3. Monitor logs
tail -f /tmp/cursor-agent-queue-*/log_*.txt

# 4. Resume a task after completion
./v2-current/resume-task.sh /tmp/cursor-agent-queue-<id>/registry.json list
./v2-current/resume-task.sh /tmp/cursor-agent-queue-<id>/registry.json 7
```

## Requirements

- macOS (AppleScript)
- [Cursor](https://cursor.com) with CLI (`cursor agent`)
- Python 3
- Git (for worktree features)

## License

[MIT](LICENSE)
