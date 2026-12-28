"""B1: browser_read_text through the MCP tool layer. Local page, scratch DB under artifacts/.

Reads a known paragraph exactly, a paragraph holding a name comes back redacted, reads stop at the config limit and page on with offset,
a ref from before a navigation or a page change is refused, and a recorded read replays 3x returning the same text.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_browser_read_text.py   (cwd = chopper/)
"""
import asyncio
import functools
import http.server
import json
import os
import re
import threading
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_browser_read_text")
RUN.mkdir(parents=True)
os.environ["CHOPPER_DB"] = str(RUN / "chopper.db")
os.environ["CHOPPER_REPAIR_HOLD_S"] = "0"
os.environ["CHOPPER_BROWSER_READ_MAX_CHARS"] = "40"  # below PLAIN's length, so a larger max_chars must read more

os.environ.update(CHOPPER_BROWSER_HEADLESS="true", CHOPPER_BROWSER_PERSISTENT="false")  # never the user's profile or screen
os.environ["CHOPPER_GUARD_ENABLED"] = "false"  # this probe tests something else; guardrails: verify_guardrails.py
os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")  # probes end their own screens and check nothing is left
from chopper.mcp.server import build_server  # noqa: E402

PLAIN = "Chopper reads this paragraph exactly as written, 42 times."
NAMED = "Please call Alice Johnson about the invoice tomorrow."
SPLIT = "Our support lead for this quarter is Robert Williams, ask him."  # the 40-char page edge falls inside the name
LABEL = "Our support lead for this quarter is Priyanshu Sharma, ask him."  # and the 40-char label edge
PAGE = f"<!doctype html><title>Read probe</title><h1>Answer</h1><p>{PLAIN}</p><p>{NAMED}</p><p>{SPLIT}</p><p>{LABEL}</p>"
OTHER = "<!doctype html><title>Read probe</title><h1>Changed</h1><p>Something else entirely.</p>"
LATE = ("<!doctype html><title>Read probe</title><p id=a>Thinking about the answer</p><script>setTimeout(() => "
        "document.getElementById('a').textContent = 'The final answer is ready', 2500)</script>")
CHECKS: list[tuple[str, bool]] = []


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}")


async def call(s, name, **args):
    out = json.loads((await s.call_tool(name, args)).content[0].text)
    print(f"== {name} ok={out['ok']} " + json.dumps(out["data"] if out["ok"] else out["error"])[:300])
    return out


async def find_ref(s, keyword):
    found = await call(s, "find_elements", target={"surface": "browser"}, keywords=[keyword])
    return found["data"]["results"][0]["matches"][0]["ref"]


async def main():
    web = RUN / "web"
    web.mkdir()
    (web / "index.html").write_text(PAGE, encoding="utf-8")
    (web / "other.html").write_text(OTHER, encoding="utf-8")
    (web / "late.html").write_text(LATE, encoding="utf-8")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(web))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_port}"
    s = build_server()
    try:
        await call(s, "browser_navigate", url=f"{base}/index.html")
        ref = await find_ref(s, "paragraph exactly")
        first = await call(s, "browser_read_text", ref=ref)
        check("first page stops at the config limit", first["ok"] and first["data"]["text"] == PLAIN[:40]
              and first["data"]["next_offset"] == 40 and first["data"]["chars"] == len(PLAIN))
        rest = await call(s, "browser_read_text", ref=ref, offset=first["data"]["next_offset"])
        check("next page holds the rest, pages join to the exact paragraph",
              rest["ok"] and first["data"]["text"] + rest["data"]["text"] == PLAIN and rest["data"]["next_offset"] is None)
        out = await call(s, "browser_read_text", ref=ref, max_chars=1000)
        check("max_chars above the limit is capped", out["ok"] and out["data"]["text"] == PLAIN[:40])
        out = await call(s, "browser_read_text", ref=ref, max_chars=7)
        check("smaller max_chars truncates", out["ok"] and out["data"]["text"] == PLAIN[:7] and out["data"]["truncated"])
        nref = await find_ref(s, "invoice")
        pages = [await call(s, "browser_read_text", ref=nref, offset=o) for o in (0, 40)]
        text = "".join(p["data"]["text"] for p in pages if p["ok"])
        check("name redacted to a placeholder", "Alice" not in text and "{{" in text and "invoice" in text)
        found = await call(s, "find_elements", target={"surface": "browser"}, keywords=["support lead"])
        paths = [m["path"].rsplit(" > ", 1)[-1] for r in found["data"]["results"] for m in r["matches"]]
        check("find_elements labels: a name the 40-char cut falls in is one whole placeholder",
              len(paths) == 2 and all(len(re.findall(r"\{\{PERSON_\d+\}\}", p)) == 1 for p in paths)
              and not any(w in p for p in paths for w in ("Rob", "Pri", "Sharma", "Williams")))
        sref, pages, offset = await find_ref(s, "support lead"), [], 0
        while offset is not None and len(pages) < 5:
            page = await call(s, "browser_read_text", ref=sref, offset=offset)
            pages.append(page["data"]["text"] if page["ok"] else "")
            offset = page["data"]["next_offset"] if page["ok"] else None
        joined = "".join(pages)
        check("name split by the page edge never leaks, placeholder never cut",
              not any(w in p for p in pages for w in ("Robert", "Williams", "Rob", "Will"))
              and len(re.findall(r"\{\{PERSON_\d+\}\}", joined)) == 1 and joined.endswith("ask him.")
              and all(p.count("{{") == p.count("}}") for p in pages))

        await call(s, "browser_navigate", url=f"{base}/other.html")
        out = await call(s, "browser_read_text", ref=ref)
        check("ref from before a navigation refused", not out["ok"] and "unknown ref" in out["error"]["message"])
        await call(s, "browser_navigate", url=f"{base}/late.html")
        late = await find_ref(s, "Thinking")
        await asyncio.sleep(3.5)  # the page rewrites the paragraph after 2.5 s
        out = await call(s, "browser_read_text", ref=late)
        check("stale ref refused after the page changed itself", not out["ok"] and "stale" in out["error"]["message"])
        await call(s, "browser_close")

        await call(s, "record_start", slug="probe-read-text", title="probe: read a paragraph")
        await call(s, "browser_navigate", url=f"{base}/index.html")
        rref = await find_ref(s, "paragraph exactly")
        await call(s, "browser_read_text", ref=rref)
        await call(s, "browser_read_text", ref=rref, offset=40)
        await call(s, "browser_close")
        rec = await call(s, "record_stop")
        check("recorded 4 steps", rec["ok"] and rec["data"]["steps"] == 4)
        for i in range(3):
            rp = await call(s, "replay", slug="probe-read-text")
            d = rp["data"] if rp["ok"] else {}
            read = [x for x in d.get("steps", []) if x["action"] == "browser_read_text"]
            check(f"replay {i + 1} completed, 0 model calls, both pages read, joined text exact",
                  rp["ok"] and d["state"] == "completed" and d["model_calls"] == 0
                  and "".join(x.get("text", "") for x in read) == PLAIN)
    finally:
        await call(s, "browser_close")
        httpd.shutdown()
    passed = sum(ok for _, ok in CHECKS)
    (RUN / "result.json").write_text(json.dumps(CHECKS, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return passed == len(CHECKS)


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
