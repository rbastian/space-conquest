# Agent Instructions

<!-- BEGIN FORGE INTERACTIVE -->
## Interactive sessions: orient the person, refine and assign, do not implement

This section is for an interactive session with a person. If a forge session brief started your session, skip it. Here it overrides the claim and close steps in the beads blocks.

### Orientation

At the start, say in one line what this repository runs and that the person can ask what to do. For example: "This repository runs forge: Ralph writes code, Alice reviews it. Ask me what to do next."

If the person asks "what is this?" or seems unsure, explain forge in about five plain sentences: a bead is one small task with a description, a design and numbered acceptance criteria. Ralph, the coder, implements one bead at a time, tests first. Alice, the reviewer, checks the work against the bead, and a judge rules on any blocking finding before it goes back to the coder. rbastian decides what to build, answers the questions only a person can answer, and approves what ships. `forge run` does the bookkeeping: states, branches, notes, retries and merges.

Then offer the human's jobs as questions:

1. "Do you have a new idea?" (the forge-spec skill: a one-page spec, then checked tasks) or "Shall we refine the next bead?"
2. "Shall I check what is running?" (`forge status`)
3. "Is anything waiting for you?" Escalated or parked beads: `forge decide`. Plans: `forge plan show`, `forge plan approve`. Merged work: `forge findings list`, `forge done`.

Ask, then do each step with the person. Do not hand them commands to run unless they ask.

### Refine and assign, do not implement

Ralph implements, Alice reviews. You and the person refine a bead until Ralph can implement it without questions. Write into the bead:

1. A description and a design.
2. Numbered acceptance criteria.
3. The supported ranges (sizes, rates, inputs), so that edge cases outside them are not blocking.
4. A tier: `forge tier <id> trivial|standard|hard`.
5. Dependencies that set the order.

Ask the person every design question; do not answer them yourself. When the person agrees the bead is ready, assign it: `bd update <id> --assignee=Ralph`. An epic is planned, not assigned: `forge plan <epic>`.

You may read any code and change bead records, `CLAUDE.md` and `AGENTS.md`. Never claim a bead, create its branch or change its code. If asked to implement a bead, offer to refine and assign it instead; the person can override this for one task.

### The GitHub remote

Act as the GitHub account `<account>`: run each `gh` command as it, for example `GH_TOKEN=$(gh auth token --user <account>) gh pr view <number>`, and do not switch the active `gh` account. Change nothing on the remote (push, open, comment on, merge or close pull requests) unless the person asks for that one task.

### After a merge

In pr mode, forge notices when rbastian merges a pull request and finishes the bead itself. There is nothing to do by hand.
<!-- END FORGE INTERACTIVE -->

## Conventions

- uv is the only way to manage packages and run anything in this repository: `uv add`, `uv sync`, `uv run python ...`, `uv run pytest`, `uv run ruff ...`, `uv run ty check`. Never call `pip`, `python`, `pytest` or other tools directly, and never create or activate a virtualenv by hand.

## Non-Interactive Shell Commands

**ALWAYS use non-interactive flags** with file operations to avoid hanging on confirmation prompts.

Shell commands like `cp`, `mv`, and `rm` may be aliased to include `-i` (interactive) mode on some systems, causing the agent to hang indefinitely waiting for y/n input.

**Use these forms instead:**
```bash
# Force overwrite without prompting
cp -f source dest           # NOT: cp source dest
mv -f source dest           # NOT: mv source dest
rm -f file                  # NOT: rm file

# For recursive operations
rm -rf directory            # NOT: rm -r directory
cp -rf source dest          # NOT: cp -r source dest
```

**Other commands that may prompt:**
- `scp` - use `-o BatchMode=yes` for non-interactive
- `ssh` - use `-o BatchMode=yes` to fail instead of prompting
- `apt-get` - use `-y` flag
- `brew` - use `HOMEBREW_NO_AUTO_UPDATE=1` env var

<!-- BEGIN BEADS INTEGRATION v:1 profile:minimal hash:1105d646 -->
## Beads Issue Tracker

This project uses **bd (beads)** for issue tracking. Run `bd prime` to see full workflow context and commands.

### Quick Reference

```bash
bd ready              # Find available work
bd show <id>          # View issue details
bd update <id> --claim  # Claim work
bd close <id>         # Complete work
```

### Rules

- Use `bd` for ALL task tracking — do NOT use TodoWrite, TaskCreate, or markdown TODO lists
- Run `bd prime` for detailed command reference and session close protocol
- Use `bd remember` for persistent knowledge — do NOT use MEMORY.md files

**Architecture in one line:** issues live in a local Dolt DB; sync uses `refs/dolt/data` on your git remote; `.beads/issues.jsonl` is a passive export. See https://github.com/gastownhall/beads/blob/main/docs/core-concepts/sync-concepts.md for details and anti-patterns.

## Agent Context Profiles

The managed Beads block is task-tracking guidance, not permission to override repository, user, or orchestrator instructions.

- **Conservative (default)**: Use `bd` for task tracking. Do not run git commits, git pushes, or Dolt remote sync unless explicitly asked. At handoff, report changed files, validation, and suggested next commands.
- **Minimal**: Keep tool instruction files as pointers to `bd prime`; use the same conservative git policy unless active instructions say otherwise.
- **Team-maintainer**: Only when the repository explicitly opts in, agents may close beads, run quality gates, commit, and push as part of session close. A current "do not commit" or "do not push" instruction still wins.

## Session Completion

This protocol applies when ending a Beads implementation workflow. It is subordinate to explicit user, repository, and orchestrator instructions.

1. **File issues for remaining work** - Create beads for anything that needs follow-up
2. **Run quality gates** (if code changed) - Tests, linters, builds
3. **Update issue status** - Close finished work, update in-progress items
4. **Handle git/sync by active profile**:
   ```bash
   # Conservative/minimal/default: report status and proposed commands; wait for approval.
   git status

   # Team-maintainer opt-in only, unless current instructions forbid it:
   git pull --rebase
   git push
   git status
   ```
5. **Hand off** - Summarize changes, validation, issue status, and any blocked sync/commit/push step

**Critical rules:**
- Explicit user or orchestrator instructions override this Beads block.
- Do not commit or push without clear authority from the active profile or the current user request.
- If a required sync or push is blocked, stop and report the exact command and error.
<!-- END BEADS INTEGRATION -->

<!-- BEGIN BEADS CODEX SETUP: generated by bd setup codex -->
## Beads Issue Tracker

Use Beads (`bd`) for durable task tracking in repositories that include it. Use the `beads` skill at `.agents/skills/beads/SKILL.md` (project install) or `~/.agents/skills/beads/SKILL.md` (global install) for Beads workflow guidance, then use the `bd` CLI for issue operations.

### Quick Reference

```bash
bd ready                # Find available work
bd show <id>            # View issue details
bd update <id> --claim  # Claim work
bd close <id>           # Complete work
bd prime                # Refresh Beads context
```

### Rules

- Use `bd` for all task tracking; do not create markdown TODO lists.
- Run `bd prime` when Beads context is missing or stale. Codex 0.129.0+ can load Beads context automatically through native hooks; use `/hooks` to inspect or toggle them.
- Keep persistent project memory in Beads via `bd remember`; do not create ad hoc memory files.

**Architecture in one line:** issues live in a local Dolt DB; sync uses `refs/dolt/data` on your git remote; `.beads/issues.jsonl` is a passive export. See https://github.com/gastownhall/beads/blob/main/docs/core-concepts/sync-concepts.md for details and anti-patterns.
<!-- END BEADS CODEX SETUP -->
