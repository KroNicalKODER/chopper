"""Any file the user hands over: lists and other text redacted, pictures as pictures, programs refused.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_any_file.py   (cwd = chopper/)
"""
import asyncio
import base64
import io
import json
import os
import subprocess
import sys
import zipfile
import time
from pathlib import Path

RUN = Path(__file__).resolve().parents[2] / "artifacts" / time.strftime("%Y%m%d_%H%M%S_verify_any_file")
RUN.mkdir(parents=True)
PORT = 8853
os.environ.update(CHOPPER_VIEWER_LOCK="false", CHOPPER_DB=str(RUN / "chopper.db"), CHOPPER_LOGS_DIR=str(RUN / "logs"),
                  CHOPPER_DATA_DIR=str(RUN / "data"), CHOPPER_AGENT_ADAPTER="stub", CHOPPER_VIEWER_PORT=str(PORT),
                  CHOPPER_PROFILE_UPLOADS_DIR=str(RUN / "uploads"), CHOPPER_PROFILE_RESUMES_DIR=str(RUN / "resumes"),
                  CHOPPER_TASKS_OPEN_VIEWER="false", CHOPPER_BROWSER_HEADLESS="true", CHOPPER_BROWSER_PERSISTENT="false")

from PIL import Image  # noqa: E402
from playwright.async_api import async_playwright  # noqa: E402

from chopper.mcp.server import build_server  # noqa: E402

CHECKS = []


def check(name, cond):
    CHECKS.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}: {name}", flush=True)


def excel(path):
    """A small Excel file: a date, a code with a leading zero, an empty cell, a hidden sheet, a second sheet."""
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    sheet = lambda cells: f"<worksheet {ns}><sheetData>{cells}</sheetData></worksheet>"
    word = lambda ref, n: f'<c r="{ref}" t="s"><v>{n}</v></c>'
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/workbook.xml", f'<workbook {ns}><sheets><sheet name="Orders" r:id="a"/><sheet name="Old" state="hidden" r:id="b"/>'
                                      f'<sheet name="Notes" r:id="c"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", "<Relationships>" + "".join(
            f'<Relationship Id="{i}" Target="worksheets/sheet{n}.xml"/>' for n, i in enumerate("abc", 1)) + "</Relationships>")
        z.writestr("xl/styles.xml", f'<styleSheet {ns}><numFmts><numFmt numFmtId="164" formatCode="00000"/></numFmts><cellXfs>'
                                    '<xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="164"/></cellXfs></styleSheet>')
        z.writestr("xl/sharedStrings.xml", f"<sst {ns}>" + "".join(f"<si><t>{t}</t></si>" for t in ("coffee", "first", "code", "price", "Roast, dark", "OLDPRICE", "call back")) + "</sst>")
        z.writestr("xl/worksheets/sheet1.xml", sheet(f'<row r="1">{word("A1", 0)}{word("B1", 1)}{word("C1", 2)}{word("E1", 3)}</row><row r="2">{word("A2", 4)}'
                                                     '<c r="B2" s="1"><v>46391</v></c><c r="C2" s="2"><v>1067</v></c><c r="E2"><v>12.5</v></c></row>'))
        z.writestr("xl/worksheets/sheet2.xml", sheet(f'<row r="1">{word("A1", 5)}</row>'))
        z.writestr("xl/worksheets/sheet3.xml", sheet(f'<row r="1">{word("A1", 6)}</row>'))


def files():
    src = RUN / "mine"
    src.mkdir()
    rows = "".join(f"Robert Williams,robert.williams{i}@example.com,Zürich,{i}\n" for i in range(400))
    (src / "excel.csv").write_bytes(("name,email,city,bags\n" + rows).encode("cp1252"))
    (src / "sheet.tsv").write_text("coffee\tprice\nEspresso Blend\t12\n", encoding="utf-16")
    photo = Image.new("RGB", (4000, 3000), (200, 30, 30))
    exif = Image.Exif()
    exif[0x010F] = "SECRETCAMERA"
    photo.save(src / "photo.jpg", exif=exif)
    logo = Image.new("RGBA", (200, 100), (0, 0, 0, 0))
    logo.save(src / "logo.png")
    excel(src / "orders.xlsx")
    (src / "archive.zip").write_bytes(b"PK\x03\x04\0\0\0\0")
    (src / "tool.exe").write_bytes(b"MZ\0\0")
    return src


