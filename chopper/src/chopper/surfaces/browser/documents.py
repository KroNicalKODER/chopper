"""Documents: the user's profile, files the user hands over, and documents the agent writes (2026-11-04).

data/profile/ holds the user's base resume and a standard-answers file (answers.*); data/uploads/ holds files the user
gave through a "file" task. The agent reads them redacted (names, contacts, places become placeholders). It writes
documents (a resume, a cover letter...) in Markdown with those placeholders; make_document resolves them in process and
renders a PDF or a Word file into data/resumes/. Only files under the upload folders can be uploaded by browser_upload.
"""
from __future__ import annotations

import io
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from ...core.errors import ChopperError, Code
from ...core.paths import DATA_DIR, DOWNLOADS_DIR
from ...core.privacy import browser_args
from ...core.redaction import get_redactor
from ...core.result import err, ok
from ...core.settings import browser_settings, profile_settings

NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,60}$")
_RENDER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="chopper-pdf")  # sync Playwright is thread-bound
_RLOCK = threading.Lock()
_STYLE = """body{font:10.5pt/1.4 'Segoe UI',Arial,sans-serif;color:#111;margin:0}
h1{font-size:20pt;margin:0 0 2pt}h2{font-size:12pt;border-bottom:1px solid #999;margin:12pt 0 4pt;padding-bottom:2pt}
h3{font-size:11pt;margin:8pt 0 2pt}p{margin:2pt 0 4pt}ul{margin:2pt 0 4pt 16pt;padding:0}li{margin:1pt 0}
a{color:#114}table{border-collapse:collapse;margin:4pt 0 6pt}th,td{border:1px solid #bbb;padding:3pt 6pt;text-align:left;vertical-align:top}
th{background:#eee}"""


def profile_dir() -> Path:
    return Path(profile_settings().profile_dir or DATA_DIR / "profile")


def resumes_dir() -> Path:
    return Path(profile_settings().resumes_dir or DATA_DIR / "resumes")


def uploads_dir() -> Path:
    return Path(profile_settings().uploads_dir or DATA_DIR / "uploads")


def upload_dirs() -> list[Path]:
    return [resumes_dir(), profile_dir(), uploads_dir(), files_dir(), *(Path(p) for p in profile_settings().extra_upload_dirs)]


def _text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        from pypdf import PdfReader
        return "\n".join(page.extract_text() or "" for page in PdfReader(str(path)).pages)
    if suffix == ".docx":
        import docx
        return "\n".join(p.text for p in docx.Document(str(path)).paragraphs)
    if suffix in (".xlsx", ".xlsm"):
        from . import sheets
        return sheets.as_text(path)
    data = path.read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    if b"\0" in data:
        raise ChopperError(Code.POLICY, "Chopper cannot read this kind of file as text; ask the user for it as PDF, Word, Excel (.xlsx), CSV or text",
                           file=path.name)
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")  # what Excel on Windows writes for a plain CSV


def _image(path: Path) -> bytes | None:
    """A picture file as a JPEG of a sensible size, without the place and camera data in it; None = not a picture."""
    from PIL import Image, ImageOps, UnidentifiedImageError
    cfg = browser_settings()
    try:
        with Image.open(path) as img:
            img = ImageOps.exif_transpose(img)
            img.thumbnail((profile_settings().image_max_px,) * 2)
            out = io.BytesIO()
            rgba = img.convert("RGBA")  # see-through parts become white, not black
            Image.alpha_composite(Image.new("RGBA", rgba.size, "white"), rgba).convert("RGB").save(
                out, "JPEG", quality=cfg.picture_quality)
            return out.getvalue()
    except UnidentifiedImageError:
        return None


