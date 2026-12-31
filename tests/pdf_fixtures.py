"""Synthetic PDFs, built byte by byte, for the extraction limits.

Hand-written rather than generated with a library so the suite controls exactly
what the parser meets: how many pages, how much text each one carries, and how
far a compressed content stream expands. Nothing here is a real customer
document.
"""

from __future__ import annotations

import zlib
from pathlib import Path


def _assemble(objects: list[bytes]) -> bytes:
    out = b"%PDF-1.4\n"
    offsets: list[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    return out


def _stream(content: bytes, *, compress: bool) -> bytes:
    if compress:
        data = zlib.compress(content, 9)
        return (
            b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(data) + data + b"\nendstream"
        )
    return b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream"


def paged_pdf(pages: int, *, text: str = "Page {n} says hello.") -> bytes:
    """A PDF of `pages` pages, each with one line of text naming its number."""
    # 1 catalog, 2 pages, 3 font, then (page, contents) pairs.
    kids = " ".join(f"{4 + 2 * index} 0 R" for index in range(pages)).encode()
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [" + kids + b"] /Count %d >>" % pages,
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for index in range(pages):
        line = text.format(n=index + 1).encode("latin-1")
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents %d 0 R "
            b"/Resources << /Font << /F1 3 0 R >> >> >>" % (5 + 2 * index)
        )
        objects.append(_stream(b"BT /F1 12 Tf 72 720 Td (" + line + b") Tj ET", compress=False))
    return _assemble(objects)


def expanding_pdf(lines: int) -> bytes:
    """One page whose compressed content stream expands to `lines` lines of text.

    The shape the audit used (RAG-02): a few kilobytes on the wire, megabytes of
    text once decompressed.
    """
    operators = (
        b"BT /F1 12 Tf 10 700 Td "
        + b"(AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA) '\n" * lines
        + b"ET"
    )
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        _stream(operators, compress=True),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    return _assemble(objects)


#: Characters of extracted text each `expanding_pdf` line produces, measured.
CHARACTERS_PER_EXPANDING_LINE = 46


def amplifying_pdf(inflated_megabytes: float) -> bytes:
    """The media audit's P5 shape (MEDIA-02): one page, one compressed stream.

    The stream inflates to `inflated_megabytes` of `(A) Tj` operators. At 16 MB
    the file is about 25 KB, and parsed in-process it stalled the shared event
    loop for 170 seconds at 763 MB resident.
    """
    count = int(inflated_megabytes * 1024 * 1024 / 7)
    operators = b"BT /F1 1 Tf " + b"(A) Tj " * count + b" ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        _stream(operators, compress=True),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    return _assemble(objects)


#: The five sub-kilobyte PDFs from the media audit's fuzz run (MEDIA-03), one
#: per exception class that escaped the old in-process parser's catch list.
#: Kept byte for byte; `.gitattributes` marks the directory binary.
POISON_PDF_DIRECTORY = Path(__file__).parent / "media_fixtures" / "poison"
POISON_PDF_CLASSES = ("AttributeError", "AssertionError", "KeyError", "TypeError", "IndexError")


def poison_pdf(escape_class: str) -> bytes:
    """One of the audit's fuzz files.

    Each made the `pypdf` of its day raise `escape_class`, but whether a given
    release still does is `pypdf`'s business: 6.20 reads the `KeyError` file
    cleanly. So these prove only that hostile bytes are refused or read and never
    strand anything. That an escape is contained is proven by
    `failing_parser_child`, which does not depend on a parser bug.
    """
    return (POISON_PDF_DIRECTORY / f"{escape_class}.pdf").read_bytes()


def failing_parser_child(directory: Path, escape_class: str) -> Path:
    """A stand-in for `extraction.CHILD_SCRIPT` whose parser raises `escape_class`.

    It runs the real `pdf_extract_child` - its resource limits, its catch list,
    its answer - with `pypdf`'s page text extraction replaced by a raise, so any
    PDF that has a page reaches the failure inside the child whatever `pypdf`
    release is installed. Patch it in with
    `monkeypatch.setattr(extraction, "CHILD_SCRIPT", ...)`.
    """
    from app.shared.documents import extraction

    script = directory / f"failing_pdf_child_{escape_class}.py"
    child_path = str(extraction.CHILD_SCRIPT)
    script.write_text(
        "import builtins\n"
        "import importlib.util\n"
        "import sys\n"
        "\n"
        "import pypdf\n"
        "\n"
        "\n"
        "def _fail(*_args, **_kwargs):\n"
        f"    raise getattr(builtins, {escape_class!r})('raised by the test suite')\n"
        "\n"
        "\n"
        "pypdf.PageObject.extract_text = _fail\n"
        f"spec = importlib.util.spec_from_file_location('pdf_extract_child', {child_path!r})\n"
        "child = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(child)\n"
        "sys.exit(child.main(sys.argv))\n",
        encoding="utf-8",
    )
    return script


def stalling_parser_child(directory: Path) -> Path:
    """A stand-in for `extraction.CHILD_SCRIPT` whose parser never finishes a page.

    It runs the real `pdf_extract_child` - its resource limits, its answer - with
    `pypdf`'s page text extraction replaced by a loop that burns a core and never
    returns, which is what the audit's amplifying PDF did to the `pypdf` of its
    day. Whether a given release still stalls on that file is `pypdf`'s
    business: 6.21 refuses it after a few seconds ("maximum number of tokens per
    stream"). This stalls on any release, so only the parent's clock can end it.
    Patch it in with `monkeypatch.setattr(extraction, "CHILD_SCRIPT", ...)`.
    """
    from app.shared.documents import extraction

    script = directory / "stalling_pdf_child.py"
    child_path = str(extraction.CHILD_SCRIPT)
    script.write_text(
        "import importlib.util\n"
        "import sys\n"
        "\n"
        "import pypdf\n"
        "\n"
        "\n"
        "def _stall(*_args, **_kwargs):\n"
        "    while True:\n"
        "        pass\n"
        "\n"
        "\n"
        "pypdf.PageObject.extract_text = _stall\n"
        f"spec = importlib.util.spec_from_file_location('pdf_extract_child', {child_path!r})\n"
        "child = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(child)\n"
        "sys.exit(child.main(sys.argv))\n",
        encoding="utf-8",
    )
    return script
