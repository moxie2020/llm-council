"""Readable text from PDF, Word, Excel and other files, without any model.

The result is derived data kept next to the untouched original, with markers
([Page 3], [Sheet: Costs], row numbers) so every passage can be traced back.
What could not be read is reported, never guessed: a scanned page without a
text layer is listed as unread until the owner asks a model to transcribe it.

Files can come from strangers, and a small one can unpack to gigabytes or keep
a reader busy for hours. So each is read in a process of its own, one at a
time, with a limit on memory and time and without the app's passwords and keys.
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, Iterator, List, Tuple, Union
from xml.etree import ElementTree

MAX_SOURCE_BYTES = 40 * 1024 * 1024
MAX_TEXT_CHARS = 20_000_000
MAX_PART_BYTES = 300 * 1024 * 1024  # one unpacked part of a Word or Excel file; it is read piece by piece
MAX_PAGES = 3000
MAX_SECONDS = 90
MAX_MEMORY_BYTES = 300 * 1024 * 1024  # of the reading process; the app itself needs the rest of a small server
KILL_SECONDS = 180
WAIT_SECONDS = 180  # for files that are being read before this one
WEB_SECONDS, WEB_WAIT_SECONDS = 25, 30  # for a PDF found on the web
WEB_PAGES = 200
WEB_CHARS = 2_000_000
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}


class Unreadable(ValueError):
    """No text could be taken from the file; the original is still stored."""


def _pdf(path: Path, max_pages: int = MAX_PAGES, max_seconds: float = MAX_SECONDS) -> Tuple[Iterator[str], Dict[str, Any]]:
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    info: Dict[str, Any] = {"method": "text layer of the PDF"}
    try:
        reader = PdfReader(str(path))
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


def _part(archive: zipfile.ZipFile, name: str) -> Any:
    info = archive.getinfo(name)
    if info.file_size > MAX_PART_BYTES:
        raise Unreadable("The file unpacks to more than can be read safely.")
    with archive.open(info) as f:
        start = f.read(65536)
    if b"<!DOCTYPE" in start or b"<!ENTITY" in start:
        raise Unreadable("The file contains XML declarations that are not accepted.")
    return archive.open(info)


def _children(part: Any, parent_tag: str) -> Iterator[ElementTree.Element]:
    """What stands directly in one element of an XML file, piece by piece, so a long file never sits in memory whole."""
    parent, depth, level = None, 0, 0
    for event, node in ElementTree.iterparse(part, events=("start", "end")):
        if event == "start":
            depth += 1
            if parent is None and node.tag == parent_tag:
                parent, level = node, depth
            continue
        depth -= 1
        if parent is not None and depth == level:
            yield node
            parent.clear()
        elif depth < level:
            parent = None


W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _docx(path: Path) -> Tuple[Iterator[str], Dict[str, Any]]:
    archive = zipfile.ZipFile(path)
    names = set(archive.namelist())
    info: Dict[str, Any] = {"method": "text of the Word document"}
    images = sum(1 for n in names if n.startswith("word/media/"))
    unread = ([f"{images} picture(s)"] if images else []) + (
        ["headers and footers"] if any(re.match(r"word/(header|footer)\d*\.xml", n) for n in names) else [])
    if unread:
        info["note"] = f"Not read: {', '.join(unread)}."
    document = _part(archive, "word/document.xml")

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
        for block in _children(document, f"{W}body"):
            if block.tag == f"{W}tbl":
                for row in block.iter(f"{W}tr"):
                    yield " | ".join(" ".join(paragraph(p) for p in cell.iter(f"{W}p")) for cell in row.iter(f"{W}tc"))
                yield ""
            else:  # a paragraph, or something that contains some, such as a form field or a table of contents
                yield from (paragraph(p) for p in block.iter(f"{W}p"))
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
        shared = ["".join(t.text or "" for t in si.iter(f"{S}t")) for si in _children(_part(archive, "xl/sharedStrings.xml"), f"{S}sst")]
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
            for row in _children(_part(archive, name), f"{S}sheetData"):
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
            yield ""
    return lines(), info


READERS = {"pdf": _pdf, "docx": _docx, "xlsx": _xlsx}
SIGNATURES = {"pdf": (b"%PDF",), "docx": (b"PK\x03\x04",), "xlsx": (b"PK\x03\x04",),
              "image": (b"\x89PNG", b"\xff\xd8\xff", b"RIFF", b"GIF8")}


def _write(content: Iterator[str], info: Dict[str, Any], target: Path, most: int = MAX_TEXT_CHARS) -> Dict[str, Any]:
    chars = lines = 0
    until = time.monotonic() + (KILL_SECONDS + MAX_SECONDS) / 2
    with open(target, "w", encoding="utf-8", newline="\n") as out:
        for block in content:
            clean = block.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")
            out.write(clean + "\n")
            chars += len(clean)
            lines += clean.count("\n") + 1
            if chars > most or time.monotonic() > until:
                info["note"] = f"Only the first part was read: {'the text is too long' if chars > most else 'it took too long'}."
                break
    return {**info, "chars": chars, "lines": lines}


# --- What the app calls ----------------------------------------------------------------------

_turn = threading.Lock()  # one file at a time: a small server has memory for one


def write_text(source: Path, kind: str, target: Path) -> Dict[str, Any]:
    """Write the readable text of `source` to `target`. Returns how it was read and what was not. Raises Unreadable."""
    if source.stat().st_size > MAX_SOURCE_BYTES:
        raise Unreadable(f"Text is only taken from files up to {MAX_SOURCE_BYTES // (1024 * 1024)} MB.")
    try:
        return _apart("text", KILL_SECONDS, source, kind, target)
    except Unreadable:
        target.unlink(missing_ok=True)
        raise


def pdf_text(data: Union[bytes, bytearray]) -> str:
    """Text of a PDF found on the web, or "" if it holds none. Raises Unreadable."""
    with tempfile.TemporaryDirectory(prefix="pdf-") as folder:
        source, target = Path(folder) / "page.pdf", Path(folder) / "page.txt"
        source.write_bytes(data)
        info = _apart("web", WEB_SECONDS, source, target, wait=WEB_WAIT_SECONDS)
        if len(info["unread_pages"]) >= info["pages"]:
            return ""
        return target.read_text(encoding="utf-8") + (f"[{info['note']}]" if info.get("note") else "")


def page_images(path: Path, pages: List[int]) -> Dict[int, Tuple[str, bytes]]:
    """The scanned picture of each given PDF page, where the page is one stored JPEG. Others are left out."""
    with tempfile.TemporaryDirectory(prefix="pages-") as folder:
        found = _apart("images", KILL_SECONDS, path, folder, ",".join(map(str, pages)))["pages"]
        return {n: ("image/jpeg", (Path(folder) / f"{n}.jpg").read_bytes()) for n in found}


def _apart(task: str, seconds: float, *args: Any, wait: float = WAIT_SECONDS) -> Dict[str, Any]:
    """Run one of TASKS in its own process and return its result. Raises Unreadable, also if it had to be stopped."""
    if not _turn.acquire(timeout=wait):
        raise Unreadable("Other files were being read at the same time. Try again later.")
    try:
        done = subprocess.run(
            [sys.executable, "-m", "backend.extract", task, *map(str, args)], cwd=Path(__file__).resolve().parent.parent,
            env={k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT") if k in os.environ},
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=seconds)
    except subprocess.TimeoutExpired:
        raise Unreadable("Reading the file took too long.")
    finally:
        _turn.release()
    try:
        result = json.loads(done.stdout)
    except ValueError:  # killed before it could say anything
        raise Unreadable(TOO_BIG)
    if "error" in result:
        raise Unreadable(result["error"])
    return result


# --- What runs in the other process ---------------------------------------------------------------

TOO_BIG = "Reading the file needs more memory than is available for it."


def _text_task(source: str, kind: str, target: str) -> Dict[str, Any]:
    content, info = READERS[kind](Path(source))
    return _write(content, info, Path(target))


def _web_task(source: str, target: str) -> Dict[str, Any]:
    content, info = _pdf(Path(source), WEB_PAGES, WEB_SECONDS - 5)
    return _write(content, info, Path(target), WEB_CHARS)


def _images_task(source: str, folder: str, pages: str) -> Dict[str, Any]:
    from pypdf import PdfReader

    found = []
    reader = PdfReader(source)
    if reader.is_encrypted:
        reader.decrypt("")
    for number in (int(n) for n in pages.split(",") if n):
        try:
            objects = reader.pages[number - 1]["/Resources"]["/XObject"].get_object()
            pictures = [o for o in (objects[k].get_object() for k in objects) if o.get("/Subtype") == "/Image"]
            best = max(pictures, key=lambda o: int(o.get("/Width", 0)) * int(o.get("/Height", 0)))
            if best.get("/Filter") in ("/DCTDecode", ["/DCTDecode"]):
                (Path(folder) / f"{number}.jpg").write_bytes(best._data)
                found.append(number)
        except Exception:  # a page without such a picture is reported as one that can't be read this way
            continue
    return {"pages": found}


TASKS = {"text": _text_task, "web": _web_task, "images": _images_task}


def _main(task: str, *args: str) -> None:
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_DATA, (MAX_MEMORY_BYTES, MAX_MEMORY_BYTES))
        os.nice(5)  # the app goes on answering meanwhile
        Path("/proc/self/oom_score_adj").write_text("1000")  # if memory runs out all the same, this goes, not the app
    except (ImportError, ValueError, OSError):  # not possible everywhere; time is limited in any case
        pass
    try:
        result = TASKS[task](*args)
    except Unreadable as e:
        result = {"error": str(e)}
    except MemoryError:
        result = {"error": TOO_BIG}
    except Exception as e:  # damaged files fail in many ways
        result = {"error": f"The file could not be read ({type(e).__name__})."}
    sys.stdout.write(json.dumps(result))


if __name__ == "__main__":
    _main(*sys.argv[1:])
