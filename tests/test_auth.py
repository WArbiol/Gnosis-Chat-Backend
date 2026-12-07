import pytest
from httpx import AsyncClient
from unittest.mock import AsyncMock, patch
from app.main import app
from app.core.security import get_current_user
from app.schemas.user import UserProfile, PlanEnum

@pytest.mark.asyncio
async def test_second_chamber_endpoint_removed(client: AsyncClient):
    response = await client.post("/api/v1/auth/second-chamber/verify", json={"passcode": "anything"})
    assert response.status_code == 404

@pytest.mark.asyncio
async def test_invalid_jwt_token_returns_401(client: AsyncClient):
    response = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": "Bearer invalid.token.string"}
    )
    assert response.status_code == 401

@pytest.mark.asyncio
async def test_valid_jwt_token_decodes_correctly(client: AsyncClient):
    import jwt
    from app.core.config import settings

    secret = "test-jwt-secret-key-12345678901234567890"
    original_secret = settings.supabase_jwt_secret
    original_env = settings.app_env
    
    settings.supabase_jwt_secret = secret
    settings.app_env = "production"
    
    user_uuid = "11111111-2222-3333-4444-555555555555"
    user_email = "jwt_test@gnosis.chat"
    
    try:
        payload = {
            "sub": user_uuid,
            "email": user_email,
            "aud": "authenticated",
            "iss": f"{settings.supabase_url}/auth/v1" if settings.supabase_url else "http://test/auth/v1"
        }
        token = jwt.encode(payload, secret, algorithm="HS256")
        
        mock_profile = UserProfile(
            id=user_uuid,
            email=user_email,
            plan=PlanEnum.FREE
        )
        
        with patch("app.core.security._get_or_create_profile", return_value=mock_profile), \
             patch("app.services.auth_service.get_user_profile", return_value=mock_profile):
            
            response = await client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {token}"}
            )
            assert response.status_code == 200
            data = response.json()
            assert data["id"] == user_uuid
            assert data["email"] == user_email
    finally:
        settings.supabase_jwt_secret = original_secret
        settings.app_env = original_env

@pytest.mark.asyncio
async def test_update_me_ignores_chamber_level(client: AsyncClient, mock_user):
    from unittest.mock import MagicMock

    app.dependency_overrides[get_current_user] = lambda: mock_user
    try:
        mock_supabase = MagicMock()
        mock_supabase.table.return_value.update.return_value.eq.return_value.execute.return_value = MagicMock()

        with patch("app.core.dependencies.get_supabase_client", return_value=mock_supabase), \
             patch("app.services.auth_service.get_user_profile", return_value=mock_user):
            response = await client.patch(
                "/api/v1/auth/me",
                json={"display_name": "Walter", "chamber_level": 2}
            )

        assert response.status_code == 200
        assert "chamber_level" not in response.json()
        update_payload = mock_supabase.table.return_value.update.call_args[0][0]
        assert "chamber_level" not in update_payload
        assert update_payload == {"display_name": "Walter"}
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_pdfs_endpoints_lock_to_public_catalog_only(client: AsyncClient, mock_user):
    from unittest.mock import MagicMock

    app.dependency_overrides[get_current_user] = lambda: mock_user
    try:
        mock_supabase = MagicMock()
        catalog_chain = mock_supabase.table.return_value.select.return_value.eq.return_value
        catalog_chain.execute.return_value = MagicMock(data=[{"book_name": "O Matrimônio Perfeito", "author": "Samael Aun Weor"}])

        with patch("app.api.v1.pdfs.get_supabase_client", return_value=mock_supabase):
            res_cat = await client.get("/api/v1/pdfs/catalog")

        assert res_cat.status_code == 200
        assert res_cat.json() == [{"book_name": "O Matrimônio Perfeito", "author": "Samael Aun Weor"}]
        mock_supabase.table.return_value.select.return_value.eq.assert_called_with("chamber", 1)

        # Verify /pdfs/url also enforces .eq("chamber", 1)
        mock_supabase_url = MagicMock()
        url_chain = mock_supabase_url.table.return_value.select.return_value.eq.return_value.eq.return_value
        url_chain.execute.return_value = MagicMock(data=[])

        with patch("app.api.v1.pdfs.get_supabase_client", return_value=mock_supabase_url):
            res_url = await client.get("/api/v1/pdfs/url", params={"book_name": "Restricted Book"})

        assert res_url.status_code == 404
        mock_supabase_url.table.return_value.select.return_value.eq.return_value.eq.assert_called_with("chamber", 1)
    finally:
        app.dependency_overrides.clear()


def test_qdrant_filter_always_locks_to_chamber_one():
    from app.infrastructure.qdrant.qdrant_vector_store import QdrantVectorStore

    store = QdrantVectorStore.__new__(QdrantVectorStore)
    for levels in (None, [2], [1, 2]):
        flt = store._build_qdrant_filter(chamber_levels=levels)
        assert flt is not None
        chamber_conds = [c for c in flt.must if c.key == "chamber"]
        assert len(chamber_conds) == 1
        assert chamber_conds[0].match.any == [1]


@pytest.mark.asyncio
async def test_delete_account_unauthenticated(client: AsyncClient):
    response = await client.post("/api/v1/auth/delete-account")
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_delete_account_authenticated(client: AsyncClient, mock_user):
    app.dependency_overrides[get_current_user] = lambda: mock_user

    with patch("app.services.auth_service.delete_user_account", return_value={"status": "success", "message": "Conta e dados excluídos com sucesso."}):
        response = await client.post("/api/v1/auth/delete-account")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "success"

    app.dependency_overrides.clear()
