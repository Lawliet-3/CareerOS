import zipfile
from collections.abc import AsyncIterator
from io import BytesIO

import pytest
from httpx import ASGITransport, AsyncClient

from careeros.db.session import get_session
from careeros.ingestion.service import IngestionService
from careeros.main import create_app
from careeros.services.job_skill_service import JobSkillService
from careeros.services.ontology_seed import seed_skill_ontology
from careeros.services.resume_parser import (
    MAX_RESUME_BYTES,
    ResumeParseError,
    ResumeTooLargeError,
    extract_text_from_resume_bytes,
)
from tests.helpers import SequenceCollector, make_database, make_job


def _build_minimal_docx(paragraphs: list[str]) -> bytes:
    body_xml = "".join(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in paragraphs)
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body_xml}</w:body>"
        "</w:document>"
    )
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", doc_xml.encode("utf-8"))
    return buf.getvalue()


def _build_minimal_pdf(text: str) -> bytes:
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode("latin-1")
    objects = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /Resources << /Font << /F1 4 0 R >> >> "
        b"/MediaBox [0 0 612 792] /Contents 5 0 R >> endobj\n",
        b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
        b"5 0 obj << /Length "
        + str(len(stream)).encode("ascii")
        + b" >> stream\n"
        + stream
        + b"\nendstream endobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for offset in offsets[1:]:
        out.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    trailer = (
        f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n"
    )
    out.extend(trailer.encode("ascii"))
    return bytes(out)


def test_resume_parser_extracts_txt_md_docx_pdf_and_validates_limits() -> None:
    txt = extract_text_from_resume_bytes("cv.txt", b"Senior Python and FastAPI Engineer.")
    assert "FastAPI" in txt

    md = extract_text_from_resume_bytes(
        "cv.md", b"# Profile\nBuilt PostgreSQL and Docker services."
    )
    assert "PostgreSQL" in md

    docx_bytes = _build_minimal_docx(
        ["Experience Summary", "Built scalable Python, FastAPI, and PostgreSQL pipelines."]
    )
    docx_text = extract_text_from_resume_bytes("resume.docx", docx_bytes)
    assert "Experience Summary" in docx_text
    assert "PostgreSQL" in docx_text

    pdf_bytes = _build_minimal_pdf("Senior Python FastAPI PostgreSQL Engineer")
    pdf_text = extract_text_from_resume_bytes("resume.pdf", pdf_bytes)
    assert "Python" in pdf_text
    assert "PostgreSQL" in pdf_text

    with pytest.raises(ResumeParseError, match="Unsupported"):
        extract_text_from_resume_bytes("malware.exe", b"binary payload")

    with pytest.raises(ResumeParseError, match="empty"):
        extract_text_from_resume_bytes("empty.txt", b"")

    with pytest.raises(ResumeParseError, match="10 readable"):
        extract_text_from_resume_bytes("tiny.txt", b"Python")

    with pytest.raises(ResumeTooLargeError):
        extract_text_from_resume_bytes("huge.txt", b"a" * (MAX_RESUME_BYTES + 1))


@pytest.mark.asyncio
async def test_resume_upload_and_learning_roadmap_endpoints() -> None:
    session_factory, engine = await make_database()
    await seed_skill_ontology(session_factory)
    ingestion = IngestionService(session_factory)

    job1 = make_job(
        "rm-1",
        description=(
            "Required qualifications:\nPython\nFastAPI\nDocker\n"
            "Salary range: $180k - $200k per year."
        ),
    ).model_copy(update={"title": "Backend Engineer", "company_name": "Anthropic"})
    job2 = make_job(
        "rm-2",
        description=(
            "Required qualifications:\nPython\nDocker\nKubernetes\n"
            "Preferred qualifications:\nPostgreSQL\n"
            "Compensation: $240k - $280k annually."
        ),
    ).model_copy(update={"title": "Senior Backend Engineer", "company_name": "Anthropic"})
    job3 = make_job(
        "rm-3",
        description=(
            "Required qualifications:\nPython\nDocker\n"
            "Compensation: €150,000 - €170,000 per year."
        ),
    ).model_copy(update={"title": "Staff Backend Engineer", "company_name": "Acme"})

    await ingestion.ingest(SequenceCollector([job1, job2, job3]))
    await JobSkillService(session_factory).extract_stale_jobs()

    async def override_session() -> AsyncIterator[object]:
        async with session_factory() as session:
            yield session

    app = create_app()
    app.dependency_overrides[get_session] = override_session
    docx_bytes = _build_minimal_docx(["Built scalable Python APIs and backend microservices."])

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        upload_resp = await client.post(
            "/v1/readiness/from-file",
            files={
                "file": (
                    "resume.docx",
                    docx_bytes,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
            data={"extra_skills": "PostgreSQL", "query": "Engineer"},
        )
        bad_type_resp = await client.post(
            "/v1/readiness/from-file",
            files={"file": ("avatar.png", b"not-a-resume-file", "image/png")},
        )
        big_resp = await client.post(
            "/v1/readiness/from-file",
            files={"file": ("huge.txt", b"x" * (MAX_RESUME_BYTES + 1), "text/plain")},
        )
        roadmap_resp = await client.post(
            "/v1/readiness/roadmap",
            json={"skills": ["Python"], "currency": "USD", "normalize_currency": True, "limit": 5},
        )

    assert upload_resp.status_code == 200
    upload_data = upload_resp.json()
    assert {item["slug"] for item in upload_data["extracted_from_text"]} >= {"python"}
    assert {"python", "postgresql"} <= {item["slug"] for item in upload_data["matched_user_skills"]}

    assert bad_type_resp.status_code == 400
    assert big_resp.status_code == 413

    assert roadmap_resp.status_code == 200
    roadmap = roadmap_resp.json()
    assert roadmap["matching_job_count"] == 3
    assert roadmap["currency"] == "USD"
    assert roadmap["baseline_median_salary"] is not None
    items = roadmap["items"]
    assert len(items) >= 3
    # Docker appears in 3/3 matching jobs as required alongside Python -> top priority
    assert items[0]["slug"] == "docker"
    assert items[0]["priority_score"] >= items[1]["priority_score"]
    assert items[0]["cooccurrence_affinity"] == pytest.approx(1.0)
    assert items[0]["paired_user_skills"] == ["Python"]
    assert "3 required" in items[0]["rationale"]
    assert any(
        item["slug"] == "kubernetes" and (item["estimated_salary_lift"] or 0) > 0
        for item in items
    )

    await engine.dispose()
