"""An Excel file (.xlsx, .xlsm) as CSV text, one block per visible sheet: what a person sees in the cells, read with the standard library.
shortcut: number formats other than dates, times and leading zeros are left out (a price is 1234.5); charts and comments too."""
from __future__ import annotations

import csv
import io
import re
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath

from ...core.errors import ChopperError, Code
from ...core.settings import profile_settings

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_DATES = {*range(14, 23), *range(45, 48)}  # Excel's built-in date and time formats


def _words(el: ET.Element) -> str:
    """The text of a cell, without the reading aids Japanese files keep beside it."""
    return "".join(t.text or "" for part in ([el] if el.find(_NS + "r") is None else el.findall(_NS + "r")) for t in part.findall(_NS + "t"))


def _formats(z: zipfile.ZipFile) -> list[str]:
    """For each cell style: 'date', '00000' (that many digits) or ''."""
    if "xl/styles.xml" not in z.namelist():
        return []
    root = ET.fromstring(z.read("xl/styles.xml"))
    own = {int(f.get("numFmtId")): f.get("formatCode", "") for f in root.iter(_NS + "numFmt")}
    out = []
    for xf in root.find(_NS + "cellXfs") or []:
        n = int(xf.get("numFmtId", 0))
        plain = re.sub(r'"[^"]*"|\\.|\[[^\]]*\]', "", own.get(n, "")).split(";")[0]
        out.append("date" if n in _DATES or re.search(r"[dmyhs]", plain, re.I) else plain if re.fullmatch("0{2,}", plain) else "")
    return out


def _value(c: ET.Element, words: list[str], formats: list[str], day0: datetime) -> str:
    kind, v = c.get("t", "n"), c.findtext(_NS + "v") or ""
    if kind == "s":
        return words[int(v)] if v else ""
    if kind == "inlineStr":
        return _words(c.find(_NS + "is"))
    if kind == "b":
        return "TRUE" if v == "1" else "FALSE"
    if kind != "n" or not v:
        return v
    style = int(c.get("s", 0))
    fmt, num = formats[style] if style < len(formats) else "", float(v)
    if fmt == "date":
        t = day0 + timedelta(seconds=round(num * 86400))
        return t.strftime("%H:%M:%S") if num < 1 else t.strftime("%Y-%m-%d") if num == int(num) else t.strftime("%Y-%m-%d %H:%M:%S")
    text = str(int(num)) if num == int(num) and abs(num) < 1e15 else repr(num)
    return text.zfill(len(fmt)) if fmt and num >= 0 else text


def _column(ref: str) -> int:
    n = 0
    for ch in re.match("[A-Z]+", ref)[0]:
        n = n * 26 + ord(ch) - 64
    return n - 1


def as_text(path: Path) -> str:
    with zipfile.ZipFile(path) as z:
        if sum(i.file_size for i in z.infolist()) > profile_settings().sheet_max_mb * 1024 * 1024:
            raise ChopperError(Code.POLICY, f"this Excel file is larger than {profile_settings().sheet_max_mb} MB inside", file=path.name)
        words = [_words(si) for si in ET.fromstring(z.read("xl/sharedStrings.xml"))] if "xl/sharedStrings.xml" in z.namelist() else []
        formats, book = _formats(z), ET.fromstring(z.read("xl/workbook.xml"))
        props = book.find(_NS + "workbookPr")
        day0 = datetime(1904, 1, 1) if props is not None and props.get("date1904") in ("1", "true") else datetime(1899, 12, 30)
        files = {r.get("Id"): r.get("Target") for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))}
        blocks = []
        for s in book.iter(_NS + "sheet"):
            target = files.get(s.get(_REL)) or ""
            name = target.lstrip("/") if target.startswith("/") else str(PurePosixPath("xl") / target)
            if s.get("state", "visible") != "visible" or "worksheets/" not in name:  # hidden, or only a chart
                continue
            out, rows = io.StringIO(), []
            for r in ET.fromstring(z.read(name)).iter(_NS + "row"):
                cells: list[str] = []
                for c in r.iter(_NS + "c"):
                    at = _column(c.get("r")) if c.get("r") else len(cells)
                    cells += [""] * (at + 1 - len(cells))
                    cells[at] = _value(c, words, formats, day0)
                if any(cells):
                    rows.append(cells)
            width = max(map(len, rows), default=0)
            csv.writer(out, lineterminator="\n").writerows(r + [""] * (width - len(r)) for r in rows)
            blocks.append((s.get("name"), out.getvalue()))
    return blocks[0][1] if len(blocks) == 1 else "\n".join(f"Sheet: {n}\n{t}" for n, t in blocks)
