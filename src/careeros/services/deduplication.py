from __future__ import annotations

import hashlib
import re

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def _norm_tokens(text: str) -> str:
    return " ".join(_NON_ALNUM_RE.sub(" ", text.casefold()).split())


def compute_canonical_fingerprint(
    company_name: str,
    title: str,
    location_text: str | None,
) -> str:
    norm_company = _norm_tokens(company_name)
    norm_title = _norm_tokens(title)
    raw_loc = (location_text or "").strip()
    if "remote" in raw_loc.casefold():
        norm_loc = "remote"
    elif raw_loc:
        primary_segment = raw_loc.split(",", 1)[0]
        norm_loc = _norm_tokens(primary_segment) or "unspecified"
    else:
        norm_loc = "unspecified"
    payload = f"{norm_company}|{norm_title}|{norm_loc}".encode()
    return hashlib.sha256(payload).hexdigest()