def read_profile() -> dict[str, Any]:
    """The base resume and standard answers, redacted. Answers files are named answers.*; everything else is a resume."""
    folder = profile_dir()
    files = sorted(p for p in folder.glob("*") if p.is_file() and p.suffix.lower() in (".md", ".txt", ".pdf", ".docx"))
    if not files:
        return err(Code.NOT_FOUND, f"no profile files yet: ask the user to put their resume (and an answers.md with "
                                   f"standard answers) into {folder}", {"folder": str(folder)})
    limit, red = profile_settings().read_max_chars, get_redactor()
    out: dict[str, Any] = {"resume": [], "answers": []}
    try:
        for p in files:
            kind = "answers" if p.stem.lower().startswith("answers") else "resume"
            text = red.redact(_text(p)) or ""
            out[kind].append({"file": p.name, "text": text[:limit], "truncated": len(text) > limit})
    except ChopperError as exc:
        return err(exc.code, exc.message, exc.details)
    return ok(out, resolved_by="profile_files")


def _render(html: str, dest: Path) -> int:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:  # a private headless browser: page.pdf needs headless, nothing is shared or kept
        chrome = browser_settings().find_chrome() if browser_settings().mode == "chrome" else None  # then no Chromium was downloaded
        browser = pw.chromium.launch(headless=True, args=browser_args(()), executable_path=chrome,
                                     channel=None if chrome else "chromium")  # "chromium": or it wants a second, headless-only download
        try:
            page = browser.new_page()
            page.set_content(html, wait_until="load")
            page.pdf(path=str(dest), format=profile_settings().page_format, print_background=True,
                     margin={"top": "14mm", "bottom": "14mm", "left": "15mm", "right": "15mm"})
            return page.evaluate("() => Math.max(1, Math.ceil(document.body.scrollHeight / 1050))")
        finally:
            browser.close()


def _docx(markdown: str, dest: Path) -> None:
    """Markdown -> Word: headings, paragraphs, bullet and numbered lists, bold and italic."""
    import docx
    from markdown_it import MarkdownIt

    doc, para, style, lists = docx.Document(), None, None, []
    for tok in MarkdownIt("commonmark").parse(markdown):
        if tok.type in ("bullet_list_open", "ordered_list_open"):
            lists.append("List Bullet" if tok.type == "bullet_list_open" else "List Number")
        elif tok.type in ("bullet_list_close", "ordered_list_close"):
            lists.pop()
        elif tok.type == "heading_open":
            style = f"Heading {min(int(tok.tag[1]), 3)}" if tok.tag != "h1" else "Title"
        elif tok.type == "paragraph_open":
            style = lists[-1] if lists else None
        elif tok.type == "inline":
            para, bold, italic = doc.add_paragraph(style=style), False, False
            for child in tok.children or []:
                if child.type in ("strong_open", "strong_close"):
                    bold = child.type == "strong_open"
                elif child.type in ("em_open", "em_close"):
                    italic = child.type == "em_open"
                elif child.type in ("text", "code_inline"):
                    run = para.add_run(child.content)
                    run.bold, run.italic = bold or None, italic or None
                elif child.type in ("softbreak", "hardbreak"):
                    para.add_run().add_break()
            style = None
    doc.save(str(dest))


def make_document(name: str, markdown: str, fmt: str = "pdf") -> dict[str, Any]:
    """Markdown (placeholders allowed) -> data/resumes/<name>.pdf|.docx, the user's real details filled in here only."""
    if not NAME_RE.match(name or ""):
        return err(Code.POLICY, "name must be 1-60 letters, digits, '_' or '-', e.g. 'resume-acme-backend'")
    if fmt not in ("pdf", "docx"):
        return err(Code.POLICY, "format must be pdf or docx")
    if not markdown.strip():
        return err(Code.POLICY, "markdown must not be empty")
    try:
        body = get_redactor().resolve(markdown)
    except ChopperError as exc:
        return err(exc.code, exc.message, exc.details)
    folder = resumes_dir()
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"{name}.{fmt}"
    if fmt == "docx":
        try:
            _docx(body, dest)
        except Exception as exc:
            return err(Code.INTERNAL, f"writing the Word file failed: {type(exc).__name__}: {exc}")
        return ok({"file": str(dest), "name": dest.name}, resolved_by="python_docx")
    from jinja2 import Environment
    from markdown_it import MarkdownIt

    html = Environment(autoescape=True).from_string(
        "<!doctype html><html><head><meta charset='utf-8'><style>{{ style|safe }}</style></head><body>{{ body|safe }}"
        "</body></html>").render(style=_STYLE, body=MarkdownIt("commonmark", {"html": False}).enable("table").render(body))
    dest.with_suffix(".html").write_text(html, encoding="utf-8")  # a preview next to the PDF
    with _RLOCK:
        try:
            pages = _RENDER.submit(_render, html, dest).result(timeout=120)
        except Exception as exc:
            return err(Code.BROWSER, f"rendering the PDF failed: {type(exc).__name__}: {exc}")
    return ok({"file": str(dest), "name": dest.name, "preview": dest.with_suffix(".html").name, "pages_estimate": pages},
              resolved_by="chromium_pdf")


