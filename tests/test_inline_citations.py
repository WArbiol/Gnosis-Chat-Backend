from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from app.agents.nodes.writer import (
    INLINE_CITATION_FORMAT,
    remap_and_filter_inline_citations,
    strip_inline_citations,
    writer_node,
)
from app.application.use_cases.ask_rag_use_case import AskRagUseCase
from app.schemas.chat import UIFilters
from app.schemas.user import PlanEnum, UserProfile
from app.services.conversation_service import ConversationService


def test_strip_inline_citations_cleans_markers_and_punctuation():
    raw = "A Essência é divina [[cite:1]] , e o Ego deve morrer [[cite:2, 3]]."
    assert strip_inline_citations(raw) == "A Essência é divina, e o Ego deve morrer."


def test_remap_and_filter_normalizes_glitches_reorders_and_strips_invalid():
    dedup = [
        {"book_name": "Livro A", "pdf_name": "Livro A", "page": 10, "snippet": "A", "sort_order": 0},
        {"book_name": "Livro B", "pdf_name": "Livro B", "page": 20, "snippet": "B", "sort_order": 1},
        {"book_name": "Livro C", "pdf_name": "Livro C", "page": 30, "snippet": "C", "sort_order": 2},
    ]
    answer = "Primeiro ponto [[cite: 3, 1]] e equação $E=mc^2$[cite:3] e inválido [[cite:99]] ."
    recap = "Síntese com [[cite:1]]."

    final_answer, final_recap, final_cits = remap_and_filter_inline_citations(
        answer, recap, dedup
    )

    assert final_answer == "Primeiro ponto [[cite:1]] [[cite:2]] e equação $E=mc^2$ [[cite:1]] e inválido."
    assert final_recap == "Síntese com. [[cite:2]]"
    assert [(c["book_name"], c["page"], c["sort_order"]) for c in final_cits] == [
        ("Livro C", 30, 0),
        ("Livro A", 10, 1),
    ]


def test_remap_moves_sentence_punctuation_before_inline_citations():
    dedup = [
        {"book_name": "Livro A", "pdf_name": "Livro A", "page": 10, "snippet": "A", "sort_order": 0},
        {"book_name": "Livro B", "pdf_name": "Livro B", "page": 20, "snippet": "B", "sort_order": 1},
    ]
    answer = "Nosso estado atual [[cite:1]] [[cite:2]]. Na perspectiva da Gnosis, isso ocorre [[cite:1]], gerando dispersão [[cite:2]]."
    final_answer, _, _ = remap_and_filter_inline_citations(answer, "", dedup)
    assert final_answer == (
        "Nosso estado atual. [[cite:1]] [[cite:2]] "
        "Na perspectiva da Gnosis, isso ocorre, [[cite:1]] gerando dispersão. [[cite:2]]"
    )


def test_remap_zero_markers_keeps_all_deduplicated_citations_as_fallback():
    dedup = [
        {"book_name": "Livro A", "pdf_name": "Livro A", "page": 10, "snippet": "A", "sort_order": 0},
        {"book_name": "Livro B", "pdf_name": "Livro B", "page": 20, "snippet": "B", "sort_order": 1},
    ]
    final_answer, final_recap, final_cits = remap_and_filter_inline_citations(
        "Resposta sem marcadores.", "Resumo.", dedup
    )
    assert final_answer == "Resposta sem marcadores."
    assert final_recap == "Resumo."
    assert len(final_cits) == 2


@pytest.mark.asyncio
async def test_writer_inline_v1_deduplicates_before_numbering_and_emits_sources():
    captured_prompt: list[str] = []
    dispatched: list[tuple[str, dict]] = []

    class InlineMockLLM:
        async def generate_text_stream(
            self, prompt, system_instruction=None, temperature=0.2, use_premium_model=False, on_stream_reset=None
        ):
            captured_prompt.append(prompt)
            yield "O Íntimo é o Espírito [[cite:2]].\n"
            yield "---RECAP---\nSíntese sem erro.\n"
            yield "---SUGESTOES---\n- Como despertar a consciência [[cite:1]]?"

    async def fake_dispatch(name: str, data: dict):
        dispatched.append((name, data))

    state = {
        "query": "O que é o Íntimo?",
        "response_language": "Portuguese (pt-BR)",
        "citation_format": INLINE_CITATION_FORMAT,
        "research_results": [
            {
                "sub_query": "Íntimo",
                "chunks": ["Chunk 1 página 10.", "Chunk 2 mesma página 10.", "Chunk página 42."],
                "citations": [
                    {"book_name": "Livro A", "author": "Autor", "page": 10, "chamber": 1, "snippet": "Chunk 1 página 10."},
                    {"book_name": "Livro A", "author": "Autor", "page": 10, "chamber": 1, "snippet": "Chunk 2 mesma página 10."},
                    {"book_name": "Livro B", "author": "Autor", "page": 42, "chamber": 1, "snippet": "Chunk página 42."},
                ],
                "relevance_scores": [0.95, 0.90, 0.85],
            }
        ],
        "conversation_history": [],
    }
    config = {"configurable": {"llm": InlineMockLLM()}}

    with patch("langchain_core.callbacks.manager.adispatch_custom_event", side_effect=fake_dispatch):
        res = await writer_node(state, config)

    # Deduplicated BEFORE numbering: only [Source #1] (Livro A p.10) and [Source #2] (Livro B p.42)
    assert "[Source #1]" in captured_prompt[0]
    assert "[Source #2]" in captured_prompt[0]
    assert "[Source #3]" not in captured_prompt[0]
    assert "Chunk 1 página 10." in captured_prompt[0]
    assert "Chunk 2 mesma página 10." in captured_prompt[0]

    # writer_sources emitted before first writer_token
    assert dispatched[0][0] == "writer_sources"
    assert len(dispatched[0][1]["citations"]) == 2
    assert dispatched[0][1]["citations"][1]["book_name"] == "Livro B"
    assert dispatched[1][0] == "writer_token"

    # Remapped: only Livro B was cited as [[cite:2]], so it becomes [[cite:1]] with sort_order=0,
    # and the period moves cleanly before the inline citation pill.
    assert res["answer"] == "O Íntimo é o Espírito. [[cite:1]]"
    assert len(res["citations"]) == 1
    assert res["citations"][0]["book_name"] == "Livro B"
    assert res["citations"][0]["pdf_name"] == "Livro B"
    assert res["citations"][0]["page"] == 42
    assert res["citations"][0]["sort_order"] == 0
    assert res["suggested_followups"] == ["Como despertar a consciência?"]


