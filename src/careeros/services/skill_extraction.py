from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass
from typing import Protocol

from careeros.models.skill import RequirementLevel, SkillDefinition
from careeros.services.skill_ontology import SkillOntologyIndex, load_skill_ontology

_SEPARATOR = re.compile(r"[\s._/-]+")
_NEGATED_REQUIRED_CUES = re.compile(
    r"\b(?:"
    r"(?:not|no longer)\s+(?:required|mandatory|needed|necessary)"
    r"|no\s+(?:prior\s+|previous\s+)?(?:[\w+#-]+\s+){0,6}(?:required|needed|necessary)"
    r"|do(?:es)?\s+not\s+(?:require|need)|don'?t\s+(?:require|need)"
    r"|without\s+(?:prior\s+|previous\s+)?(?:experience|knowledge)"
    r"|(?:regardless|irrespective)\s+of"
    r")\b",
    re.IGNORECASE,
)
_PREFERRED_CUES = re.compile(
    r"\b(preferred|nice to have|bonus|plus|desirable|ideally|advantage|familiarity|optional)\b",
    re.IGNORECASE,
)
_REQUIRED_CUES = re.compile(
    r"\b(must|required|minimum|proficien\w*|expertise|hands[- ]on|strong|"
    r"experience (?:with|in)|knowledge of)\b",
    re.IGNORECASE,
)
_GO_FALSE_POSITIVE_LOOKAHEAD = (
    r"(?!(?i:\s+(?:to|live|beyond|through|above|forth|from|deep|far|big|fast|wrong)\b|-to-))"
)
_REQUIRED_HEADINGS = {
    "about you",
    "basic qualifications",
    "core requirements",
    "key requirements",
    "minimum qualifications",
    "must have",
    "qualifications",
    "required qualifications",
    "requirements",
    "skills & qualifications",
    "skills and qualifications",
    "what we are looking for",
    "what we look for",
    "what we're looking for",
    "what you bring",
    "what you need",
    "what you will bring",
    "what you'll bring",
    "who you are",
    "you have",
    "your background",
}
_PREFERRED_HEADINGS = {
    "bonus points",
    "bonus qualifications",
    "even better if",
    "extra credit",
    "ideal candidate",
    "nice to have",
    "nice to haves",
    "nice-to-have",
    "nice-to-haves",
    "plus if you have",
    "preferred experience",
    "preferred qualifications",
    "preferred skills",
    "what we would like",
    "what we'd like",
}
_RESET_HEADINGS = {
    "about the company",
    "about the role",
    "about the team",
    "about us",
    "benefits",
    "compensation",
    "duties",
    "equal opportunity",
    "how we work",
    "in this role you will",
    "interview process",
    "our stack",
    "pay & benefits",
    "perks",
    "perks & benefits",
    "perks and benefits",
    "responsibilities",
    "tech stack",
    "the role",
    "what we offer",
    "what you will do",
    "what you'll do",
    "your impact",
}


@dataclass(frozen=True)
class ExtractedSkill:
    skill_slug: str
    skill_name: str
    requirement: RequirementLevel
    evidence_text: str
    matched_term: str
    confidence: float


class SkillExtractor(Protocol):
    method: str
    version: str

    def extract(self, text: str) -> list[ExtractedSkill]: ...


@dataclass(frozen=True)
class _PatternEntry:
    skill: SkillDefinition
    term: str
    pattern: re.Pattern[str]


