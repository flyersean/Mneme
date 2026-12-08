# Browser Extension

Adds full interactive browser automation to Mneme **without modifying `proxy/`**
or bloating every turn's tool schema.

## Architecture (Two Tiers)

### Tier 1 — `agent-browser` CLI + Skill (default)
- Uses Vercel Labs' Rust `agent-browser` CLI over CDP.
- Agents drive the browser through Mneme's existing `bash` tool using short,
  token-lean accessibility-tree snapshots (`@e1`, `@e2`, ...) and `read_image`
  when visual inspection is needed.
- **0 extra tool schemas** in `mneme_proxy.py`; the `skills/browser-use/SKILL.md`
  skill is auto-injected only when a task needs browser interaction.

### Tier 2 — `browse_task.py` (optional autonomous sub-agent)
- Wraps Python `browser-use` pointed at a running Mneme proxy (`/v1`).
- Use when you want to delegate a long, messy multi-page web workflow and get
  back only the final result without filling the main agent's context window.

## Install

```bash
cd extensions/browser
./install.sh                  # Tier 1: agent-browser + Chrome
./install.sh --with-deps      # Linux VPS: also install Chrome shared libs
./install.sh --with-browser-use  # Also install Tier 2 Python worker
```

## Quick Usage

### Tier 1 (interactive CLI)
```bash
agent-browser --session demo open https://example.com
agent-browser --session demo snapshot -i
agent-browser --session demo click @e1
agent-browser --session demo screenshot /tmp/page.png
agent-browser --session demo close
```

### Tier 2 (delegated sub-agent via Mneme proxy)
```bash
MNEME_API_TOKEN="<token-if-guarded>" \
python3 extensions/browser/browse_task.py \
  --proxy-url http://localhost:8080 \
  "Find the latest release version on https://github.com/vercel-labs/agent-browser"
```

## Security Defaults
- Always pass `--session <name>` so each agent/run gets an isolated browser
  profile and never touches personal browser logins.
- Keep saved auth/storage state under `extensions/browser/state/` (gitignored).
- Runs headless by default; pass `--headed` only for local debugging.
