"""Read-Only AI Assistant endpoint (POST /api/v1/assistant/chat) with persistent rate limiting."""

from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.ai.service import AssistantService
from app.api.v1.deps import get_db, get_optional_current_user
from app.core.config import get_settings
from app.core.rate_limit import enforce_rate_limit, extract_client_identifier
from app.db.models import User
from app.schemas.assistant import AssistantChatRequest, AssistantChatResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/assistant", tags=["assistant"])


@router.post("/chat", response_model=AssistantChatResponse)
def assistant_chat(
    payload: AssistantChatRequest,
    request: Request,
    current_user: User | None = Depends(get_optional_current_user),
    db: Session = Depends(get_db),
) -> AssistantChatResponse:
    """Conversational read-only observability assistant (Demo with IP rate limit + Admin)."""
    settings = get_settings()
    is_admin = current_user is not None and current_user.role == "admin"

    user_id: uuid.UUID | None
    if is_admin and current_user is not None:
        enforce_rate_limit(
            db,
            bucket_key=f"assistant:admin:{current_user.id}",
            max_requests=settings.admin_assistant_rate_limit_max_requests,
            window_seconds=settings.admin_assistant_rate_limit_window_seconds,
        )
        actor_type = "admin"
        user_id = current_user.id
    else:
        client_id = extract_client_identifier(request)
        enforce_rate_limit(
            db,
            bucket_key=f"assistant:demo:{client_id}",
            max_requests=settings.demo_assistant_rate_limit_max_requests,
            window_seconds=settings.demo_assistant_rate_limit_window_seconds,
        )
        actor_type = "demo"
        user_id = current_user.id if current_user is not None else None

    history_dicts = [turn.model_dump() for turn in payload.history] if payload.history is not None else None
    context_dict = payload.context.model_dump(exclude_none=True) if payload.context is not None else None

    try:
        service = AssistantService()
        return service.chat(
            db,
            payload.message,
            history=history_dicts,
            context=context_dict,
            actor_type=actor_type,
            user_id=user_id,
        )
    except RuntimeError as exc:
        logger.warning("AI Assistant provider configuration error", extra={"error": str(exc)})
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        logger.error(
            "AI Assistant provider execution failure",
            extra={"error_type": type(exc).__name__},
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="O provedor de IA está temporariamente indisponível. Tente novamente em instantes.",
        ) from exc
