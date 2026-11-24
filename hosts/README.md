# Host shells

These directories are **generated** from the project root. Do not edit them by
hand.

```bash
python scripts/build_hosts.py
```

- `claude-code/` — Claude Code plugin shell: `.claude-plugin/plugin.json`,
  `commands/veriresearch.md`, and a copy of the skill/scripts/schemas.
- `cherry/skills/veriresearch/` — Cherry Studio skill directory; copy it to
  `%APPDATA%\CherryStudio\Data\Skills\veriresearch`.

The root `SKILL.md`, `scripts/`, `skills/`, `schemas/`, `templates/`, and
`recipes/` are the single source of truth. Regenerate after any change.
