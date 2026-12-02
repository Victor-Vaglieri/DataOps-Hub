"""Hardening tests for Slice 5 AI Assistant payload/history bounds and 64 KB ASGI body limit."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from app.main import ASSISTANT_CHAT_MAX_BODY_BYTES


class TestAssistantHistorySchemaAndBodyLimitHardening:
    """Verify strict 512 MB RAM payload guardrails on POST /api/v1/assistant/chat."""

    def test_history_with_11_turns_rejected_with_422(self, seeded_client: Any) -> None:
        seeded_client.cookies.clear()
        history_11 = [
            {"role": "user" if idx % 2 == 0 else "assistant", "content": f"Turno {idx}"} for idx in range(11)
        ]

        resp = seeded_client.post(
            "/api/v1/assistant/chat",
            json={"message": "Quais incidentes estão abertos?", "history": history_11},
        )
        assert resp.status_code == 422, (
            f"Expected 422 for 11 history turns, got {resp.status_code}: {resp.text}"
        )

    def test_history_turn_exceeding_2000_chars_rejected_with_422(self, seeded_client: Any) -> None:
        seeded_client.cookies.clear()
        oversized_turn = [{"role": "user", "content": "x" * 2001}]

        resp = seeded_client.post(
            "/api/v1/assistant/chat",
            json={"message": "Quais incidentes estão abertos?", "history": oversized_turn},
        )
        assert resp.status_code == 422, (
            f"Expected 422 for 2001-char history turn, got {resp.status_code}: {resp.text}"
        )

    def test_valid_history_with_10_turns_up_to_2000_chars_succeeds_with_200(self, seeded_client: Any) -> None:
        seeded_client.cookies.clear()
        history_10 = [
            {"role": "user" if idx % 2 == 0 else "assistant", "content": "a" * 2000} for idx in range(10)
        ]

        resp = seeded_client.post(
            "/api/v1/assistant/chat",
            json={"message": "Quais incidentes estão abertos?", "history": history_10},
        )
        assert resp.status_code == 200, (
            f"Expected 200 for valid 10-turn history, got {resp.status_code}: {resp.text}"
        )
        data = resp.json()
        assert data["refusal"] is False
        assert data["provider"] == "mock"

    def test_raw_body_over_64kb_with_content_length_rejected_with_413(self, seeded_client: Any) -> None:
        seeded_client.cookies.clear()
        # Construct a raw JSON payload strictly larger than 65_536 bytes
        padding = "z" * (ASSISTANT_CHAT_MAX_BODY_BYTES + 1024)
        raw_payload = json.dumps({"message": "oi", "padding": padding}).encode("utf-8")
        assert len(raw_payload) > ASSISTANT_CHAT_MAX_BODY_BYTES

        resp = seeded_client.post(
            "/api/v1/assistant/chat",
            content=raw_payload,
            headers={"Content-Type": "application/json"},
        )
        assert resp.status_code == 413, (
            f"Expected 413 Payload Too Large for >64 KB body, got {resp.status_code}: {resp.text}"
        )

    def test_chunked_streaming_body_over_64kb_without_content_length_rejected_with_413(
        self, app: Any
    ) -> None:
        """Exercise the pure ASGI middleware directly with chunked frames and no Content-Length."""
        chunk = b"x" * 16_384
        # 5 chunks = 81_920 bytes > 65_536 bytes; middleware must abort on chunk 5 without reading further
        chunks_to_send = [b'{"message":"', chunk, chunk, chunk, chunk, chunk, b'"}']
        idx = 0
        chunks_read = 0
        sent_messages: list[dict[str, Any]] = []

        async def fake_receive() -> dict[str, Any]:
            nonlocal idx, chunks_read
            if idx < len(chunks_to_send):
                part = chunks_to_send[idx]
                idx += 1
                chunks_read += 1
                return {"type": "http.request", "body": part, "more_body": idx < len(chunks_to_send)}
            return {"type": "http.request", "body": b"", "more_body": False}

        async def fake_send(message: dict[str, Any]) -> None:
            sent_messages.append(message)

        scope: dict[str, Any] = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/v1/assistant/chat",
            "raw_path": b"/api/v1/assistant/chat",
            "query_string": b"",
            "headers": [
                (b"content-type", b"application/json"),
                (b"transfer-encoding", b"chunked"),
            ],
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 8000),
        }

        asyncio.run(app(scope, fake_receive, fake_send))

        start_msg = next(msg for msg in sent_messages if msg["type"] == "http.response.start")
        assert start_msg["status"] == 413, f"Expected 413 for chunked >64 KB body, got {start_msg}"
        # Stopped reading immediately once > 64 KB was exceeded (chunk 5 out of 7)
        assert chunks_read < len(chunks_to_send), (
            "Middleware should abort streaming immediately upon exceeding 64 KB "
            f"(read {chunks_read}/{len(chunks_to_send)})"
        )

    def test_openapi_schema_preserves_assistant_chat_request(self, seeded_client: Any) -> None:
        resp = seeded_client.get("/openapi.json")
        assert resp.status_code == 200
        schema = resp.json()
        post_spec = schema["paths"]["/api/v1/assistant/chat"]["post"]
        req_ref = post_spec["requestBody"]["content"]["application/json"]["schema"]["$ref"]
        assert req_ref.endswith("/AssistantChatRequest")

        history_prop = schema["components"]["schemas"]["AssistantChatRequest"]["properties"]["history"]
        serialized = json.dumps(history_prop)
        assert '"maxItems": 10' in serialized
