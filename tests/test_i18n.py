from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import AsyncClient

from app.application.use_cases.ask_rag_use_case import AskRagUseCase
from app.core.i18n import (
    DEFAULT_CONVERSATION_TITLES,
    parse_accept_language,
    resolve_locale,
    t,
)
from app.core.security import get_current_user
from app.domain.exceptions import QuotaExceededException
from app.main import app
from app.schemas.chat import UIFilters
from app.schemas.user import PlanEnum, UserProfile
from app.services.conversation_service import ConversationService


def test_parse_accept_language_rules():
    assert parse_accept_language("pt-BR,pt;q=0.9,en;q=0.8") == "pt"
    assert parse_accept_language("pt-PT") == "pt"
    assert parse_accept_language("es-AR,es;q=0.9") == "es"
    assert parse_accept_language("es-ES") == "es"
    assert parse_accept_language("en-US,en;q=0.9") == "en"
    assert parse_accept_language("fr-FR,fr;q=0.9") == "en"
    assert parse_accept_language("de-DE") == "en"
    assert parse_accept_language("ja-JP") == "en"
    assert parse_accept_language("") is None
    assert parse_accept_language(None) is None


def test_resolve_locale_precedence():
    # Explicit user preference wins over Accept-Language
    assert resolve_locale(preferred_locale="es", accept_language="en-US") == "es"
    assert resolve_locale(preferred_locale="en", accept_language="pt-BR") == "en"
    # Accept-Language used when preferred_locale is None
    assert resolve_locale(preferred_locale=None, accept_language="es-MX") == "es"
    assert resolve_locale(preferred_locale=None, accept_language="fr-FR") == "en"
    assert resolve_locale(preferred_locale=None, accept_language="pt-BR") == "pt"
    # Default fallback when both are missing
    assert resolve_locale(preferred_locale=None, accept_language=None) == "pt"


