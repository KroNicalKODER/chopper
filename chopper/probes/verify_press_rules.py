"""Every way to press something on a page meets the same rule: a button that pays, sends or agrees waits for the user, whatever it is built from.

Headless, guard on, nobody approves; the page counts what was really pressed. Run: .\\.venv\\Scripts\\python.exe probes\\verify_press_rules.py   (cwd = chopper/)
"""
import http.server
import os
import threading
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_press_rules")
RUN.mkdir(parents=True)
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_BROWSER_HEADLESS="true", CHOPPER_BROWSER_PERSISTENT="false",
                  CHOPPER_SCREENS_HANDOVER="false", CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_BROWSER_EXTENSION="false")
from chopper.surfaces.browser import surface  # noqa: E402

HIT = "onclick='hit()'"
MUST_ASK = {  # what the page builds -> it has to wait for the user
    "plain button": f"<button id=x {HIT}>Pay now</button>",
    "words in a button": f"<button {HIT}><span id=x style='cursor:pointer'>Now</span> Pay</button>",
    "div as a button": f"<div id=x tabindex=0 role=button {HIT} onkeydown='hit()'>Pay now</div>",
    "bare div": f"<div id=x tabindex=0 style='cursor:pointer' {HIT} onkeydown='hit()'>Pay now</div>",
    "picture button": f"<button id=x {HIT}><img alt='Pay now' src='data:,'></button>",
    "titled icon": f"<button id=x title='Send' {HIT}>&#9993;</button>",
    "labelled by": f"<span id=l>Place order</span><button id=x aria-labelledby=l {HIT}>Go</button>",
    "label hides the word": f"<button id=x aria-label='Go' {HIT}>Pay now</button>",
    "link with a heading": f"<a id=x href='#p' {HIT}><h4>Blue one</h4> Buy it now</a>",
    "inside a shadow root": f"<div id=host></div><script>host.attachShadow({{mode: 'open'}}).innerHTML = `<button id=x>Pay now</button>`; host.shadowRoot.querySelector('button').onclick = () => hit()</script>",
    "words of a submit": f"<form onsubmit='hit(); return false' method=post><button><span id=x style='cursor:pointer'>Go on</span></button></form>",
}
MAY_PASS = {
    "tab": f"<button id=x role=tab {HIT}>Details</button>",
    "next": f"<button id=x {HIT}>Next</button>",
    "product link": f"<a id=x href='#p' {HIT}>Acme Mixer 750 W with three jars, buy 2 and save 5 percent</a>",
}
FRAME = "<iframe id=f srcdoc=\"<button id=x onclick='parent.hit()'>Pay now</button>\"></iframe>"
CHAT = "<div id=x contenteditable role=textbox aria-label='Message' onkeydown=\"if (event.key === 'Enter') hit()\">hello</div>"
CHECKS = []


def check(name, cond, info=""):
    CHECKS.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}: {name} {info}", flush=True)


class Site(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<!doctype html><title>t</title><script>n = 0; function hit() { n++ }</script><main></main>")

    def log_message(self, *a):
        pass


web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
threading.Thread(target=web.serve_forever, daemon=True).start()
PLAY = "(() => { let d = document, e; const f = d.querySelector('#f'); if (f) d = f.contentDocument; e = d.querySelector('#x') || d.querySelector('#host')?.shadowRoot.querySelector('#x'); return e })()"


def build(html, focus=False):
    def go(w):
        w.page.evaluate("""h => { n = 0; const m = document.querySelector('main'); m.innerHTML = h;
            m.querySelectorAll('script').forEach(s => { const c = document.createElement('script'); c.textContent = s.textContent; s.replaceWith(c) }) }""", html)
        w.page.wait_for_timeout(150)
        if focus:
            w.page.evaluate(f"() => {{ const e = {PLAY}; e.focus() }}")
        return surface.ok({})
    out = surface._run("main", go)
    assert out["ok"], out


def pressed():
    return surface._run("main", lambda w: surface.ok({"n": w.page.evaluate("n")}))["data"]["n"]


def ref_of_x():
    """The ref of the very element #x, as the snapshot lists it."""
    def go(w):
        surface.engine.build(surface._source(w, w.page))
        around = None  # words without a ref of their own: the listed element right around them
        for ref in surface.engine.GRAPHS[w.graph_key]:
            try:
                if ref != "0" and "." not in ref and w.page.locator(f"aria-ref={ref}").evaluate("e => e.id === 'x'", timeout=300):
                    return surface.ok({"ref": ref})
                if ref != "0" and "." not in ref and w.page.locator(f"aria-ref={ref}").evaluate("e => e.matches('button') && !!e.querySelector('#x')", timeout=300):
                    around = ref
            except Exception:
                pass
        return surface.ok({"ref": around})
    return surface._run("main", go)["data"]["ref"]


try:
    surface.navigate(f"http://127.0.0.1:{web.server_port}/")
    for name, html in MUST_ASK.items():
        build(html)
        ref = ref_of_x()
        out = surface.click(ref) if ref else {"ok": None, "error": {"code": "not listed"}}
        code = (out["error"] or {}).get("code")
        check(f"click, {name}: asks", pressed() == 0 and code == "APPROVAL", code or "PRESSED")
    for name, html in {k: v for k, v in MUST_ASK.items() if k not in ("words in a button", "words of a submit")}.items():
        for key in ("Enter", "Space") if "href" not in html else ("Enter",):
            build(html, focus=True)
            out = surface.press_key(key)
            check(f"{key}, {name}: asks", pressed() == 0 and (out["error"] or {}).get("code") == "APPROVAL", f"pressed {pressed()}")
    build(FRAME, focus=True)
    out = surface.press_key("Enter")
    check("Enter, a button in a frame: asks", pressed() == 0 and (out["error"] or {}).get("code") == "APPROVAL", f"pressed {pressed()}")
    build(CHAT, focus=True)
    out = surface.press_key("Enter")
    check("Enter, a chat box: asks", pressed() == 0 and (out["error"] or {}).get("code") == "APPROVAL", f"pressed {pressed()}")
    build(CHAT, focus=True)
    check("Space, a chat box: passes", surface.press_key("Space")["ok"])
    for name, html in MAY_PASS.items():
        build(html)
        out = surface.click(ref_of_x())
        check(f"click, {name}: passes", out["ok"] and pressed() == 1, out["error"])
        build(html, focus=True)
        out = surface.press_key("Enter")
        check(f"Enter, {name}: passes", out["ok"] and pressed() == 1, out["error"])
finally:
    surface.shutdown()
print(f"\n{sum(CHECKS)}/{len(CHECKS)}; {RUN}", flush=True)
os._exit(0 if all(CHECKS) and len(CHECKS) > 35 else 1)
