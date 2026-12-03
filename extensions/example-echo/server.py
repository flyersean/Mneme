#!/usr/bin/env python3
"""example-echo — the minimal Mneme extension.

Copy this directory as the starting point for a new extension. It is
deliberately dependency-free (stdlib only) so there is nothing to install.

What it demonstrates, in order:
  1. reading MNEME_API_TOKEN / MNEME_URL from the environment
  2. checking GET /health before doing anything
  3. calling POST /v1/chat/completions (the whole Mneme stack, one request)
  4. serving its own page on its own port  (the link-out UI pattern)
  5. shipping an extension.yaml so the /extensions page can run it

Run it by hand:
    MNEME_URL=http://localhost:8080 python3 server.py --port 9091
    open http://localhost:9091

Or start it from the Mneme /extensions page.
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MNEME_URL = os.environ.get("MNEME_URL", "http://localhost:8080").rstrip("/")
MNEME_TOKEN = os.environ.get("MNEME_API_TOKEN", "")


# ── the whole extension contract, in one function ────────────────────────────
def mneme(path, payload=None, method=None, timeout=300):
    """Call the proxy. Every extension needs exactly this."""
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        MNEME_URL + path,
        data=data,
        method=method or ("POST" if data is not None else "GET"),
        headers={
            "Content-Type": "application/json",
            **({"Authorization": f"Bearer {MNEME_TOKEN}"} if MNEME_TOKEN else {}),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")[:400]
        raise RuntimeError(f"{path} -> HTTP {e.code}: {body}") from None


def health():
    return mneme("/health")


def ask(text, options=None):
    """One chat turn through Mneme: memory retrieval, injection, tool loop."""
    body = {
        "model": "mneme",          # ignored for routing; the proxy decides
        "messages": [{"role": "user", "content": text}],
        "stream": False,
    }
    if options:
        # NOTE: overrides go under `options`, never at the top level.
        body["options"] = options
    resp = mneme("/v1/chat/completions", body)
    choices = resp.get("choices") or [{}]
    return (choices[0].get("message") or {}).get("content", "")


# ── the extension's own UI (link-out pattern) ────────────────────────────────
PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>example-echo</title>
<style>
 body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
      background:#111;color:#eee;display:flex;justify-content:center;padding:40px 20px}
 main{width:100%;max-width:720px}
 h1{font-size:20px;margin:0 0 4px}
 .sub{color:#888;font-size:13px;margin:0 0 20px}
 textarea{width:100%;min-height:90px;padding:12px;border-radius:8px;border:1px solid #333;
          background:#1a1a1a;color:#eee;font:inherit;box-sizing:border-box}
 button{margin-top:10px;padding:9px 18px;border-radius:8px;border:none;background:#4a7dff;
        color:#fff;font-weight:600;cursor:pointer}
 button:disabled{opacity:.5;cursor:default}
 #out{margin-top:20px;padding:14px;border-radius:8px;background:#1a1a1a;border:1px solid #333;
      white-space:pre-wrap;min-height:60px;font-size:14px;line-height:1.5}
 .err{color:#ff6b6b}
</style></head><body><main>
<h1>example-echo</h1>
<p class="sub">A minimal Mneme extension. Sends your text through the proxy's
 full stack — memory retrieval, injection, tool loop — and shows the reply.</p>
<textarea id="q" placeholder="Ask something…"></textarea>
<button id="go">Send</button>
<div id="out">Ready.</div>
<script>
const q = document.getElementById('q'), out = document.getElementById('out'),
      go = document.getElementById('go');
async function send() {
  const text = q.value.trim();
  if (!text) return;
  go.disabled = true; out.className = ''; out.textContent = 'Thinking…';
  try {
    const r = await fetch('/ask', {method:'POST', headers:{'Content-Type':'application/json'},
                                   body: JSON.stringify({text})});
    const j = await r.json();
    out.textContent = j.ok ? j.reply : ('Error: ' + j.error);
    if (!j.ok) out.className = 'err';
  } catch (e) {
    out.className = 'err'; out.textContent = 'Error: ' + e;
  } finally { go.disabled = false; }
}
go.onclick = send;
q.addEventListener('keydown', e => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) send(); });
</script></main></body></html>
"""


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json"):
        raw = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            return self._send(200, PAGE, "text/html; charset=utf-8")
        if self.path == "/health":
            # Report our own health AND the proxy's — useful for the UI.
            try:
                h = health()
                return self._send(200, json.dumps({"ok": True, "proxy": h}))
            except Exception as e:
                return self._send(200, json.dumps({"ok": False, "error": str(e)}))
        self._send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        if self.path != "/ask":
            return self._send(404, json.dumps({"error": "not found"}))
        try:
            n = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(n) or b"{}")
            text = (payload.get("text") or "").strip()
            if not text:
                return self._send(400, json.dumps({"ok": False, "error": "empty text"}))
            return self._send(200, json.dumps({"ok": True, "reply": ask(text)}))
        except Exception as e:
            return self._send(200, json.dumps({"ok": False, "error": str(e)}))

    def log_message(self, *a):
        pass  # keep stdout clean; the proxy captures it


def main():
    ap = argparse.ArgumentParser(description="Minimal Mneme extension")
    ap.add_argument("--port", type=int,
                    default=int(os.environ.get("EXAMPLE_ECHO_PORT", "9091")))
    ap.add_argument("--proxy-url", default=None,
                    help="Override MNEME_URL")
    args = ap.parse_args()

    global MNEME_URL
    if args.proxy_url:
        MNEME_URL = args.proxy_url.rstrip("/")

    # Fail fast and loudly if the proxy is unreachable — an extension that
    # starts and then errors on every request is harder to debug than one that
    # refuses to start.
    try:
        h = health()
        print(f"[example-echo] proxy ok at {MNEME_URL} "
              f"(model={h.get('model')}, chunks={h.get('chunks')})", flush=True)
    except Exception as e:
        print(f"[example-echo] WARNING: proxy not reachable at {MNEME_URL}: {e}",
              file=sys.stderr, flush=True)

    srv = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    print(f"[example-echo] listening on http://localhost:{args.port}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
