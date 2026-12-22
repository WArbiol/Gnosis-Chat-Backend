import pytest
from unittest.mock import AsyncMock, MagicMock
from pydantic import BaseModel
from google.genai.errors import APIError
from app.infrastructure.google.gemini_llm import GeminiLLM


class SampleSchema(BaseModel):
    summary: str


@pytest.mark.asyncio
async def test_generate_text_fallback_on_503():
    llm = GeminiLLM()

    # Mock APIError 503
    err_503 = APIError(503, {"error": {"message": "Model overloaded high spikes"}})

    resp_mock = MagicMock()
    resp_mock.text = "Resposta vinda do fallback 3.5"

    mock_generate = AsyncMock()
    # 1ª tentativa com 3.8 falha com 503, 2ª chamada (com fallback 3.5) tem sucesso
    mock_generate.side_effect = [err_503, resp_mock]

    llm.client.aio.models.generate_content = mock_generate

    result = await llm.generate_text(
        prompt="Pergunta teológica profunda",
        use_premium_model=True
    )

    assert result == "Resposta vinda do fallback 3.5"
    assert mock_generate.call_count == 2
    assert mock_generate.call_args_list[0].kwargs["model"] == "gemini-4-hydrogen"
    assert mock_generate.call_args_list[1].kwargs["model"] == "gemini-3.7-flash"


@pytest.mark.asyncio
async def test_generate_text_stream_fallback_on_503():
    llm = GeminiLLM()

    err_503 = APIError(503, {"error": {"message": "Model overloaded high spikes"}})

    # Chunk stream mock para o fallback
    class MockStream:
        async def __aiter__(self):
            for chunk_text in ["Chunk 1 ", "Chunk 2"]:
                chunk = MagicMock()
                chunk.text = chunk_text
                yield chunk

    mock_stream_call = AsyncMock()
    # 1ª tentativa com 3.8 falha com 503, 2ª chamada (fallback 3.5) retorna o stream
    mock_stream_call.side_effect = [err_503, MockStream()]

    llm.client.aio.models.generate_content_stream = mock_stream_call

    collected = []
    async for chunk in llm.generate_text_stream(
        prompt="Pergunta em streaming",
        use_premium_model=True
    ):
        collected.append(chunk)

    assert "".join(collected) == "Chunk 1 Chunk 2"
    assert mock_stream_call.call_count == 2
    assert mock_stream_call.call_args_list[0].kwargs["model"] == "gemini-4-hydrogen"
    assert mock_stream_call.call_args_list[1].kwargs["model"] == "gemini-3.7-flash"


@pytest.mark.asyncio
async def test_generate_json_fallback_on_503():
    llm = GeminiLLM()

    err_503 = APIError(503, {"error": {"message": "The service is currently unavailable"}})

    resp_mock = MagicMock()
    resp_mock.text = '{"summary": "Sucesso no fallback JSON"}'

    mock_generate = AsyncMock()
    mock_generate.side_effect = [err_503, resp_mock]

    llm.client.aio.models.generate_content = mock_generate

    result = await llm.generate_json(
        prompt="Extrair resumo",
        response_schema=SampleSchema,
        use_premium_model=True
    )

    assert isinstance(result, SampleSchema)
    assert result.summary == "Sucesso no fallback JSON"
    assert mock_generate.call_count == 2
    assert mock_generate.call_args_list[0].kwargs["model"] == "gemini-4-hydrogen"
    assert mock_generate.call_args_list[1].kwargs["model"] == "gemini-3.7-flash"