@pytest.mark.asyncio
async def test_patch_me_preferred_locale_set_and_reset(client: AsyncClient, mock_user: UserProfile):
    app.dependency_overrides[get_current_user] = lambda: mock_user

    mock_supabase = MagicMock()
    update_chain = mock_supabase.table.return_value.update
    update_chain.return_value.eq.return_value.execute.return_value = MagicMock()

    updated_es = UserProfile(
        id=mock_user.id,
        email=mock_user.email,
        plan=mock_user.plan,
        preferred_locale="es",
    )
    updated_auto = UserProfile(
        id=mock_user.id,
        email=mock_user.email,
        plan=mock_user.plan,
        preferred_locale=None,
    )

    try:
        with (
            patch("app.core.dependencies.get_supabase_client", return_value=mock_supabase),
            patch("app.services.auth_service.get_user_profile", return_value=updated_es),
        ):
            res = await client.patch("/api/v1/auth/me", json={"preferred_locale": "es"})
            assert res.status_code == 200
            assert res.json()["preferred_locale"] == "es"
            update_chain.assert_called_with({"preferred_locale": "es"})

        with (
            patch("app.core.dependencies.get_supabase_client", return_value=mock_supabase),
            patch("app.services.auth_service.get_user_profile", return_value=updated_auto),
        ):
            res = await client.patch("/api/v1/auth/me", json={"preferred_locale": None})
            assert res.status_code == 200
            assert res.json()["preferred_locale"] is None
            update_chain.assert_called_with({"preferred_locale": None})

        # Invalid locale rejected by Pydantic
        res_invalid = await client.patch("/api/v1/auth/me", json={"preferred_locale": "fr"})
        assert res_invalid.status_code == 422
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_quota_exceeded_localized_messages():
    use_case = AskRagUseCase(
        llm=AsyncMock(),
        vector_store=AsyncMock(),
        reranker=AsyncMock(),
        database=AsyncMock(),
    )

    for locale, expected_fragment in [
        ("pt", "plano Gratuito"),
        ("es", "plan Gratuito"),
        ("en", "Free plan"),
    ]:
        user = UserProfile(
            id="u-1",
            email="u@test.com",
            plan=PlanEnum.FREE,
            question_count=3,
            preferred_locale=locale,
        )
        with pytest.raises(QuotaExceededException) as exc_info:
            async for _ in use_case.execute(
                query="What is Gnosis?",
                user_id="u-1",
                ui_filters=UIFilters(),
                user_profile=user,
                locale=locale,
            ):
                pass
        assert expected_fragment in str(exc_info.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("default_title", list(DEFAULT_CONVERSATION_TITLES))
async def test_generate_title_async_accepts_all_default_titles(default_title: str):
    mock_client = MagicMock()
    select_res = MagicMock()
    select_res.data = [{"title": default_title}]
    mock_client.table.return_value.select.return_value.eq.return_value.execute.return_value = select_res
    mock_client.table.return_value.update.return_value.eq.return_value.execute.return_value = MagicMock()

    mock_llm = AsyncMock()
    mock_llm.generate_text.return_value = "Astral Projection Meaning"

    service = ConversationService(mock_client)

    with (
        patch("asyncio.sleep", new_callable=AsyncMock),
        patch("app.agents.nodes.utils.get_llm", return_value=mock_llm),
    ):
        await service.generate_title_async("conv-123", "What is astral projection?")

    mock_llm.generate_text.assert_awaited_once()
    mock_client.table.return_value.update.assert_called_with({"title": "Astral Projection Meaning"})


@pytest.mark.asyncio
async def test_verify_second_chamber_localized_by_accept_language(client: AsyncClient, mock_user: UserProfile):
    app.dependency_overrides[get_current_user] = lambda: mock_user
    mock_llm = AsyncMock()
    mock_llm.generate_json.return_value = AsyncMock(valid=False, reason="Invalid")

    try:
        with patch("app.agents.nodes.utils.get_llm", return_value=mock_llm):
            res_en = await client.post(
                "/api/v1/auth/second-chamber/verify",
                json={"passcode": "wrong"},
                headers={"Accept-Language": "en-US"},
            )
            res_es = await client.post(
                "/api/v1/auth/second-chamber/verify",
                json={"passcode": "wrong"},
                headers={"Accept-Language": "es-MX"},
            )
        assert res_en.json()["reason"] == t("second_chamber_invalid", "en")
        assert res_es.json()["reason"] == t("second_chamber_invalid", "es")
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_writer_node_injects_detected_response_language_in_prompt():
    from app.agents.nodes.writer import writer_node

    captured = {}

    class FakeLLM:
        async def generate_text_stream(self, prompt, system_instruction="", **kwargs):
            captured["prompt"] = prompt
            captured["system_instruction"] = system_instruction
            yield "Yes, it is possible to converse directly with the Innermost [Book, p. 10].\n---RECAP---\nSummary.\n---SUGESTOES---\n- Follow up?"

    state = {
        "query": "Is it possible to converse directly with the Inner God?",
        "response_language": "English",
        "research_results": [
            {
                "sub_query": "Inner God",
                "chunks": ["É possível conversar diretamente com o Íntimo."],
                "citations": [{"book_name": "Book", "author": "V.M. Samael", "page": 10, "chamber": 1}],
                "relevance_scores": [0.95],
            }
        ],
        "conversation_history": [],
    }
    config = {"configurable": {"llm": FakeLLM()}}

    with patch("langchain_core.callbacks.manager.adispatch_custom_event", new_callable=AsyncMock):
        res = await writer_node(state, config)

    assert "strictly in English" in captured["system_instruction"]
    assert "strictly in English" in captured["prompt"]
    assert "Yes, it is possible" in res["answer"]


@pytest.mark.asyncio
async def test_patch_me_graceful_fallback_before_migration_007(client: AsyncClient, mock_user: UserProfile):
    app.dependency_overrides[get_current_user] = lambda: mock_user

    mock_supabase = MagicMock()
    calls = []

    def fake_update(payload):
        calls.append(payload)
        chain = MagicMock()
        if "preferred_locale" in payload:
            chain.eq.return_value.execute.side_effect = Exception(
                "{'message': \"Could not find the 'preferred_locale' column of 'users' in the schema cache\", 'code': 'PGRST204'}"
            )
        else:
            chain.eq.return_value.execute.return_value = MagicMock()
        return chain

    mock_supabase.table.return_value.update.side_effect = fake_update

    try:
        with (
            patch("app.core.dependencies.get_supabase_client", return_value=mock_supabase),
            patch("app.services.auth_service.get_user_profile", return_value=mock_user),
        ):
            res = await client.patch("/api/v1/auth/me", json={"preferred_locale": "en"})
            assert res.status_code == 200
            assert calls == [{"preferred_locale": "en"}]

            calls.clear()
            res_mixed = await client.patch(
                "/api/v1/auth/me", json={"preferred_locale": "es", "chamber_level": 2}
            )
            assert res_mixed.status_code == 200
            assert calls == [
                {"chamber_level": 2, "preferred_locale": "es"},
                {"chamber_level": 2},
            ]
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_get_user_profile_fallback_preserves_last_reset_at():
    from datetime import datetime, timezone
    from app.infrastructure.supabase.supabase_database import SupabaseDatabase

    now_iso = datetime.now(timezone.utc).isoformat()
    mock_client = MagicMock()
    select_calls = []

    def fake_select(cols):
        select_calls.append(cols)
        chain = MagicMock()
        if "preferred_locale" in cols:
            chain.eq.return_value.execute.side_effect = Exception(
                "{'message': 'column users.preferred_locale does not exist', 'code': '42703'}"
            )
        else:
            res = MagicMock()
            res.data = [
                {
                    "id": "real-user-uuid",
                    "email": "u@gnosis.chat",
                    "avatar_url": None,
                    "plan": "premium",
                    "chamber_level": 2,
                    "question_count": 7,
                    "last_reset_at": now_iso,
                    "created_at": "2025-01-01T00:00:00+00:00",
                    "stripe_customer_id": None,
                    "subscription_status": "active",
                    "subscription_provider": "stripe",
                    "current_period_end": None,
                }
            ]
            chain.eq.return_value.execute.return_value = res
        return chain

    mock_client.table.return_value.select.side_effect = fake_select
    db = SupabaseDatabase(mock_client)

    profile = await db.get_user_profile("real-user-uuid")
    assert profile.question_count == 7
    assert profile.preferred_locale is None
    assert any("last_reset_at" in c and "preferred_locale" not in c for c in select_calls)
    mock_client.table.return_value.update.assert_not_called()


