"""Build a minimal .docx (and a tiny .pdf) from the audit fixture for an E2E test.

Writes to the system temp directory so nothing lands in the repository.
"""

from __future__ import annotations

import sys
import tempfile
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[2]
REPORT = ROOT / "examples" / "market-research" / "bad-report.md"


def make_docx(markdown_text: str, target: Path) -> None:
    paragraphs = []
    for line in markdown_text.splitlines():
        line = line.rstrip()
        paragraphs.append(line)
    body = []
    for line in paragraphs:
        body.append(
            "<w:p><w:r><w:t xml:space=\"preserve\">"
            + escape(line)
            + "</w:t></w:r></w:p>"
        )
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body>" + "".join(body) + "</w:body></w:document>"
    )
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>"
        ))
        archive.writestr("_rels/.rels", (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            "</Relationships>"
        ))
        archive.writestr("word/document.xml", document)


def make_pdf(target: Path) -> None:
    content = b"BT /F1 12 Tf 72 720 Td (2024 revenue 12.35 billion, up 8.2%.) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    buffer = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, body in enumerate(objects, start=1):
        offsets.append(len(buffer))
        buffer += str(index).encode() + b" 0 obj\n" + body + b"\nendobj\n"
    xref_position = len(buffer)
    buffer += b"xref\n0 " + str(len(objects) + 1).encode() + b"\n"
    buffer += b"0000000000 65535 f \n"
    for offset in offsets[1:]:
        buffer += f"{offset:010d} 00000 n \n".encode()
    buffer += (
        b"trailer\n<< /Size " + str(len(objects) + 1).encode() + b" /Root 1 0 R >>\nstartxref\n"
        + str(xref_position).encode() + b"\n%%EOF\n"
    )
    target.write_bytes(bytes(buffer))


def main() -> int:
    target_dir = Path(tempfile.mkdtemp(prefix="vr-docs-"))
    docx = target_dir / "bad-report.docx"
    pdf = target_dir / "tiny.pdf"
    make_docx(REPORT.read_text(encoding="utf-8"), docx)
    make_pdf(pdf)
    print(docx)
    print(pdf)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
