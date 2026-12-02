"""Read-only AI Assistant subsystem (sanitizer, 6 read-only tools, mock/Gemini providers, service)."""

from app.ai.gemini_provider import GeminiAIProvider
from app.ai.mock_provider import MockAIProvider
from app.ai.provider import AIProvider, AIProviderResponse, CitationRecord, ToolCallRecord
from app.ai.sanitizer import sanitize_for_llm, sanitize_history
from app.ai.service import AssistantService
from app.ai.tools import (
    ALLOWED_TOOLS,
    TOOL_REGISTRY,
    execute_read_only_tool,
    get_pipeline_metrics,
    get_quality_report,
    get_run_details,
    get_run_logs,
    list_incidents,
    list_runs,
)

__all__ = [
    "AIProvider",
    "AIProviderResponse",
    "ALLOWED_TOOLS",
    "AssistantService",
    "CitationRecord",
    "GeminiAIProvider",
    "MockAIProvider",
    "TOOL_REGISTRY",
    "ToolCallRecord",
    "execute_read_only_tool",
    "get_pipeline_metrics",
    "get_quality_report",
    "get_run_details",
    "get_run_logs",
    "list_incidents",
    "list_runs",
    "sanitize_for_llm",
    "sanitize_history",
]
