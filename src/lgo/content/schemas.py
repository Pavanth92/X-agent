"""Structured model outputs for the content pipeline. All are data; none are executed."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

PROMPT_VERSION = "content-v3"


class TopicChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item: int = Field(ge=1, le=60, description="Number of the source item in the list")
    why: str = Field(min_length=5, max_length=240, description="Why this matters to the audience")
    angle: str = Field(min_length=8, max_length=240, description="A one-sentence angle for a post")


class TopicPicks(BaseModel):
    model_config = ConfigDict(extra="forbid")
    picks: list[TopicChoice] = Field(min_length=0, max_length=10)


class CandidateClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim: str = Field(
        min_length=3, max_length=280, description="A factual statement the post makes"
    )
    quote: str = Field(
        min_length=8,
        max_length=400,
        description="Exact words copied from the SOURCE that support it",
    )


class Candidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=20, max_length=400, description="The post, at most 280 characters")
    format: Literal["question", "take", "explainer", "observation", "humour", "list"]
    claims: list[CandidateClaim] = Field(max_length=4)


class CandidateSet(BaseModel):
    model_config = ConfigDict(extra="forbid")
    candidates: list[Candidate] = Field(min_length=5, max_length=5)


class CandidateScore(BaseModel):
    model_config = ConfigDict(extra="forbid")

    number: int = Field(ge=1, le=5)
    hook: int = Field(ge=1, le=5, description="Would the first line make a reader stop scrolling?")
    readability: int = Field(ge=1, le=5)
    relevance: int = Field(
        ge=1, le=5, description="Relevance to people interested in business, AI, tech and building"
    )
    factual: Literal["supported", "unsupported", "unclear"] = Field(
        description="Is every factual statement supported by the SOURCE?"
    )
    problem: str = Field(default="", max_length=240)


class JudgeScores(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scores: list[CandidateScore] = Field(min_length=5, max_length=5)