@pytest.mark.asyncio
async def test_generate_text_stream_double_fallback_on_503():
    """Garante que se tanto 3.8 quanto 3.5 estiverem em pico (503), o sistema cai transparentemente no 2.5-flash."""
    llm = GeminiLLM()

    err_503 = APIError(503, {"error": {"message": "Model overloaded high spikes"}})

    class MockStream:
        async def __aiter__(self):
            for chunk_text in ["Resposta ", "do 2.5"]:
                chunk = MagicMock()
                chunk.text = chunk_text
                yield chunk

    mock_stream_call = AsyncMock()
    # 1ª tentativa 3.7 falha com 503, 2ª tentativa 4-hydrogen falha com 503, 3ª tentativa 3.6 falha com 503, 4ª (3.5-lite) sucede
    mock_stream_call.side_effect = [err_503, err_503, err_503, MockStream()]

    llm.client.aio.models.generate_content_stream = mock_stream_call

    collected = []
    async for chunk in llm.generate_text_stream(
        prompt="Pergunta em streaming crítico",
        use_premium_model=True
    ):
        collected.append(chunk)

    assert "".join(collected) == "Resposta do 2.5"
    assert mock_stream_call.call_count == 4
    assert mock_stream_call.call_args_list[0].kwargs["model"] == "gemini-4-hydrogen"
    assert mock_stream_call.call_args_list[1].kwargs["model"] == "gemini-3.7-flash"
    assert mock_stream_call.call_args_list[2].kwargs["model"] == "gemini-3.6-flash"
    assert mock_stream_call.call_args_list[3].kwargs["model"] == "gemini-3.5-flash-lite"
    assert mock_stream_call.call_args_list[0].kwargs["config"].thinking_config.thinking_level.value == "LOW"
    assert mock_stream_call.call_args_list[1].kwargs["config"].thinking_config.thinking_level.value == "LOW"
    assert mock_stream_call.call_args_list[2].kwargs["config"].thinking_config.thinking_level.value == "LOW"
    assert mock_stream_call.call_args_list[3].kwargs["config"].thinking_config is None
    assert llm.client._api_client._http_options.retry_options.attempts == 1


@pytest.mark.asyncio
async def test_generate_json_fallback_on_timeout():
    """Garante que se um modelo travar além do timeout, o fallback aciona imediatamente."""
    llm = GeminiLLM()

    resp_mock = MagicMock()
    resp_mock.text = '{"summary": "Sucesso após timeout"}'

    # 1ª tentativa demora e sofre TimeoutError, 2ª tentativa responde com sucesso
    mock_generate = AsyncMock()
    mock_generate.side_effect = [TimeoutError("Timeout"), resp_mock]
    llm.client.aio.models.generate_content = mock_generate

    result = await llm.generate_json(
        prompt="Extrair resumo",
        response_schema=SampleSchema,
        use_premium_model=True
    )

    assert isinstance(result, SampleSchema)
    assert result.summary == "Sucesso após timeout"
    assert mock_generate.call_count == 2
    assert mock_generate.call_args_list[0].kwargs["model"] == "gemini-4-hydrogen"
    assert mock_generate.call_args_list[1].kwargs["model"] == "gemini-3.7-flash"


@pytest.mark.asyncio
async def test_generate_embeddings_retry_on_429():
    """Garante que erro 429 de quota/burst no embed_content seja retentado com sucesso."""
    llm = GeminiLLM()

    err_429 = APIError(429, {"error": {"message": "Resource exhausted"}})
    mock_success = MagicMock()
    mock_emb = MagicMock()
    mock_emb.values = [0.1, 0.2, 0.3]
    mock_success.embeddings = [mock_emb]

    mock_embed = AsyncMock(side_effect=[err_429, mock_success])
    llm.client.aio.models.embed_content = mock_embed

    result = await llm.generate_embeddings("texto para vetor")

    assert result == [0.1, 0.2, 0.3]
    assert mock_embed.call_count == 2


