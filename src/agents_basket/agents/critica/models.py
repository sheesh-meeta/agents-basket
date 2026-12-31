"""The data that goes into Critica, comes out, and passes between its steps."""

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
    FIX_LATER = "fix_later"
    OPTIONAL = "optional"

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

    # Filters. Optional, and can be combined.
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

    record: bool = Field(
        default=False,
        description="Remember this critique in the project (CRITICA.md and .critica), and check "
        "the earlier findings again. Needs a local folder.",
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
    title: str = Field(description="The problem in one plain sentence of at most 12 words.")
    category: Category
    level: Level
    confidence: Confidence
    evidence: Annotated[list[Evidence], Field(min_length=1)]
    impact: str = Field(
        description="What goes wrong for this project, in one sentence of at most 25 words."
    )
    explanation: str = Field(
        description="How the evidence leads to that, in at most three sentences. Do not repeat "
        "the title or the impact."
    )
    what_to_do: str = Field(
        description="A specific way forward, sized to the project, in at most three sentences."
    )
    effort: Effort = Field(
        description="Work to resolve it: 'small' is under two hours, 'medium' is up to two days, "
        "'large' is more."
    )


class Understanding(_Model):
    summary: str = Field(description="What this is and who it serves, in two or three sentences.")
    objective: str = Field(description="What it is meant to achieve, in one sentence.")
    design: str = Field(description="How it is built or meant to be built, and the key choices.")
    core_files: list[str] = Field(
        default_factory=list,
        description="Paths of at most 20 source files where a mistake would hurt most, the most "
        "important first. Empty for a design document.",
    )


class Use(_Model):
    """Something the project lets people do."""

    what: str = Field(description="What a person or program can do with it, in a few words.")
    promise: str = Field(
        description="What the documentation, types, names or tests say happens, in one sentence."
    )
    forms: list[str] = Field(
        description="Every form that is accepted: kinds of input, places where it can be set, and "
        "ways to change, repeat, remove or stop it."
    )
    files: list[str] = Field(
        description="Paths of the source files that carry it out, the most important first."
    )


class Uses(_Model):
    uses: list[Use] = Field(description="At most 24, those that matter most first.")


class CriticNotes(_Model):
    findings: list[DraftFinding]


class Traced(_Model):
    """A case that a close reader checked."""

    what: str = Field(description="Its name in the code.")
    case: str = Field(description="The input or state most likely to break it, in a few words.")
    holds: bool = Field(description="Whether the code handles that case correctly.")


class CloseNotes(_Model):
    traced: list[Traced] = Field(description="All that you were asked to follow.")
    findings: list[DraftFinding] = Field(description="Include each problem that tracing showed.")


class Ruling(StrEnum):
    STANDS = "stands"
    OVERSTATED = "overstated"
    REFUTED = "refuted"


class Verdict(_Model):
    finding: int = Field(description="The number of the finding.")
    ruling: Ruling
    level: Level = Field(description="The level the evidence supports.")
    confidence: Confidence = Field(description="How sure you are that the problem is real.")
    reason: str


class SkepticNotes(_Model):
    verdicts: list[Verdict]


class Finding(DraftFinding):
    challenged: bool = Field(description="False if the skeptic did not rule on it.")
    also_raised_as: list[Category] = Field(default_factory=list)
    includes: list[str] = Field(
        default_factory=list, description="Titles of findings about the same problem, joined here."
    )
    place: int = Field(
        default=0, exclude=True, description="Its place when all were compared. 0 if they were not."
    )
    number: int = Field(default=0, description="Stays the same in later critiques, if recorded.")
    since: int | None = Field(default=None, description="The version that first raised it.")
    was: Level | None = Field(default=None, description="Its level last time, if that changed.")
    note: str = Field(default="", description="What happened to it since the last version.")


class RecheckResult(StrEnum):
    STILL_THERE = "still_there"
    FIXED = "fixed"
    REASON_HOLDS = "reason_holds"
    REASON_FAILS = "reason_fails"


class Recheck(_Model):
    finding: int = Field(description="The number of the earlier finding.")
    result: RecheckResult
    level: Level = Field(description="The level the evidence supports now.")
    evidence: list[Evidence] = Field(description="One or two quotes from the project as it is now.")
    note: str = Field(description="What you saw, in one sentence.")


class Rechecks(_Model):
    answers: list[Recheck]


class Settled(_Model):
    """An earlier finding that was fixed or accepted."""

    number: int
    title: str
    note: str


class SameProblem(_Model):
    """Findings that one change would resolve."""

    findings: list[int] = Field(description="The numbers of two or more findings.")


class Pair(_Model):
    """Two findings that quote the same lines."""

    findings: list[int] = Field(description="The two numbers.")
    change: str = Field(description="The change each one needs, in at most 20 words.")
    same_problem: bool = Field(description="True if one change resolves both.")


class Overlaps(_Model):
    pairs: list[Pair] = Field(
        default_factory=list, description="Your decision on each pair that quotes the same lines."
    )
    groups: list[SameProblem] = Field(description="Empty if every finding is a separate problem.")
    order: list[int] = Field(description="The numbers of all findings, the first to fix first.")
    case_against: str = Field(
        description="Your verdict: its one strength most worth protecting, then the strongest "
        "honest case against it, in at most two sentences and 45 words."
    )


class Dropped(_Model):
    title: str
    reason: str


class Critique(_Model):
    target: str
    understanding: Understanding
    objective_was_inferred: bool
    case_against: str = Field(description="The critique in a sentence or two. May be empty.")
    findings: list[Finding] = Field(description="Most urgent first.")
    version: int | None = Field(description="Counts the critiques on record. None if not recorded.")
    fixed: list[Settled] = Field(description="Earlier findings that this critique found fixed.")
    accepted: list[Settled] = Field(description="Findings the author accepted, with the reasons.")
    left_out: list[Dropped] = Field(description="Found, but outside the filters of the request.")
    dropped: list[Dropped] = Field(description="Raised, then rejected.")
    not_examined: list[str] = Field(description="Gaps in this critique, in plain words.")
    scope: list[str] = Field(description="The filters that were used, in plain words.")
    followed: list[Traced] = Field(
        default_factory=list, description="What was followed step by step through the code."
    )
    model: str
    budget_usd: float
    critica_version: str
    cost_usd: float
