"""web_search fallback chain and the wikipedia tool, through the MCP tool layer, scratch DB.

Local fake engines (a bot-check page, an empty page, a results page with a redirect link and a name) prove the order,
the skip reasons, link unwrapping and redaction; then the real engine list and Wikipedia are called once each (needs
internet), and a recorded search + lookup replays with 0 model calls.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_web_search.py   (cwd = chopper/)
"""
import asyncio
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_web_search")
RUN.mkdir(parents=True)
os.environ["CHOPPER_DB"] = str(RUN / "chopper.db")

os.environ.update(CHOPPER_BROWSER_HEADLESS="true", CHOPPER_BROWSER_PERSISTENT="false")  # never the user's profile or screen
os.environ["CHOPPER_GUARD_ENABLED"] = "false"  # this probe tests something else; guardrails: verify_guardrails.py
os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")  # probes end their own screens and check nothing is left
from chopper.core.settings import search_settings  # noqa: E402
from chopper.mcp.server import build_server  # noqa: E402

PAGES = {
    "/captcha": "<title>Check</title><p>Please solve this CAPTCHA to continue.</p>",
    "/empty": "<title>Nothing</title><p>Your search did not match any documents.</p>",
    "/results": ('<title>Results</title><ul>'
                 '<li class="r"><a href="/l/?uddg=https%3A%2F%2Fexample.org%2Fpage">Example page</a>'
                 '<p>Written by Robert Williams in Boston.</p></li>'
                 '<li class="r"><a href="https://example.net/">Second</a><p>plain</p></li></ul>'),
}
CHECKS: list[tuple[str, bool]] = []


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = PAGES.get(self.path.split("?")[0], "<title>404</title>").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}")


async def call(s, name, **args):
    out = json.loads((await s.call_tool(name, args)).content[0].text)
    print(f"== {name} ok={out['ok']} " + json.dumps(out["data"] if out["ok"] else out["error"])[:400])
    return out


def use_engines(order=None, engines=None):
    """None = the shipped defaults."""
    for key, value in (("CHOPPER_SEARCH_ORDER", order), ("CHOPPER_SEARCH_ENGINES", engines)):
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = json.dumps(value)
    search_settings.cache_clear()


async def main():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    fake = {n: {"url": f"{base}/{n}?q={{q}}", "item": "li.r", "link": "a", "snippet": "p"}
            for n in ("captcha", "empty", "results")}
    s = build_server()
    try:
        use_engines(["captcha", "empty", "results"], fake)
        out = await call(s, "web_search", query="anything at all")
        d = out["data"] or {}
        check("fallback: bot-check engine and empty engine skipped with reasons, third engine answered",
              out["ok"] and d["engine"] == "results"
              and [x["engine"] for x in d["skipped"]] == ["captcha", "empty"]
              and d["skipped"][0]["reason"] == "bot check (captcha)" and d["skipped"][1]["reason"] == "no results")
        check("redirect link unwrapped to the target url", d.get("results", [{}])[0].get("url") == "https://example.org/page")
        check("snippet redacted (name -> placeholder)", "Robert Williams" not in json.dumps(d)
              and "{{PERSON_" in d["results"][0]["snippet"])
        out = await call(s, "web_search", query="x", max_results=1)
        check("max_results respected", out["ok"] and len(out["data"]["results"]) == 1)
        use_engines(["captcha", "empty"], fake)
        out = await call(s, "web_search", query="anything")
        check("all engines blocked: clear error listing each", not out["ok"]
              and len(out["error"]["details"]["skipped"]) == 2)
        out = await call(s, "web_search", query="  ")
        check("empty query refused", not out["ok"] and out["error"]["code"] == "POLICY")

        use_engines()
        out = await call(s, "web_search", query="Playwright Python documentation")
        d = out["data"] or {}
        print("real engines:", d.get("engine"), "skipped:", d.get("skipped"))
        check(f"real web: answered by {d.get('engine')} with titled links",
              out["ok"] and d["results"] and all(r["title"] and r["url"].startswith("http") for r in d["results"]))
        out = await call(s, "wikipedia", query="Mount Everest")
        d = out["data"] or {}
        check("wikipedia: title, summary and url (place names come back as placeholders, tasks.md)",
              out["ok"] and d.get("title") and len(d.get("summary") or "") > 100
              and d["url"] == "https://en.wikipedia.org/wiki/Mount_Everest")

        await call(s, "record_start", slug="search-and-lookup", title="web search + wikipedia")
        await call(s, "web_search", query="Playwright Python documentation", max_results=3)
        await call(s, "wikipedia", query="Mount Everest", max_chars=300)
        await call(s, "browser_close")
        rec = await call(s, "record_stop")
        rp = await call(s, "replay", slug="search-and-lookup")
        steps = (rp.get("data") or {}).get("steps") or []
        check(f"recorded ({rec['data']['steps']} steps) and replayed green, 0 model calls, results in the report",
              rp["ok"] and rp["data"]["model_calls"] == 0 and any(st.get("result") for st in steps))
    finally:
        await call(s, "browser_close")
        srv.shutdown()
    passed = sum(ok for _, ok in CHECKS)
    (RUN / "result.json").write_text(json.dumps(CHECKS, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return passed == len(CHECKS)


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
