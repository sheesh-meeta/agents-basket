"""What goes into the critic, what comes out, and what its steps pass to each other."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Category(StrEnum):
    OBJECTIVE = "objective_fit"
    ARCHITECTURE = "architecture_and_design"
    STRUCTURE = "project_structure"
    CORRECTNESS = "correctness_and_syntax"
    SECURITY = "security"
    EFFICIENCY = "efficiency"
    TESTS = "tests"
    OPERATIONS = "operations_and_documentation"

    @property
    def title(self) -> str:
        return self.value.replace("_", " ").capitalize()


class Level(StrEnum):
    FIX_NOW = "fix_now"
    FIX_SOON = "fix_soon"
    IMPROVE = "improve"
    CONSIDER = "consider"

    @property
    def rank(self) -> int:
        """1 is the most urgent."""
        return list(Level).index(self) + 1

    @property
    def title(self) -> str:
        return self.value.replace("_", " ").capitalize()


class Effort(StrEnum):
    SMALL = "small"
    MEDIUM = "medium"
    LARGE = "large"


class Confidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"

    @property
    def rank(self) -> int:
        return list(Confidence).index(self) + 1


class Stage(StrEnum):
    PROTOTYPE = "prototype"
    GROWING = "growing"
    PRODUCTION = "production"


class Strictness(StrEnum):
    LENIENT = "lenient"
    STRICT = "strict"
    RUTHLESS = "ruthless"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CritiqueRequest(_Model):
    target: str = Field(description="A project folder, a design document or a GitHub link.")
    objective: str | None = None
    constraints: str | None = None
    stage: Stage | None = None
    strictness: Strictness = Strictness.STRICT

    # Filters. All are optional, and they combine.
    focus: list[Category] = Field(default_factory=list, description="Empty means everything.")
    skip: list[Category] = Field(default_factory=list, description="Categories to leave out.")
    paths: list[str] = Field(
        default_factory=list,
        description="Report only on these files, folders or patterns such as '*.sql'. The rest of "
        "the project can still be read for context.",
    )
    since: str | None = Field(
        default=None,
        description="Report only on files changed since this git branch, tag or commit. Needs a "
        "local folder.",
    )
    min_level: Level | None = Field(default=None, description="Leave out less urgent findings.")
    top: Annotated[int, Field(ge=1)] | None = Field(
        default=None, description="Report only this many findings, the most urgent ones."
    )

    @property
    def categories(self) -> list[Category]:
        return [c for c in self.focus or list(Category) if c not in self.skip]

    @model_validator(mode="after")
    def _something_is_left(self) -> CritiqueRequest:
        if not self.categories:
            raise ValueError("the focus and skip filters leave no category to look at")
        return self


class EvidenceKind(StrEnum):
    QUOTE = "quote"
    OBSERVATION = "observation"


class Evidence(_Model):
    kind: EvidenceKind = Field(
        description="'quote' for text copied from a file. 'observation' for something missing, or "
        "a fact about files as a whole."
    )
    path: str = Field(description="Path inside the project. Empty if no single file applies.")
    line: int = Field(description="First line of the quote. 0 for an observation.")
    text: str = Field(
        description="The exact text copied from the file, or what was looked for and found missing."
    )


class DraftFinding(_Model):
    title: str = Field(description="The problem in one plain sentence of at most 14 words.")
    category: Category
    level: Level
    confidence: Confidence
    evidence: Annotated[list[Evidence], Field(min_length=1)]
    why_it_matters: str = Field(description="The concrete consequence for this project.")
    what_to_do: str = Field(description="A specific way forward, sized to the project.")
    effort: Effort = Field(
        description="Work to resolve it: 'small' is under two hours, 'medium' is up to two days, "
        "'large' is more."
    )


class Understanding(_Model):
    summary: str = Field(description="What this is and who it serves, in two or three sentences.")
    objective: str = Field(description="What it is meant to achieve.")
    design: str = Field(description="How it is built or meant to be built, and the key choices.")
    assumptions: list[str] = Field(description="What must be true for this to work.")
    keep: list[str] = Field(description="Up to four decisions that are sound and should stay.")


class CriticNotes(_Model):
    findings: list[DraftFinding]
    questions: list[str] = Field(
        description="Up to two hard questions the project has not answered."
    )


class Ruling(StrEnum):
    STANDS = "stands"
    OVERSTATED = "overstated"
    REFUTED = "refuted"


class Verdict(_Model):
    finding: int = Field(description="The number of the finding.")
    ruling: Ruling
    level: Level = Field(description="The level the evidence supports.")
    reason: str


class SkepticNotes(_Model):
    verdicts: list[Verdict]


class Finding(DraftFinding):
    challenged: bool = Field(description="False if the skeptic did not rule on it.")
    also_raised_as: list[Category] = Field(default_factory=list)
    includes: list[str] = Field(
        default_factory=list, description="Titles of findings about the same problem, joined here."
    )


class SameProblem(_Model):
    """Findings that one change would resolve."""

    findings: list[int] = Field(description="The numbers of two or more findings.")


class Overlaps(_Model):
    groups: list[SameProblem] = Field(description="Empty if every finding is a separate problem.")
    questions: list[str] = Field(description="Up to four questions worth keeping, without repeats.")


class Dropped(_Model):
    title: str
    reason: str


class Critique(_Model):
    target: str
    understanding: Understanding
    objective_was_inferred: bool
    findings: list[Finding] = Field(description="Most urgent first.")
    left_out: list[Dropped] = Field(description="Found, but outside the filters of the request.")
    questions: list[str]
    dropped: list[Dropped] = Field(description="Raised, then rejected.")
    not_examined: list[str] = Field(description="Gaps in this critique, in plain words.")
    scope: list[str] = Field(description="The filters that were used, in plain words.")
    model: str
    budget_usd: float
    critic_version: str
    cost_usd: float
