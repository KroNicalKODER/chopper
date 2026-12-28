"""Profile, tailored resume, upload, questions for the user, and the Easy Apply safe names. MCP tool layer, scratch profile,
resumes and logs folders, a local job form, Mission Control subprocess with the stub agent. No model calls.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_resume_upload.py   (cwd = chopper/)
"""
import asyncio
import http.client
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_resume_upload")
RUN.mkdir(parents=True)
PORT = 8802
PROFILE, RESUMES = RUN / "profile", RUN / "resumes"
os.environ.setdefault("CHOPPER_VIEWER_LOCK", "false")  # calls the app directly; the lock: verify_app_lock.py
os.environ.update(CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"), CHOPPER_AGENT_ADAPTER="stub",
                  CHOPPER_VIEWER_PORT=str(PORT), CHOPPER_BROWSER_HEADLESS="true", CHOPPER_BROWSER_PERSISTENT="false",
                  CHOPPER_PROFILE_PROFILE_DIR=str(PROFILE), CHOPPER_PROFILE_RESUMES_DIR=str(RESUMES),
                  CHOPPER_PROFILE_UPLOADS_DIR=str(RUN / "uploads"),
                  CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_AGENT_KNOWN_TERMS_FILE=str(RUN / "terms.txt"))
PROFILE.mkdir()
(PROFILE / "resume.md").write_text(
    "# Robert Williams\nrobert.williams@example.com · +1 415 555 0142 · Boston\n\n## Experience\n"
    "- Backend engineer at Initech (2021-2025): Python services, PostgreSQL, Kubernetes\n"
    "- Support engineer at Globex (2018-2021)\n\n## Skills\nPython, SQL, Docker\n", encoding="utf-8")
(PROFILE / "answers.md").write_text("Notice period: 30 days\nYears of experience: 7\n", encoding="utf-8")
(RUN / "secret.txt").write_text("not for upload", encoding="utf-8")

os.environ.setdefault("CHOPPER_SCREENS_HANDOVER", "false")  # probes end their own screens and check nothing is left
from chopper.mcp.server import build_server  # noqa: E402
from chopper.surfaces.browser import surface  # noqa: E402

PAGE = ("<title>Apply</title><button>Easy Apply</button>"
        "<label>Resume <input type=file aria-label='Resume file' onchange=\"out.textContent=this.files[0].name+' '+this.files[0].size\"></label>"
        "<input type=file id=picker style='display:none' onchange=\"out2.textContent=this.files[0].name\">"
        "<button onclick=\"picker.click()\">Upload resume</button>"
        "<p id=out>none</p><p id=out2>none</p><button>Submit application</button>")
CHECKS: list[tuple[str, bool]] = []


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(PAGE.encode())

    def log_message(self, *a):
        pass


def check(name, cond):
    CHECKS.append((name, bool(cond)))
    print(f"{'PASS' if cond else 'FAIL'}: {name}")


def api(method, path, body=None):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    c.request(method, path, body=json.dumps(body or {}) if method == "POST" else None,
              headers={"Host": f"127.0.0.1:{PORT}", "X-Chopper": "1", "Content-Type": "application/json"})
    return json.loads(c.getresponse().read())


async def call(s, tool, **args):
    out = json.loads((await s.call_tool(tool, args)).content[0].text)
    print(f"== {tool} ok={out['ok']} " + json.dumps(out["data"] if out["ok"] else out["error"])[:240])
    return out


async def ref(s, keyword, action=None):
    found = await call(s, "find_elements", target={"surface": "browser"}, keywords=[keyword])
    return next(m["ref"] for r in found["data"]["results"] for m in r["matches"] if not action or action in m["actions"])


async def text(s, keyword):
    return (await call(s, "browser_read_text", ref=await ref(s, keyword)))["data"]["text"]


