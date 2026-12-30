"""Readable text from PDF, Word, Excel and other files, without any model.

The result is derived data kept next to the untouched original, with markers
([Page 3], [Sheet: Costs], row numbers) so every passage can be traced back.
What could not be read is reported, never guessed: a scanned page without a
text layer is listed as unread until the owner asks a model to transcribe it.
"""

import io
import re
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, Iterator, List, Tuple, Union
from xml.etree import ElementTree

MAX_SOURCE_BYTES = 40 * 1024 * 1024
MAX_TEXT_CHARS = 20_000_000
MAX_PART_BYTES = 80 * 1024 * 1024  # one unpacked part of a Word or Excel file
MAX_PAGES = 3000
MAX_SECONDS = 90
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}


class Unreadable(ValueError):
    """No text could be taken from the file; the original is still stored."""


def _pdf(path: Union[Path, io.BytesIO], max_pages: int = MAX_PAGES, max_seconds: float = MAX_SECONDS) -> Tuple[Iterator[str], Dict[str, Any]]:
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    info: Dict[str, Any] = {"method": "text layer of the PDF"}
    try:
        reader = PdfReader(path if isinstance(path, io.BytesIO) else str(path))
        if reader.is_encrypted and not reader.decrypt(""):
            raise Unreadable("The PDF is password-protected.")
        count = len(reader.pages)
    except (PyPdfError, OSError, ValueError, KeyError, RecursionError) as e:
        raise e if isinstance(e, Unreadable) else Unreadable(f"The PDF could not be opened ({type(e).__name__}).")
    info.update(pages=count, unread_pages=[])

    def lines():
        started = time.monotonic()
        for number in range(1, count + 1):
            if number > max_pages or time.monotonic() - started > max_seconds:
                info["unread_pages"] += range(number, count + 1)
                info["note"] = f"Reading stopped before page {number}: the file is too large or complex."
                return
            try:
                text = (reader.pages[number - 1].extract_text() or "").strip()
            except Exception:  # one damaged page must not lose the rest
                text = ""
            if len(text) < 8:
                info["unread_pages"].append(number)
            yield f"[Page {number}]"
            yield text or "(no readable text on this page)"
            yield ""
    return lines(), info


def pdf_text(data: bytes) -> str:
    """Text of a PDF found on the web, or "" if it holds none. Raises Unreadable."""
    lines, info = _pdf(io.BytesIO(data), max_pages=200, max_seconds=20)
    text = "\n".join(lines)
    if info.get("note"):
        text += f"\n[{info['note']}]"
    return text if len(info["unread_pages"]) < info["pages"] else ""


def _part(archive: zipfile.ZipFile, name: str) -> io.BytesIO:
    info = archive.getinfo(name)
    if info.file_size > MAX_PART_BYTES:
        raise Unreadable("The file unpacks to more than can be read safely.")
    data = archive.read(info)
    if b"<!DOCTYPE" in data[:4096] or b"<!ENTITY" in data[:65536]:
        raise Unreadable("The file contains XML declarations that are not accepted.")
    return io.BytesIO(data)


W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _docx(path: Path) -> Tuple[Iterator[str], Dict[str, Any]]:
    archive = zipfile.ZipFile(path)
    body = ElementTree.parse(_part(archive, "word/document.xml")).getroot().find(f"{W}body")
    names = set(archive.namelist())
    info: Dict[str, Any] = {"method": "text of the Word document"}
    images = sum(1 for n in names if n.startswith("word/media/"))
    if images:
        info["note"] = f"{images} picture(s) in the document are not read."

    def paragraph(p) -> str:
        out = []
        for node in p.iter():
            if node.tag == f"{W}t":
                out.append(node.text or "")
            elif node.tag == f"{W}tab":
                out.append("\t")
            elif node.tag in (f"{W}br", f"{W}cr"):
                out.append("\n")
        style = p.find(f"{W}pPr/{W}pStyle")
        level = re.match(r"Heading(\d)", style.get(f"{W}val") or "") if style is not None else None
        return ("#" * int(level[1]) + " " if level else "") + "".join(out)

    def lines():
        for block in body if body is not None else []:
            if block.tag == f"{W}p":
                yield paragraph(block)
            elif block.tag == f"{W}tbl":
                for row in block.iter(f"{W}tr"):
                    yield " | ".join(" ".join(paragraph(p) for p in cell.iter(f"{W}p")) for cell in row.iter(f"{W}tc"))
                yield ""
        for name, title in (("word/footnotes.xml", "Footnotes"), ("word/comments.xml", "Comments")):
            if name in names:
                notes = [paragraph(p) for p in ElementTree.parse(_part(archive, name)).getroot().iter(f"{W}p")]
                if any(n.strip() for n in notes):
                    yield f"[{title}]"
                    yield from (n for n in notes if n.strip())
    return lines(), info


