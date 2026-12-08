---
name: browser-use
description: Interactive browser automation for JS-heavy web apps, forms, logins, clicks, multi-step flows, and visual inspection using `agent-browser` CLI. Use when `fetch_url` is not enough (need to click, type, submit forms, navigate SPAs, or inspect rendered UI).
---

# Browser Use (`agent-browser`)

Drive a real headless Chromium browser from `bash` using accessibility-tree
snapshots and short element refs (`@e1`, `@e2`, ...).

## When to use this vs `fetch_url`

- **Reading a static page or article:** use `fetch_url` (or `fetch_url(..., render_js=True)`). It is faster and automatically saves the full text to Mneme memory.
- **Interacting with a page** (clicking buttons, filling forms, pagination, SPAs, taking screenshots to inspect layout): use `agent-browser`.
- **Long multi-page web tasks** you want isolated from your main context: delegate to `python3 extensions/browser/browse_task.py --proxy-url <url> "<task>"` (if Tier 2 is installed).

## Core Workflow

Always pass `--session <name>` (e.g. your task or run name) so your browser
profile is isolated, and always `close` the session when finished.

```bash
# 1. Open URL
agent-browser --session mytask open https://example.com

# 2. Get interactive elements with @refs (compact, token-lean)
agent-browser --session mytask snapshot -i

# 3. Act using @refs from the snapshot
agent-browser --session mytask fill @e2 "search query"
agent-browser --session mytask click @e3

# 4. Re-snapshot after navigation or DOM changes (refs change after page updates)
agent-browser --session mytask wait 1000
agent-browser --session mytask snapshot -i

# 5. Extract readable text when needed
agent-browser --session mytask read

# 6. Visual check (only when layout/images matter) — then inspect with read_image
agent-browser --session mytask screenshot /tmp/mytask.png

# 7. Clean up
agent-browser --session mytask close
```

## Useful Commands

| Goal | Command |
|---|---|
| Navigate | `open <url>`, `back`, `forward`, `reload` |
| Inspect DOM | `snapshot -i` (interactive only), `snapshot` (full), `read` (clean text) |
| Interact | `click @eN`, `fill @eN "text"`, `press Enter`, `select @eN "val"`, `scroll down 600` |
| Wait | `wait <selector>` or `wait <ms>` |
| Debug | `console`, `errors`, `screenshot /tmp/out.png` |
| Auth state | `state save state/site.json`, `state load state/site.json` |
| Built-in docs | `agent-browser skills get core` |

## Rules

1. **Always use `--session <name>`** — never share a default session across tasks.
2. **Always `snapshot -i` before clicking** — never guess `@eN` refs, and re-snapshot after any navigation.
3. **Always `close` when done** — avoids leaving orphaned Chromium processes running.
4. **Never commit saved cookies/state** — keep any `state save` files in a gitignored directory.
5. **If `agent-browser` is not installed**, run `extensions/browser/install.sh` (or tell the user to run it).