@pytest.mark.asyncio
async def test_generate_text_stream_mid_stream_503_recovers_with_reset_callback():
    """Se 3.5-flash-lite cair com 503 NO MEIO do stream, aciona on_stream_reset e completa no 3.1-flash-lite."""
    llm = GeminiLLM()
    err_503 = APIError(503, {"error": {"message": "This model is currently experiencing high demand."}})

    class FailingMidStream:
        async def __aiter__(self):
            c1 = MagicMock()
            c1.text = "Metade abortada "
            yield c1
            c2 = MagicMock()
            c2.text = "que deve sumir..."
            yield c2
            raise err_503

    class FallbackStream:
        async def __aiter__(self):
            for part in ["Resposta ", "completa ", "do fallback."]:
                c = MagicMock()
                c.text = part
                yield c

    mock_stream_call = AsyncMock(side_effect=[FailingMidStream(), FallbackStream()])
    llm.client.aio.models.generate_content_stream = mock_stream_call

    collected: list[str] = []
    reset_count = 0

    async def on_reset():
        nonlocal reset_count
        reset_count += 1
        collected.clear()

    async for chunk in llm.generate_text_stream(
        prompt="Pergunta sobre o Íntimo",
        use_premium_model=True,
        on_stream_reset=on_reset,
    ):
        collected.append(chunk)

    assert reset_count == 1
    assert "".join(collected) == "Resposta completa do fallback."
    assert mock_stream_call.call_count == 2
    assert mock_stream_call.call_args_list[0].kwargs["model"] == "gemini-4-hydrogen"
    assert mock_stream_call.call_args_list[1].kwargs["model"] == "gemini-3.7-flash"
    assert mock_stream_call.call_args_list[0].kwargs["config"].thinking_config.thinking_level.value == "LOW"
    assert mock_stream_call.call_args_list[1].kwargs["config"].thinking_config.thinking_level.value == "LOW"


@pytest.mark.asyncio
async def test_generate_text_stream_mid_stream_503_without_reset_callback_still_raises():
    """Sem on_stream_reset, o erro mid-stream deve continuar sendo levantado para nunca concatenar respostas."""
    llm = GeminiLLM()
    err_503 = APIError(503, {"error": {"message": "Model overloaded"}})

    class FailingMidStream:
        async def __aiter__(self):
            c1 = MagicMock()
            c1.text = "Metade abortada "
            yield c1
            raise err_503

    mock_stream_call = AsyncMock(side_effect=[FailingMidStream()])
    llm.client.aio.models.generate_content_stream = mock_stream_call

    with pytest.raises(APIError):
        async for _ in llm.generate_text_stream(
            prompt="Pergunta sem reset callback",
            use_premium_model=True,
        ):
            pass

    assert mock_stream_call.call_count == 1


@pytest.mark.asyncio
async def test_writer_node_mid_stream_fallback_clears_buffer_and_dispatches_reset():
    """Garante que writer_node limpa chunks_text e emite writer_reset antes dos tokens do fallback."""
    from unittest.mock import patch
    from app.agents.nodes.writer import writer_node

    class MidStreamResetLLM:
        async def generate_text_stream(
            self, prompt, system_instruction=None, temperature=0.2, use_premium_model=False, on_stream_reset=None
        ):
            yield "Texto parcial descartado "
            if on_stream_reset is not None:
                await on_stream_reset()
            yield "Resposta limpa final [Obra, p. 1].\n---RECAP---\nResumo limpo.\n---SUGESTOES---\n- Próxima?"

    dispatched: list[tuple[str, dict]] = []

    async def fake_dispatch(name: str, data: dict):
        dispatched.append((name, data))

    state = {
        "query": "O que é o Íntimo?",
        "response_language": "Portuguese (pt-BR)",
        "research_results": [
            {
                "sub_query": "Íntimo",
                "chunks": ["O Íntimo é o Espírito."],
                "citations": [{"book_name": "Obra", "author": "Autor", "page": 1, "chamber": 1}],
                "relevance_scores": [0.9],
            }
        ],
        "conversation_history": [],
    }
    config = {"configurable": {"llm": MidStreamResetLLM()}}

    with patch("langchain_core.callbacks.manager.adispatch_custom_event", side_effect=fake_dispatch):
        res = await writer_node(state, config)

    assert "descartado" not in res["answer"]
    assert res["answer"] == "Resposta limpa final [Obra, p. 1]."
    assert res["recap"] == "Resumo limpo."
    assert res["suggested_followups"] == ["Próxima?"]
    assert [name for name, _ in dispatched] == ["writer_token", "writer_reset", "writer_token"]