async def main():
    src, s = files(), build_server()

    async def call(tool, **args):
        out = await s.call_tool(tool, args)
        content = out.content if hasattr(out, "content") else out
        image = next((base64.b64decode(c.data) for c in content if c.type == "image"), None)
        return json.loads(content[0].text), image

    app = subprocess.Popen([sys.executable, "-m", "chopper.viewer"], env=os.environ.copy(), stdout=subprocess.DEVNULL,
                           stderr=open(RUN / "viewer_stderr.log", "w"))
    try:
        await asyncio.sleep(3)
        async with async_playwright() as pw:
            b = await pw.chromium.launch()
            page = await b.new_page(viewport={"width": 1400, "height": 850})
            await page.goto(f"http://127.0.0.1:{PORT}/")
            card = "#othertasks .task"

            async def choose(name):
                await page.set_input_files(f"{card} input[type=file]", str(src / name))
                await page.click(f"{card} button:text('Send file')")

            async def give(name):
                task = (await call("ask_user_for_file", prompt=f"Give me {name}"))[0]["data"]["task_id"]
                await page.wait_for_selector(f"{card}:has-text('Give me {name}') input[type=file]", timeout=15000)
                if name == "excel.csv":
                    await page.screenshot(path=RUN / "card.png")
                    text = await page.inner_text(card)
                    check("1 the card says that a picture cannot be hidden from the AI", "sees it as it is" in text)
                    await choose("tool.exe")
                    await page.wait_for_function("[...document.querySelectorAll('#othertasks .st')].some(e => "
                                                 "e.textContent.includes('not allowed'))")
                    check("2 a program is refused", not list(RUN.glob("uploads/**/*.exe")))
                await choose(name)
                done = (await call("wait_for_user_tasks", task_ids=[task], timeout_s=20))[0]["data"]["tasks"][0]
                await page.wait_for_function(f"!document.querySelector('{card} input[type=file]')")
                return done["result"]["file"]

            csv = await give("excel.csv")
            text, at, pages = "", 0, 0
            while at is not None and pages < 20:
                out, _ = await call("read_document", file=csv, offset=at)
                text, at, pages = text + out["data"]["text"], out["data"]["next_offset"], pages + 1
            lines = text.strip().splitlines()
            check(f"3 a CSV as Excel writes it is read whole, in {pages} pages", len(lines) == 401 and pages > 1
                  and lines[0] == "name,email,city,bags" and lines[-1].endswith(",399"))
            check("4 its emails and names are hidden, no placeholder is cut", "@example" not in text and "Williams" not in text
                  and all(line.count("{{") == line.count("}}") >= 2 for line in lines[1:]))
            out, _ = await call("read_document", file=await give("sheet.tsv"))
            check("5 a text file of another kind and encoding is read", "Espresso Blend\t12" in out["data"]["text"])
            out, image = await call("read_document", file=await give("photo.jpg"))
            seen = Image.open(io.BytesIO(image)) if image else None
            check("6 a photo comes as a picture, smaller, without its camera data", seen and max(seen.size) == 1568
                  and b"SECRETCAMERA" not in image and seen.getpixel((9, 9))[0] > 150)
            out, image = await call("read_document", file=await give("logo.png"))
            check("7 see-through parts of a picture are white", image and Image.open(io.BytesIO(image)).getpixel((5, 5)) == (255, 255, 255))
            out, image = await call("read_document", file=await give("archive.zip"))
            check(f"8 a file that is no text is refused with a way out ({out['error']['message'][:50]})", not out["ok"] and not image)
            out, _ = await call("read_document", file=await give("orders.xlsx"))
            check("12 an Excel file is read as its cells are seen, the hidden sheet is not", out["ok"] and '"Roast, dark",2027-01-04,01067,,12.5' in out["data"]["text"]
                  and "call back" in out["data"]["text"] and "OLDPRICE" not in out["data"]["text"])
            await b.close()
        (RUN / "resumes").mkdir(exist_ok=True)
        Image.new("RGB", (50, 50)).save(RUN / "resumes" / "own.png")
        out, image = await call("read_document", file="own.png")
        check("9 a picture the user did not hand over is not shown", not out["ok"] and not image)
        out, image = await call("read_document", file=str(src / "photo.jpg"))
        check("10 a file outside Chopper's folders is refused", not out["ok"] and not image)
        import sqlite3
        kinds = [r[0] for r in sqlite3.connect(RUN / "chopper.db").execute("select kind from audit_event")]
        check("11 each picture the AI got is in the audit list", kinds.count("file_picture") == 2)
    finally:
        app.terminate()
    print(f"{sum(CHECKS)}/{len(CHECKS)} checks passed; artifacts in {RUN}")
    return len(CHECKS) == 12 and all(CHECKS)


ok = asyncio.run(main())
sys.stdout.flush()
os._exit(0 if ok else 1)