@pytest.mark.asyncio
async def test_ask_rag_use_case_emits_sources_event_and_sanitizes_history():
    captured_initial_state: dict = {}

    async def fake_astream_events(initial_state, *args, **kwargs):
        captured_initial_state.update(initial_state)
        yield {"event": "on_node_start", "name": "writer", "metadata": {"langgraph_node": "writer"}}
        yield {
            "event": "on_custom_event",
            "name": "writer_sources",
            "data": {
                "citations": [
                    {"book_name": "Livro A", "pdf_name": "Livro A", "page": 10, "snippet": "Trecho A", "sort_order": 0}
                ]
            },
        }
        yield {"event": "on_custom_event", "name": "writer_token", "data": {"text": "Texto [[cite:1]]."}}
        yield {
            "event": "on_chain_end",
            "name": "LangGraph",
            "data": {
                "output": {
                    "answer": "Texto [[cite:1]].",
                    "citations": [
                        {"book_name": "Livro A", "pdf_name": "Livro A", "page": 10, "snippet": "Trecho A", "sort_order": 0}
                    ],
                    "recap": "",
                    "suggested_followups": [],
                    "next_step": "researcher",
                }
            },
        }

    mock_db = AsyncMock()
    mock_db.get_recent_messages.return_value = [
        {"role": "user", "content": "Pergunta 1"},
        {"role": "assistant", "content": "Resposta anterior [[cite:1]] [[cite:2]]."},
    ]
    mock_db.save_message.return_value = "msg-2"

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
            query="Pergunta 2",
            user_id="u-1",
            ui_filters=UIFilters(),
            user_profile=user,
            conversation_id="conv-1",
            locale="pt",
            citation_format=INLINE_CITATION_FORMAT,
        ):
            emitted.append(ev)

    assert captured_initial_state["citation_format"] == INLINE_CITATION_FORMAT
    assert captured_initial_state["conversation_history"][1]["content"] == "Resposta anterior."

    sources_events = [e for e in emitted if e.get("event") == "sources"]
    assert len(sources_events) == 1
    assert sources_events[0]["citations"][0]["pdf_name"] == "Livro A"
    assert sources_events[0]["citations"][0]["snippet"] == "Trecho A"


def test_conversation_service_sorts_citations_by_sort_order():
    mock_client = MagicMock()
    service = ConversationService(mock_client)

    conv_id = "11111111-1111-1111-1111-111111111111"
    user_id = "22222222-2222-2222-2222-222222222222"
    msg_id = "33333333-3333-3333-3333-333333333333"

    conv_res = MagicMock(
        data=[
            {
                "id": conv_id,
                "user_id": user_id,
                "title": "Teste",
                "is_pinned": False,
                "created_at": "2026-01-01T00:00:00+00:00",
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        ]
    )
    msgs_res = MagicMock(
        data=[
            {
                "id": msg_id,
                "conversation_id": conv_id,
                "role": "assistant",
                "content": "Texto [[cite:1]] [[cite:2]].",
                "route": "RAG",
                "token_count": 10,
                "created_at": "2026-01-01T00:00:00+00:00",
                "suggested_followups": [],
                "citations": [
                    {
                        "id": "44444444-4444-4444-4444-444444444442",
                        "message_id": msg_id,
                        "pdf_name": "Livro Segundo",
                        "page": 20,
                        "sort_order": 1,
                        "snippet": "S2",
                    },
                    {
                        "id": "44444444-4444-4444-4444-444444444441",
                        "message_id": msg_id,
                        "pdf_name": "Livro Primeiro",
                        "page": 10,
                        "sort_order": 0,
                        "snippet": "S1",
                    },
                ],
            }
        ]
    )

    with patch.object(service, "_execute", side_effect=[conv_res, msgs_res]):
        detail = service.get_conversation(conv_id)

    assert detail is not None
    assert [c.pdf_name for c in detail.messages[0].citations] == [
        "Livro Primeiro",
        "Livro Segundo",
    ]