@pytest.mark.asyncio
async def test_ask_rag_use_case_emits_writer_status_on_writer_reset():
    """Garante que o SSE do AskRagUseCase converte writer_reset em status 'writer' retrocompatível."""
    from unittest.mock import patch
    from app.application.use_cases.ask_rag_use_case import AskRagUseCase
    from app.schemas.chat import UIFilters
    from app.schemas.user import PlanEnum, UserProfile

    async def fake_astream_events(*args, **kwargs):
        yield {"event": "on_node_start", "name": "writer", "metadata": {"langgraph_node": "writer"}}
        yield {"event": "on_custom_event", "name": "writer_token", "data": {"text": "Parcial..."}}
        yield {"event": "on_custom_event", "name": "writer_reset", "data": {}}
        yield {"event": "on_custom_event", "name": "writer_token", "data": {"text": "Resposta limpa"}}
        yield {
            "event": "on_chain_end",
            "name": "LangGraph",
            "data": {
                "output": {
                    "answer": "Resposta limpa",
                    "citations": [],
                    "recap": "",
                    "suggested_followups": [],
                    "next_step": "researcher",
                }
            },
        }

    mock_db = AsyncMock()
    mock_db.get_recent_messages.return_value = []
    mock_db.save_message.return_value = "msg-1"

    use_case = AskRagUseCase(
        llm=AsyncMock(),
        vector_store=AsyncMock(),
        reranker=AsyncMock(),
        database=mock_db,
    )
    user = UserProfile(id="u-1", email="u@gnosis.chat", plan=PlanEnum.PREMIUM, question_count=0)

    emitted = []
    with patch("app.application.use_cases.ask_rag_use_case.compiled_graph.astream_events", side_effect=fake_astream_events):
        async for ev in use_case.execute(
            query="Pergunta",
            user_id="u-1",
            ui_filters=UIFilters(),
            user_profile=user,
            conversation_id="conv-1",
            locale="pt",
        ):
            emitted.append(ev)

    writer_statuses = [e for e in emitted if e.get("event") == "status" and e.get("agent") == "writer"]
    assert len(writer_statuses) == 2
    final_ev = [e for e in emitted if e.get("event") == "final"][0]
    assert final_ev["answer"] == "Resposta limpa"


@pytest.mark.asyncio
async def test_generate_text_fallback_on_404_not_found():
    """Garante que modelo descontinuado/removido (404 NOT_FOUND) aciona fallback para o próximo da cascata."""
    llm = GeminiLLM()

    err_404 = APIError(
        404,
        {"error": {"status": "NOT_FOUND", "message": "This model is no longer available to new users."}},
    )
    resp_mock = MagicMock()
    resp_mock.text = "Resposta após fallback 404"

    mock_generate = AsyncMock(side_effect=[err_404, resp_mock])
    llm.client.aio.models.generate_content = mock_generate

    result = await llm.generate_text(prompt="Teste 404", use_premium_model=True)

    assert result == "Resposta após fallback 404"
    assert mock_generate.call_count == 2
    assert mock_generate.call_args_list[0].kwargs["model"] == "gemini-4-hydrogen"
    assert mock_generate.call_args_list[1].kwargs["model"] == "gemini-3.7-flash"


@pytest.mark.asyncio
async def test_generate_text_stream_fallback_on_404_not_found():
    """Garante que streaming faz fallback quando o modelo principal retorna 404 NOT_FOUND."""
    llm = GeminiLLM()

    err_404 = APIError(
        404,
        {"error": {"status": "NOT_FOUND", "message": "Model not found"}},
    )

    class MockStream:
        async def __aiter__(self):
            chunk = MagicMock()
            chunk.text = "Stream fallback 404"
            yield chunk

    mock_stream_call = AsyncMock(side_effect=[err_404, MockStream()])
    llm.client.aio.models.generate_content_stream = mock_stream_call

    collected = []
    async for chunk in llm.generate_text_stream(prompt="Teste stream 404", use_premium_model=True):
        collected.append(chunk)

    assert "".join(collected) == "Stream fallback 404"
    assert mock_stream_call.call_count == 2
    assert mock_stream_call.call_args_list[0].kwargs["model"] == "gemini-4-hydrogen"
    assert mock_stream_call.call_args_list[1].kwargs["model"] == "gemini-3.7-flash"


