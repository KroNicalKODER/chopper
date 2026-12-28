"""Seconds per browser action on a still local page, and whether late changes are still caught (private headless Chromium)."""
import os, statistics, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
os.environ.update(CHOPPER_BROWSER_MODE="chromium", CHOPPER_BROWSER_HEADLESS="true", CHOPPER_BROWSER_PERSISTENT="false",
                  CHOPPER_GUARD_ENABLED="false", CHOPPER_LOGS_DIR=tempfile.mkdtemp())
from chopper.core.discovery import engine  # noqa: E402,F401
from chopper.surfaces.browser import surface as b  # noqa: E402

PAGE = b"""<title>t</title><input aria-label=Name><button onclick="out.textContent='n'+(++window.n)">Now</button>
<button onclick="fetch('/slow').then(r=>r.text()).then(t=>out.textContent=t)">Fetch</button><p id=out></p><script>n=0</script>"""


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/slow":
            time.sleep(0.3)
        self.send_response(200); self.send_header("Content-Type", "text/html"); self.end_headers()
        self.wfile.write(b"came late" if self.path == "/slow" else PAGE)

    def log_message(self, *a): ...


def ref(word):
    return next(m["ref"] for r in b.BrowserDiscovery().find_elements(b.BrowserTarget(surface="browser"), [word], 1)["data"]["results"]
                for m in r["matches"] if "click" in m["actions"] or "type" in m["actions"])


srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{srv.server_port}/"
times = {"navigate": [], "click": [], "type": []}
for i in range(6):
    for name, fn in (("navigate", lambda: b.navigate(url)), ("click", lambda: b.click(now)), ("type", lambda: b.type_text(field, f"x{i}", False))):
        if name == "click":
            now, field = ref("Now"), ref("Name")
        t = time.perf_counter(); out = fn(); times[name].append(time.perf_counter() - t)
        assert out["ok"], out
late = [b.click(ref("Fetch"))["data"]["changed"] for _ in range(1)]
print({k: f"{statistics.median(v) * 1000:.0f} ms" for k, v in times.items()}, "| an answer after 0.3 s is still seen:", late[0], flush=True)
b.close("main", handover=False); os._exit(0 if late[0] else 1)
