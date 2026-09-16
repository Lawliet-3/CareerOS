import json
import re
import unicodedata
from functools import lru_cache
from importlib.resources import files

from careeros.models.skill import SkillDefinition, SkillOntology

_SEPARATORS = re.compile(r"[\s._/-]+")
_PUNCTUATION = re.compile(r"[^\w+#]+", re.UNICODE)


def normalize_skill_term(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold().strip()
    value = _SEPARATORS.sub(" ", value)
    return _PUNCTUATION.sub("", value).strip()


class SkillOntologyIndex:
    def __init__(self, ontology: SkillOntology) -> None:
        self.ontology = ontology
        self._by_term: dict[str, SkillDefinition] = {}
        for skill in ontology.skills:
            for term in (skill.name, skill.slug, *skill.aliases):
                normalized = normalize_skill_term(term)
                existing = self._by_term.get(normalized)
                if existing is not None and existing.slug != skill.slug:
                    raise ValueError(
                        f"ontology term {term!r} maps to both {existing.slug} and {skill.slug}"
                    )
                self._by_term[normalized] = skill

    def resolve(self, term: str) -> SkillDefinition | None:
        return self._by_term.get(normalize_skill_term(term))


@lru_cache
def load_skill_ontology() -> SkillOntologyIndex:
    ontology_path = files("careeros.data").joinpath("skills.json")
    payload = json.loads(ontology_path.read_text(encoding="utf-8"))
    return SkillOntologyIndex(SkillOntology.model_validate(payload))
