from __future__ import annotations

import json

import httpx

from careeros.models.skill import RequirementLevel
from careeros.services.skill_extraction import (
    ExtractedSkill,
    RuleBasedSkillExtractor,
    SkillExtractor,
)
from careeros.services.skill_ontology import SkillOntologyIndex, load_skill_ontology


def _requirement_score(requirement: RequirementLevel) -> int:
    return {
        RequirementLevel.MENTIONED: 1,
        RequirementLevel.PREFERRED: 2,
        RequirementLevel.REQUIRED: 3,
    }[requirement]


class OpenAICompatibleSkillExtractor:
    """Opt-in SkillExtractor calling an OpenAI-compatible chat completions API."""

    method = "llm_openai_compatible"

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str = "gpt-4o-mini",
        ontology: SkillOntologyIndex | None = None,
        client: httpx.Client | None = None,
        timeout_seconds: float = 30.0,
    ) -> None:
        if not base_url.strip():
            raise ValueError("base_url must not be empty")
        if not api_key.strip():
            raise ValueError("api_key must not be empty")
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._model = model
        self.ontology = ontology or load_skill_ontology()
        self.version = f"llm:{model}+{self.ontology.ontology.version}"
        self._client = client
        self._timeout_seconds = timeout_seconds
        catalog_lines = ", ".join(
            f"{skill.slug} ({skill.name})" for skill in self.ontology.ontology.skills
        )
        self._system_prompt = (
            "Extract technical skills from the job posting strictly from this canonical "
            f"ontology: [{catalog_lines}]. "
            'Respond ONLY with JSON matching {"skills": [{"skill_slug": "...", '
            '"requirement": "required|preferred|mentioned", "evidence_text": "...", '
            '"confidence": 0.0}]}. Ignore skills outside the ontology.'
        )

    def extract(self, text: str) -> list[ExtractedSkill]:
        if not text.strip():
            return []

        owns_client = self._client is None
        client = self._client or httpx.Client(timeout=self._timeout_seconds)
        try:
            response = client.post(
                f"{self._base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": self._model,
                    "temperature": 0,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": self._system_prompt},
                        {"role": "user", "content": text},
                    ],
                },
            )
            response.raise_for_status()
            payload = response.json()
        finally:
            if owns_client:
                client.close()

        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            return []
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            return []

        parsed = json.loads(content)
        raw_skills = parsed.get("skills") if isinstance(parsed, dict) else None
        if not isinstance(raw_skills, list):
            return []

        best_by_slug: dict[str, ExtractedSkill] = {}
        fallback_evidence = " ".join(text.split())[:200]
        for item in raw_skills:
            if not isinstance(item, dict):
                continue
            raw_slug = item.get("skill_slug") or item.get("name")
            if not isinstance(raw_slug, str) or not raw_slug.strip():
                continue
            skill_def = self.ontology.resolve(raw_slug)
            if skill_def is None:
                continue

            raw_req = str(item.get("requirement") or "mentioned").strip().casefold()
            if raw_req == RequirementLevel.REQUIRED.value:
                requirement = RequirementLevel.REQUIRED
            elif raw_req == RequirementLevel.PREFERRED.value:
                requirement = RequirementLevel.PREFERRED
            else:
                requirement = RequirementLevel.MENTIONED

            raw_conf = item.get("confidence", 0.85)
            try:
                confidence = max(0.0, min(1.0, float(raw_conf)))
            except (TypeError, ValueError):
                confidence = 0.85

            raw_evidence = item.get("evidence_text")
            evidence = (
                " ".join(raw_evidence.split())[:600]
                if isinstance(raw_evidence, str) and raw_evidence.strip()
                else fallback_evidence
            )
            candidate = ExtractedSkill(
                skill_slug=skill_def.slug,
                skill_name=skill_def.name,
                requirement=requirement,
                evidence_text=evidence,
                matched_term=raw_slug.strip(),
                confidence=confidence,
            )
            existing = best_by_slug.get(skill_def.slug)
            if existing is None or (
                _requirement_score(candidate.requirement),
                candidate.confidence,
            ) > (_requirement_score(existing.requirement), existing.confidence):
                best_by_slug[skill_def.slug] = candidate

        return list(best_by_slug.values())


class HybridSkillExtractor:
    """Deterministic rule extractor with opt-in guarded LLM fallback for sparse postings."""

    method = "hybrid_rules_llm"

    def __init__(
        self,
        *,
        rule_extractor: RuleBasedSkillExtractor | None = None,
        llm_extractor: SkillExtractor,
        min_rule_mentions: int = 1,
        escalate_when_all_mentioned: bool = False,
        max_llm_escalations: int | None = None,
        fallback_on_error: bool = True,
    ) -> None:
        if max_llm_escalations is not None and max_llm_escalations < 0:
            raise ValueError("max_llm_escalations must be non-negative")
        self.rule_extractor = rule_extractor or RuleBasedSkillExtractor()
        self.llm_extractor = llm_extractor
        self._min_rule_mentions = min_rule_mentions
        self._escalate_when_all_mentioned = escalate_when_all_mentioned
        self._max_llm_escalations = max_llm_escalations
        self._fallback_on_error = fallback_on_error
        self.version = f"hybrid({self.rule_extractor.version},{self.llm_extractor.version})"
        self.calls_total = 0
        self.llm_escalations = 0
        self.budget_skipped = 0
        self.llm_errors = 0

    def extract(self, text: str) -> list[ExtractedSkill]:
        self.calls_total += 1
        rule_mentions = self.rule_extractor.extract(text)
        should_escalate = len(rule_mentions) < self._min_rule_mentions or (
            self._escalate_when_all_mentioned
            and bool(rule_mentions)
            and all(m.requirement == RequirementLevel.MENTIONED for m in rule_mentions)
        )
        if not should_escalate:
            return rule_mentions

        if (
            self._max_llm_escalations is not None
            and self.llm_escalations >= self._max_llm_escalations
        ):
            self.budget_skipped += 1
            return rule_mentions

        self.llm_escalations += 1
        try:
            llm_mentions = self.llm_extractor.extract(text)
        except Exception:
            self.llm_errors += 1
            if self._fallback_on_error:
                return rule_mentions
            raise

        merged: dict[str, ExtractedSkill] = {item.skill_slug: item for item in rule_mentions}
        for mention in llm_mentions:
            existing = merged.get(mention.skill_slug)
            if existing is None:
                merged[mention.skill_slug] = mention
            elif _requirement_score(mention.requirement) > _requirement_score(existing.requirement):
                merged[mention.skill_slug] = mention
        return list(merged.values())