class RuleBasedSkillExtractor:
    method = "ontology_alias"
    rules_version = "rules-v4"

    def __init__(self, ontology: SkillOntologyIndex | None = None) -> None:
        self.ontology = ontology or load_skill_ontology()
        self.version = f"{self.rules_version}+{self.ontology.ontology.version}"
        self._patterns = self._build_patterns()

    def extract(self, text: str) -> list[ExtractedSkill]:
        best_by_skill: dict[str, tuple[int, int, ExtractedSkill]] = {}
        section_context = _build_section_context(text)
        for entry in self._patterns:
            for match in entry.pattern.finditer(text):
                evidence = _evidence_for_match(text, match.start(), match.end())
                requirement, is_negated = _classify_requirement(evidence)
                if not is_negated and requirement == RequirementLevel.MENTIONED:
                    inherited = section_context.requirement_at(match.start())
                    if inherited is not None:
                        requirement = inherited
                extracted = ExtractedSkill(
                    skill_slug=entry.skill.slug,
                    skill_name=entry.skill.name,
                    requirement=requirement,
                    evidence_text=evidence,
                    matched_term=match.group(0),
                    confidence=0.9 if requirement != RequirementLevel.MENTIONED else 0.8,
                )
                score = _requirement_score(requirement)
                current = best_by_skill.get(entry.skill.slug)
                if current is None or (score, -match.start()) > (current[0], -current[1]):
                    best_by_skill[entry.skill.slug] = (score, match.start(), extracted)

        return [item[2] for item in sorted(best_by_skill.values(), key=lambda item: item[1])]

    def _build_patterns(self) -> tuple[_PatternEntry, ...]:
        entries: list[_PatternEntry] = []
        for skill in self.ontology.ontology.skills:
            sensitive_map = {
                term.casefold().strip(): term.strip() for term in skill.case_sensitive_terms
            }
            seen: set[str] = set()
            for term in (skill.name, skill.slug, *skill.aliases):
                folded = term.casefold().strip()
                if folded in seen:
                    continue
                seen.add(folded)
                if folded in sensitive_map:
                    match_term = sensitive_map[folded]
                    flags = 0
                else:
                    match_term = term
                    flags = re.IGNORECASE
                parts = [re.escape(part) for part in _SEPARATOR.split(match_term.strip()) if part]
                if not parts:
                    continue
                body = r"[\s._/-]+".join(parts)
                suffix = _GO_FALSE_POSITIVE_LOOKAHEAD if match_term == "Go" else ""
                pattern = re.compile(rf"(?<![\w.+#]){body}(?![\w+#]){suffix}", flags)
                entries.append(_PatternEntry(skill=skill, term=match_term, pattern=pattern))
        entries.sort(key=lambda entry: len(entry.term), reverse=True)
        return tuple(entries)


def _evidence_for_match(text: str, start: int, end: int) -> str:
    boundaries = "\n;.!?"
    clause_start = max(text.rfind(character, 0, start) for character in boundaries) + 1
    following = [
        position for character in boundaries if (position := text.find(character, end)) != -1
    ]
    clause_end = min(following, default=len(text) - 1) + 1 if text else 0
    evidence = " ".join(text[clause_start:clause_end].split())
    if len(evidence) <= 600:
        return evidence

    window_start = max(clause_start, start - 250)
    window_end = min(clause_end, end + 250)
    return " ".join(text[window_start:window_end].split())


def _classify_requirement(evidence: str) -> tuple[RequirementLevel, bool]:
    if _NEGATED_REQUIRED_CUES.search(evidence):
        return RequirementLevel.MENTIONED, True
    if _PREFERRED_CUES.search(evidence):
        return RequirementLevel.PREFERRED, False
    if _REQUIRED_CUES.search(evidence):
        return RequirementLevel.REQUIRED, False
    return RequirementLevel.MENTIONED, False


def _requirement_score(requirement: RequirementLevel) -> int:
    return {
        RequirementLevel.MENTIONED: 1,
        RequirementLevel.PREFERRED: 2,
        RequirementLevel.REQUIRED: 3,
    }[requirement]


@dataclass(frozen=True)
class _SectionContext:
    positions: tuple[int, ...]
    requirements: tuple[RequirementLevel | None, ...]

    def requirement_at(self, position: int) -> RequirementLevel | None:
        index = bisect_right(self.positions, position) - 1
        return self.requirements[index] if index >= 0 else None


def _build_section_context(text: str) -> _SectionContext:
    positions: list[int] = []
    requirements: list[RequirementLevel | None] = []
    active: RequirementLevel | None = None
    position = 0
    for line in text.splitlines(keepends=True):
        changed, heading_requirement = _heading_requirement(line)
        if changed:
            active = heading_requirement
        positions.append(position)
        requirements.append(active)
        position += len(line)
    if not positions:
        positions.append(0)
        requirements.append(None)
    return _SectionContext(tuple(positions), tuple(requirements))


def _heading_requirement(line: str) -> tuple[bool, RequirementLevel | None]:
    cleaned = line.strip().lstrip("#*•-_ \t").rstrip(":* \t")
    heading = " ".join(cleaned.casefold().split())
    if not heading or len(heading) > 100:
        return False, None
    if heading in _PREFERRED_HEADINGS:
        return True, RequirementLevel.PREFERRED
    if heading in _REQUIRED_HEADINGS:
        return True, RequirementLevel.REQUIRED
    if heading in _RESET_HEADINGS:
        return True, None
    return False, None
