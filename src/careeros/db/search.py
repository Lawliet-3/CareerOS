from __future__ import annotations

from sqlalchemy import Boolean, ColumnElement, func
from sqlalchemy.ext.asyncio import AsyncSession

from careeros.db.models import Company, Job


def session_dialect_name(session: AsyncSession) -> str:
    try:
        return str(session.get_bind().dialect.name)
    except Exception:
        return "sqlite"


def job_text_search_clause(dialect_name: str, query: str) -> ColumnElement[bool]:
    cleaned = query.strip()
    pattern = f"%{cleaned}%"
    title_or_company: ColumnElement[bool] = Job.title.ilike(pattern) | Company.name.ilike(pattern)
    if dialect_name == "postgresql":
        doc_expr = (
            func.coalesce(Job.title, "")
            .concat(" ")
            .concat(func.coalesce(Job.description_text, ""))
        )
        ts_vector = func.to_tsvector("english", doc_expr)
        ts_query = func.websearch_to_tsquery("english", cleaned)
        fts_clause: ColumnElement[bool] = ts_vector.op("@@", return_type=Boolean())(ts_query)
        return title_or_company | fts_clause
    return title_or_company | Job.description_text.ilike(pattern)