def files_dir() -> Path:
    return Path(profile_settings().files_dir or DATA_DIR / "files")


def save_text(name: str, text: str, append: bool = False) -> dict[str, Any]:
    """Text (placeholders, {{copied:name}} allowed) -> data/files/<name>.txt. Never overwrites: a taken name gets a number."""
    name = name.removesuffix(".txt").strip()
    if not NAME_RE.match(name):
        return err(Code.POLICY, "name must be 1-60 letters, digits, '_' or '-', e.g. 'chatgpt-answers'")
    if not text.strip():
        return err(Code.POLICY, "text must not be empty")
    try:
        body = get_redactor().resolve(text)
    except ChopperError as exc:
        return err(exc.code, exc.message, exc.details)
    folder = files_dir()
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"{name}.txt"
    if append and dest.exists():
        with dest.open("a", encoding="utf-8") as f:
            f.write("\n" + body.rstrip() + "\n")
    else:
        for n in range(2, 10_000):
            try:
                with dest.open("x", encoding="utf-8") as f:
                    f.write(body.rstrip() + "\n")
                break
            except FileExistsError:
                dest = folder / f"{name}-{n}.txt"
        else:
            return err(Code.POLICY, "too many files with this name; choose another")
    return ok({"file": str(dest), "name": dest.name, "chars": len(body), "appended": append}, evidence=[],
              resolved_by="text_file")


def read_document(file: str, offset: int = 0, max_chars: int | None = None) -> tuple[dict[str, Any], bytes | None]:
    """A file the user gave or the agent made (upload folders and downloads only), as redacted text, paged like browser_read_text.
    A picture comes as it is, and only one the user handed over: the card they did it on says the AI sees it."""
    from .surface import redacted_page
    limit = profile_settings().read_max_chars
    cap = min(max_chars or limit, limit)
    if offset < 0 or cap < 1:
        return err(Code.POLICY, "offset must be >= 0 and max_chars >= 1"), None
    try:
        path = upload_path(file, reading=(DOWNLOADS_DIR,))
        if image := _image(path):
            if not path.is_relative_to(uploads_dir().resolve()):
                return err(Code.POLICY, "pictures only from files the user gave you (ask_user_for_file)"), None
            return ok({"file": path.name, "picture": True}, resolved_by="document_picture"), image
        page = redacted_page(_text(path), offset, cap)
    except ChopperError as exc:
        return err(exc.code, exc.message, exc.details), None
    except Exception as exc:
        return err(Code.INTERNAL, f"reading the file failed: {type(exc).__name__}: {exc}"), None
    return ok({"file": path.name, **page}, resolved_by="document_text"), None


def upload_path(file: str, reading: tuple[Path, ...] = ()) -> Path:
    """A file the agent may upload: inside an upload folder, existing. Placeholders resolve first. reading: folders to read from only."""
    dirs = [*upload_dirs(), *reading]
    path = Path(get_redactor().resolve(file))
    if not path.is_absolute():  # a bare name: the documents folder first, then the user's uploads
        path = next((d / path for d in (resumes_dir(), uploads_dir(), files_dir(), *reading) if (d / path).exists()), resumes_dir() / path)
    path = path.resolve()
    if not any(path.is_relative_to(d.resolve()) for d in dirs):
        raise ChopperError(Code.POLICY, "this tool takes only files in Chopper's upload folders; read any other text file with run_command",
                           allowed=[str(d) for d in dirs])
    if not path.is_file():
        raise ChopperError(Code.NOT_FOUND, "no such file to upload", file=path.name)
    return path