S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def _xlsx(path: Path) -> Tuple[Iterator[str], Dict[str, Any]]:
    archive = zipfile.ZipFile(path)
    names = set(archive.namelist())
    shared: List[str] = []
    if "xl/sharedStrings.xml" in names:
        shared = ["".join(t.text or "" for t in si.iter(f"{S}t"))
                  for si in ElementTree.parse(_part(archive, "xl/sharedStrings.xml")).getroot().iter(f"{S}si")]
    targets = {r.get("Id"): r.get("Target") for r in ElementTree.parse(_part(archive, "xl/_rels/workbook.xml.rels")).getroot()}
    sheets = [(s.get("name"), s.get("state"), targets.get(s.get(f"{R}id")) or "") for s in
              ElementTree.parse(_part(archive, "xl/workbook.xml")).getroot().iter(f"{S}sheet")]
    info = {"method": "cell values of the workbook",
            "note": "Dates appear as Excel day numbers. Charts and formatting are not read. Formulas follow their last saved value."}

    def lines():
        for title, state, target in sheets:
            name = target.lstrip("/") if target.startswith("/") else f"xl/{target}"
            yield f"[Sheet: {title}{' (hidden)' if state in ('hidden', 'veryHidden') else ''}]"
            if name not in names:
                yield "(not a worksheet)"
                continue
            for _, row in ElementTree.iterparse(_part(archive, name)):
                if row.tag != f"{S}row":
                    continue
                cells = []
                for c in row.iter(f"{S}c"):
                    value, formula = c.find(f"{S}v"), c.find(f"{S}f")
                    text = (value.text or "") if value is not None else "".join(t.text or "" for t in c.iter(f"{S}t"))
                    if c.get("t") == "s" and text.isdigit() and int(text) < len(shared):
                        text = shared[int(text)]
                    if formula is not None and formula.text:
                        text += f" [={formula.text}]"
                    if text:
                        cells.append(f"{re.sub(r'[0-9]+', '', c.get('r') or '')}: {' '.join(text.split())}")
                if cells:
                    yield f"Row {row.get('r')} | " + " | ".join(cells)
                row.clear()
            yield ""
    return lines(), info


READERS = {"pdf": _pdf, "docx": _docx, "xlsx": _xlsx}
SIGNATURES = {"pdf": (b"%PDF",), "docx": (b"PK\x03\x04",), "xlsx": (b"PK\x03\x04",),
              "image": (b"\x89PNG", b"\xff\xd8\xff", b"RIFF", b"GIF8")}


def write_text(source: Path, kind: str, target: Path) -> Dict[str, Any]:
    """Write the readable text of `source` to `target`. Returns how it was read and what was not. Raises Unreadable."""
    if source.stat().st_size > MAX_SOURCE_BYTES:
        raise Unreadable(f"Text is only taken from files up to {MAX_SOURCE_BYTES // (1024 * 1024)} MB.")
    chars = lines = 0
    try:
        content, info = READERS[kind](source)
        with open(target, "w", encoding="utf-8", newline="\n") as out:
            for block in content:
                clean = block.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")
                out.write(clean + "\n")
                chars += len(clean)
                lines += clean.count("\n") + 1
                if chars > MAX_TEXT_CHARS:
                    info["note"] = "Only the first part was read: the text is too long."
                    break
    except Unreadable:
        target.unlink(missing_ok=True)
        raise
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError, OSError, ValueError, RuntimeError, NotImplementedError) as e:
        target.unlink(missing_ok=True)
        raise Unreadable(f"The file could not be read ({type(e).__name__}).")
    return {**info, "chars": chars, "lines": lines}


def page_images(path: Path, pages: List[int]) -> Dict[int, Tuple[str, bytes]]:
    """The scanned picture of each given PDF page, where the page is one stored JPEG. Others are left out."""
    from pypdf import PdfReader

    out: Dict[int, Tuple[str, bytes]] = {}
    reader = PdfReader(str(path))
    if reader.is_encrypted:
        reader.decrypt("")
    for number in pages:
        try:
            objects = reader.pages[number - 1]["/Resources"]["/XObject"].get_object()
            pictures = [o for o in (objects[k].get_object() for k in objects) if o.get("/Subtype") == "/Image"]
            best = max(pictures, key=lambda o: int(o.get("/Width", 0)) * int(o.get("/Height", 0)))
            if best.get("/Filter") in ("/DCTDecode", ["/DCTDecode"]):
                out[number] = ("image/jpeg", best._data)
        except Exception:
            continue
    return out
