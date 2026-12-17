# Restarting a Mneme Proxy

Always restart a Mneme proxy through its own HTTP endpoint:

```bash
curl -sS -X POST http://127.0.0.1:<port>/overview/restart \
  -H 'Content-Type: application/json' \
  -d '{"port": <port>}'
```

Do **not** use `kill`, `pkill`, or bare `start_proxy.sh` — ad-hoc kills leave stale PIDs in `proxies.json` and bypass the restart handler's clean shutdown/relaunch path.

## Active Post-Restart Wake-Up (built-in, on by default)

Every `POST /overview/restart` automatically wakes the proxy after boot so it can continue its task or report. Pass `"wake": false` to suppress it.

```bash
curl -sS -X POST http://127.0.0.1:8080/overview/restart \
  -H 'Content-Type: application/json' \
  -d '{
    "port": 8080,
    "session_id": "conv_...",
    "wake_message": "The system has restarted. Continue your task or report."
  }'
```

- `wake` (bool, default `true`): writes a one-shot `restart_wake.json` marker in `chunks/instances/<port>/`. Pass `"wake": false` for a silent restart.
- `session_id` (optional): conversation ID to resume. If omitted, resumes the most recently updated conversation in `conversations.db`.
- `wake_message` (optional): injected as `[SYSTEM RESTART] <wake_message>`. Defaults to `"The system has restarted. Continue your task or report."`.
- On boot, `_consume_restart_wake()` deletes `restart_wake.json` immediately (preventing any crash loop), waits for `/health` to return 200, fires one internal `/v1/chat/completions` turn, and appends the reply to `conversations.db`.