async def main():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    viewer = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(),
                              stdout=subprocess.DEVNULL, stderr=open(RUN / "viewer_stderr.log", "w"))
    s = build_server()
    try:
        prof = (await call(s, "read_profile"))["data"]
        resume = prof["resume"][0]["text"]
        check("read_profile: the resume and answers, name/email/phone masked",
              "Robert" not in resume and "robert.williams" not in resume and "555" not in resume
              and "{{PERSON_" in resume and "Kubernetes" in resume and "30 days" in prof["answers"][0]["text"])
        name_ph = resume.split("# ", 1)[1].split("\n", 1)[0].strip()
        email_ph = next(w for w in resume.split() if w.startswith("{{EMAIL"))
        md = (f"# {name_ph}\n{email_ph}\n\n## Summary\nBackend engineer, 7 years, Python and PostgreSQL.\n\n"
              "## Experience\n" + next(line for line in resume.splitlines() if line.startswith("- Backend")) + "\n")
        made = await call(s, "make_document", name="resume-acme-backend", markdown=md)
        pdf, html = RESUMES / "resume-acme-backend.pdf", RESUMES / "resume-acme-backend.html"
        page_html = html.read_text(encoding="utf-8") if html.exists() else ""
        check("make_document: a PDF, the user's real name and email filled in, no placeholder left",
              made["ok"] and pdf.read_bytes()[:4] == b"%PDF" and pdf.stat().st_size > 2000
              and "Robert Williams" in page_html and "robert.williams@example.com" in page_html and "{{" not in page_html)
        bad = await call(s, "make_document", name="x", markdown="# {{PERSON_99}}")
        check("make_document refuses a placeholder it never issued", not bad["ok"])

        await call(s, "browser_navigate", url=f"http://127.0.0.1:{srv.server_port}/")
        up = await call(s, "browser_upload", ref=await ref(s, "Resume file"), file="resume-acme-backend.pdf")
        got = await text(s, "resume-acme-backend.pdf") if up["ok"] else ""
        check(f"browser_upload into a file input ({got})", up["ok"] and got.startswith("resume-acme-backend.pdf "))
        up2 = await call(s, "browser_upload", ref=await ref(s, "Upload resume"), file="resume-acme-backend.pdf")
        check("browser_upload through a button that opens the file chooser",
              up2["ok"] and up2["data"]["uploaded"] == "resume-acme-backend.pdf")
        out = await call(s, "browser_upload", ref=await ref(s, "Resume file"), file=str(RUN / "secret.txt"))
        out2 = await call(s, "browser_upload", ref=await ref(s, "Resume file"), file="..\\secret.txt")
        check("a file outside the upload folders is refused (absolute and ..\\ path)",
              not out["ok"] and out["error"]["code"] == "POLICY" and not out2["ok"])

        ea = await call(s, "browser_click", ref=await ref(s, "Easy Apply"))
        sub = await call(s, "browser_click", ref=await ref(s, "Submit application"))
        check("'Easy Apply' is not held, 'Submit application' is", ea["ok"] and not sub["ok"]
              and sub["error"]["code"] == "APPROVAL")

        await asyncio.sleep(1.5)
        q = await call(s, "ask_user", question="What is your expected salary?")
        tid = q["data"]["task_id"]
        await asyncio.sleep(1.5)
        listed = [t for t in api("GET", "/api/tasks")["tasks"] if t["id"] == tid]
        api("POST", "/api/tasks/decide", {"id": tid, "decision": "answer", "answer": "90k USD, flexible"})
        got = (await call(s, "wait_for_user_tasks", task_ids=[tid], timeout_s=15))["data"]["tasks"][0]
        check(f"ask_user: shown in Mission Control, the typed answer comes back ({got['result']})",
              listed and listed[0]["kind"] == "question" and got["state"] == "done"
              and got["result"]["answer"] == "90k USD, flexible")

        # Word output, a file from the user through Mission Control, reading it masked, uploading it
        wd = await call(s, "make_document", name="cover-acme", format="docx",
                        markdown=f"# Cover letter\n\nDear team,\n\nI am **{name_ph}**, a backend engineer.\n\n- Python\n- SQL\n")
        import docx
        paras = [(p.style.name, p.text) for p in docx.Document(str(RESUMES / "cover-acme.docx")).paragraphs]
        check(f"make_document format=docx: a Word file with title, bold name filled in, bullets ({paras[:2]})",
              wd["ok"] and paras[0] == ("Title", "Cover letter") and any("Robert Williams" in t for _, t in paras)
              and sum(1 for st, _ in paras if st == "List Bullet") == 2)
        f = await call(s, "ask_user_for_file", prompt="Upload your latest resume")
        fid = f["data"]["task_id"]
        from playwright.async_api import async_playwright
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            page = await b.new_page()
            await page.goto(f"http://127.0.0.1:{PORT}/")
            await page.wait_for_selector("#othertasks .task input[type=file]", timeout=10000)
            await page.set_input_files("#othertasks .task input[type=file]", str(RUN / "secret.txt").replace(
                "secret.txt", "bad.exe") if (RUN / "bad.exe").write_bytes(b"MZ") else str(RUN / "bad.exe"))
            await page.click("#othertasks .task button:text('Send file')")
            await page.wait_for_timeout(1500)
            refused = await page.locator("#othertasks .task .st").first.inner_text()
            await page.set_input_files("#othertasks .task input[type=file]", str(pdf))
            await page.click("#othertasks .task button:text('Send file')")
            got = (await call(s, "wait_for_user_tasks", task_ids=[fid], timeout_s=15))["data"]["tasks"][0]
            await b.close()
        given = got["result"]["file"] if got["state"] == "done" else ""
        check(f"ask_user_for_file: a .exe is refused ('{refused[:40]}'), the PDF chosen in Mission Control arrives",
              "not allowed" in refused and given.endswith("resume-acme-backend.pdf"))
        rd = await call(s, "read_document", file=given)
        check("read_document: the user's PDF as text, name and email masked",
              rd["ok"] and "Backend engineer" in rd["data"]["text"] and "Robert" not in rd["data"]["text"]
              and "robert.williams" not in rd["data"]["text"])
        up3 = await call(s, "browser_upload", ref=await ref(s, "Resume file"), file=given)
        check("the user's file can be uploaded to the site", up3["ok"])
    finally:
        surface.shutdown()
        viewer.terminate()
        srv.shutdown()
    passed = sum(ok for _, ok in CHECKS)
    (RUN / "result.json").write_text(json.dumps(CHECKS, indent=2), encoding="utf-8")
    print(f"\n{passed}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return passed == len(CHECKS)


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
