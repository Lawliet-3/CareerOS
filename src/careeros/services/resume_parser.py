from __future__ import annotations

import xml.etree.ElementTree as ET
import zipfile
from io import BytesIO
from pathlib import Path

from pypdf import PdfReader

MAX_RESUME_BYTES = 5 * 1024 * 1024
MAX_DOCX_XML_BYTES = 10 * 1024 * 1024
SUPPORTED_RESUME_EXTENSIONS = frozenset({".txt", ".md", ".pdf", ".docx"})
_WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class ResumeParseError(ValueError):
    """Raised when an uploaded resume cannot be parsed safely."""


class ResumeTooLargeError(ResumeParseError):
    """Raised when an uploaded resume exceeds the size limit."""


def extract_text_from_resume_bytes(filename: str | None, content: bytes) -> str:
    extension = Path(filename or "").suffix.casefold()
    if extension not in SUPPORTED_RESUME_EXTENSIONS:
        supported = ", ".join(sorted(SUPPORTED_RESUME_EXTENSIONS))
        raise ResumeParseError(
            f"Unsupported resume file type '{extension}'. Supported: {supported}."
        )

    if not content:
        raise ResumeParseError("Uploaded resume file is empty.")
    if len(content) > MAX_RESUME_BYTES:
        raise ResumeTooLargeError(
            f"Resume file exceeds maximum size of {MAX_RESUME_BYTES // (1024 * 1024)} MB."
        )

    if extension in {".txt", ".md"}:
        extracted = content.decode("utf-8", errors="replace")
    elif extension == ".pdf":
        extracted = _extract_pdf_text(content)
    else:
        extracted = _extract_docx_text(content)

    cleaned = extracted.strip()
    non_ws = sum(1 for ch in cleaned if not ch.isspace())
    if non_ws < 10:
        raise ResumeParseError(
            "Could not extract at least 10 readable characters from the uploaded resume."
        )
    return cleaned


def _extract_pdf_text(content: bytes) -> str:
    try:
        reader = PdfReader(BytesIO(content))
        parts = [page.extract_text() or "" for page in reader.pages]
    except Exception as exc:
        raise ResumeParseError(f"Failed to read PDF resume: {exc}") from exc
    return "\n".join(part for part in parts if part.strip())


def _extract_docx_text(content: bytes) -> str:
    try:
        with zipfile.ZipFile(BytesIO(content)) as archive:
            if "word/document.xml" not in archive.namelist():
                raise ResumeParseError("DOCX archive is missing word/document.xml.")
            info = archive.getinfo("word/document.xml")
            if info.file_size > MAX_DOCX_XML_BYTES:
                raise ResumeTooLargeError("DOCX document.xml exceeds safe size limits.")
            with archive.open(info) as member:
                xml_bytes = member.read(MAX_DOCX_XML_BYTES + 1)
    except ResumeParseError:
        raise
    except (zipfile.BadZipFile, OSError) as exc:
        raise ResumeParseError(f"Invalid DOCX archive: {exc}") from exc

    if len(xml_bytes) > MAX_DOCX_XML_BYTES:
        raise ResumeTooLargeError("DOCX document.xml exceeds safe size limits.")

    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise ResumeParseError(f"Invalid XML inside DOCX resume: {exc}") from exc

    paragraphs: list[str] = []
    for paragraph in root.iter(f"{_WORD_NS}p"):
        runs = [node.text for node in paragraph.iter(f"{_WORD_NS}t") if node.text]
        if runs:
            paragraphs.append("".join(runs))
    return "\n".join(paragraphs)
