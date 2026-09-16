from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator


class SkillCategory(StrEnum):
    LANGUAGE = "language"
    FRAMEWORK = "framework"
    DATA = "data"
    DATABASE = "database"
    CLOUD = "cloud"
    DEVOPS = "devops"
    AI_ML = "ai_ml"
    PRACTICE = "practice"


class RequirementLevel(StrEnum):
    REQUIRED = "required"
    PREFERRED = "preferred"
    MENTIONED = "mentioned"


class SkillDefinition(BaseModel):
    model_config = ConfigDict(frozen=True)

    slug: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    name: str = Field(min_length=1, max_length=150)
    category: SkillCategory
    aliases: tuple[str, ...] = ()
    description: str | None = None

    @model_validator(mode="after")
    def aliases_must_be_unique(self) -> "SkillDefinition":
        folded = [alias.casefold().strip() for alias in self.aliases]
        if len(folded) != len(set(folded)):
            raise ValueError(f"duplicate aliases for skill {self.slug}")
        return self


class SkillOntology(BaseModel):
    model_config = ConfigDict(frozen=True)

    version: str
    skills: tuple[SkillDefinition, ...]
