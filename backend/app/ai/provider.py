"""Abstract AI provider interface and structured response dataclasses."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class ToolCallRecord:
    """Record of a single read-only tool invocation made during a chat turn."""

    name: str
    args: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class CitationRecord:
    """Verifiable reference to a real operational entity returned by tools."""

    type: str
    id: str


@dataclass(slots=True)
class AIProviderResponse:
    """Structured response produced by an AIProvider implementation."""

    answer: str
    citations: list[CitationRecord] = field(default_factory=list)
    tools_used: list[ToolCallRecord] = field(default_factory=list)
    provider: str = "mock"
    model: str = "mock-deterministic-v1"
    refusal: bool = False
    token_usage: dict[str, int] = field(
        default_factory=lambda: {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    )


class AIProvider(ABC):
    """Abstract base class for read-only DataOps Hub AI providers (Mock and Gemini)."""

    provider_name: str = "mock"
    model_name: str = "mock-deterministic-v1"

    @abstractmethod
    def generate_response(
        self,
        *,
        message: str,
        history: list[dict[str, str]],
        context: dict[str, Any],
        tool_executor: Callable[[str, dict[str, Any]], Any],
        max_tool_calls: int = 5,
    ) -> AIProviderResponse:
        """Investigate operational state via read-only tool_executor and return a grounded answer."""
