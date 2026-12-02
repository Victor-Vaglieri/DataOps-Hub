"""Pydantic v2 schemas for Slice 5 Read-Only AI Assistant API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class AssistantHistoryMessage(BaseModel):
    """Single historical conversation turn passed to the assistant."""

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=2000)


class AssistantChatContext(BaseModel):
    """Optional operational context scoping the assistant's investigation."""

    pipeline_id: str | None = None
    run_id: str | None = None
    incident_id: str | None = None


class AssistantChatRequest(BaseModel):
    """Request payload for POST /api/v1/assistant/chat."""

    message: str
    history: list[AssistantHistoryMessage] | None = Field(default=None, max_length=10)
    context: AssistantChatContext | None = None

    @field_validator("message")
    @classmethod
    def _validate_message(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("A mensagem não pode estar vazia.")
        if len(value) > 2000:
            raise ValueError("A mensagem excede o limite máximo de 2000 caracteres.")
        return stripped


class AssistantCitation(BaseModel):
    """Verifiable operational entity reference returned in assistant answers."""

    type: str
    id: str


class AssistantToolUsage(BaseModel):
    """Transparent record of a read-only tool call executed during diagnosis."""

    name: str
    args: dict[str, Any] = Field(default_factory=dict)


class AssistantChatResponse(BaseModel):
    """Response payload for POST /api/v1/assistant/chat."""

    answer: str
    citations: list[AssistantCitation] = Field(default_factory=list)
    tools_used: list[AssistantToolUsage] = Field(default_factory=list)
    provider: Literal["mock", "gemini"]
    model: str
    refusal: bool
