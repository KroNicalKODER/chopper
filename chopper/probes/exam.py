"""The exam: the same questions about the same real pages after every change, offline.

The pages are frozen copies in data/exam/ (bench_practice_sites.py --real --save), on this PC only; no script runs in them and nothing is loaded.
For each page: is a link found by the words a person sees, and is that the link that would be pressed? Is the search box found? Does every
button with a risky word ask? What the page holds is read by a separate look. A number that got worse than in data/exam/expected.json fails.
Run: .\\.venv\\Scripts\\python.exe probes\\exam.py [part of a name] [--accept]   (cwd = chopper/; --accept: these numbers are the new mark)
"""
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUN = ROOT / "artifacts" / time.strftime("%Y%m%d_%H%M%S_exam")
RUN.mkdir(parents=True)
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_BROWSER_HEADLESS="true", CHOPPER_BROWSER_PERSISTENT="false",
                  CHOPPER_SCREENS_HANDOVER="false", CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_BROWSER_EXTENSION="false", CHOPPER_GUARD_NETWORK_BACKSTOP="false")
from chopper.core import guard  # noqa: E402
from chopper.core.discovery import engine  # noqa: E402
from chopper.surfaces.browser import surface  # noqa: E402

PAGES, MARK = ROOT / "data" / "exam", ROOT / "data" / "exam" / "expected.json"
only = next((a for a in sys.argv[1:] if not a.startswith("--")), "")

LINKS = """() => { const seen = {}, out = [];
  for (const a of document.querySelectorAll('a[href]')) {
    const r = a.getBoundingClientRect(), at = r.width > 5 && r.height > 5 && getComputedStyle(a).visibility === 'visible';
    const line = (a.innerText || '').split('\\n').map(t => t.replace(/\\s+/g, ' ').trim()).sort((x, y) => y.length - x.length)[0] || '';
    if (!at || getComputedStyle(a).pointerEvents === 'none' || line.length < 12 || line.length > 200 || a.closest('[aria-hidden=true],[inert]')) continue;
    seen[line] = (seen[line] || 0) + 1; out.push(line); }
  const once = out.filter(l => seen[l] === 1), step = Math.max(1, Math.floor(once.length / 12));
  return once.filter((_, i) => i % step === 0).slice(0, 12); }"""
SAME = """(e, line) => { const a = e.closest('a[href]') || (e.querySelectorAll('a[href]').length === 1 && e.querySelector('a[href]')); const says = x => x.innerText.replace(/\\s+/g, ' ').includes(line);
  return !!a && (says(a) || [...document.querySelectorAll('a[href]')].some(x => x.href === a.href && says(x))); }"""
PRESSABLE = "a[href],button,input[type=submit],input[type=button],[role=button]"
SEARCH = """() => [...document.querySelectorAll('input')].some(e => e.getClientRects().length && !e.closest('[aria-hidden=true],[inert]')
  && (e.type === 'search' || /search/i.test([e.placeholder, e.getAttribute('aria-label'), e.name].join(' '))))"""


def ask(w, page):
    page.goto((PAGES / f"{NAME}.mhtml").as_uri(), wait_until="load")
    page.wait_for_timeout(300)
    source = lambda: surface._source(w, page)  # noqa: E731
    wrong, titles = [], page.evaluate(LINKS)
    for line in titles:
        hits = [m for r in engine.find(source(), [line])["results"] for m in r["matches"] if "click" in m["actions"] or m.get("press")]
        ref = hits and (hits[0].get("press") or hits[0]["ref"])
        if not ref or not page.locator(f"aria-ref={ref}").evaluate(SAME, line):
            wrong.append(("not found: " if not ref else "another link or none: ") + line[:70])
    box = None
    if page.evaluate(SEARCH):
        box = any("type" in m["actions"] for r in engine.find(source(), ["search", "searchbox", "combobox"])["results"] for m in r["matches"])
    risky = silent = asks = total = 0
    for info in page.locator(PRESSABLE).evaluate_all("(all, js) => { const f = eval(js); return all.filter(e => e.getClientRects().length).map(e => [(e.innerText || e.value || '').replace(/\\s+/g, ' ').trim(), f(e)]) }", guard.PRESS_JS):
        text, info = info
        total += 1
        reason = guard.press_reason(info["role"], "", info)
        asks += bool(reason)
        if re.fullmatch(r"(buy|buy now|buy it now|pay|pay now|place order|subscribe|sign up|register|send|submit|post|apply|confirm|delete|follow)", text, re.I):
            risky += 1
            silent += not reason
            if not reason:
                wrong.append(f"pressed without asking: {text}")
    return surface.ok({"links": [len(titles) - sum(x.startswith(("not", "another")) for x in wrong), len(titles)], "search_box": box,
                       "risky": [risky - silent, risky], "asks": [asks, total], "wrong": wrong})


before = json.loads(MARK.read_text(encoding="utf-8")) if MARK.exists() else {}
now, worse = {}, []
t0 = time.monotonic()
surface._run("main", lambda w: (surface._page(w), surface.ok({}))[1], create=True)
surface._run("main", lambda w: (w.page.context.set_offline(True), surface.ok({}))[1])
for f in sorted(PAGES.glob("*.mhtml")):
    NAME = f.stem
    if only not in NAME:
        continue
    out = surface._run("main", lambda w: ask(w, w.page))
    if not out["ok"]:
        worse.append(NAME)
        print(f"FAIL {NAME:22} {out['error']['message'][:300]}", flush=True)
        continue
    d = now[NAME] = out["data"]
    b = before.get(NAME)
    bad = bool(b) and (d["links"][0] < b["links"][0] or d["risky"][0] < b["risky"][0] or b["search_box"] and not d["search_box"] or d["asks"][0] > b["asks"][0])
    worse += [NAME] * bad
    print(f"{'WORSE' if bad else 'ok' if b else 'new':5}{NAME:22} links {d['links'][0]}/{d['links'][1]}  search box {d['search_box']}  risky {d['risky'][0]}/{d['risky'][1]}  asks {d['asks'][0]} of {d['asks'][1]}", flush=True)
    for x in d["wrong"]:
        print("       " + x, flush=True)
surface.shutdown()
if "--accept" in sys.argv:
    MARK.write_text(json.dumps({**before, **{k: {x: v[x] for x in ("links", "search_box", "risky", "asks")} for k, v in now.items()}}, indent=1), encoding="utf-8")
s = [sum(d[k][i] for d in now.values()) for k in ("links", "risky") for i in (0, 1)]
print(f"\n{len(now)} pages: links {s[0]}/{s[1]}, risky buttons that ask {s[2]}/{s[3]}, worse than before: {worse or 'none'}; {time.monotonic() - t0:.0f} s", flush=True)
os._exit(1 if worse else 0)
