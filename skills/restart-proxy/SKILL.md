---
name: restart-proxy
description: Standard procedure for cleanly restarting a Mneme proxy instance. Always
  use POST /overview/restart instead of manual kill/start commands.
tags:
- restart
- proxy
- overview
- maintenance
---

## Standard Proxy Restart Procedure

Always restart a Mneme proxy instance via its HTTP endpoint — never by manually killing PIDs, running `start_proxy.sh` directly, or running ad-hoc `python3 mneme_proxy.py` commands.

### Endpoint

```bash
curl -sS -X POST http://127.0.0.1:<PORT>/overview/restart \
  -H "Content-Type: application/json" \
  -d '{"port": <PORT>}'
```

- Replace `<PORT>` with the target instance port (e.g. `8080`).
- This invokes the instance's `start_proxy.sh` cleanly through the proxy's own restart handler and automatically writes the one-shot `restart_wake.json` marker so the proxy wakes up and continues after boot (pass `"wake": false` to suppress wake-up).

### Restarting the proxy you are currently running on

If `<PORT>` is the same proxy handling your active chat turn, firing the POST synchronously will kill your in-flight response. Delay it slightly in the background so your reply completes first:

```bash
nohup bash -c 'sleep 2 && curl -sS -X POST http://127.0.0.1:<PORT>/overview/restart -H "Content-Type: application/json" -d "{\"port\":<PORT>}"' >/dev/null 2>&1 &
```

### Fallback (only if the HTTP endpoint is unreachable)

```bash
bash <mneme>/chunks/instances/<PORT>/start_proxy.sh
```
