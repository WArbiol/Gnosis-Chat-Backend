import pytest
from langchain_core.runnables import RunnableConfig, RunnableLambda

from app.agents.nodes.critique import CritiqueVerdict, critique_node
from app.agents.nodes.orchestrator import OrchestratorDecision
from app.agents.nodes.writer import writer_node
from app.agents.policies import (
    detect_keyword_policy_tags,
    load_policy_content,
    render_active_policies,
)
from app.application.use_cases.ask_rag_use_case import AskRagUseCase
from app.schemas.chat import CitationDraft, UIFilters
from app.schemas.user import PlanEnum, UserProfile
from tests.test_rag_agentic import MockDatabase, MockLLM, MockReranker, MockVectorStore


def test_policy_markdown_contains_points_2_and_3_only():
    content = load_policy_content("sexualidade_identidade")
    assert "dehumanizing" in content
    assert "exclusionary" in content
    assert "infrasexuality" in content
    assert "contemporary Gnosis" in content
    assert "classical Gnosis" in content
    assert "violating the natural order" in content
    assert "pathologizing" in content
    assert "changing sexual orientation" in content
    assert "respect for all humanity in all orientations" in content
    assert "without fabricating book citations" in content
    assert "---RECAP---" in content
    assert "---SUGESTOES---" in content
    # Ensure Points 1 and 4 are NOT present
    assert "1950" not in content
    assert "disclaimer" not in content.lower()


@pytest.mark.parametrize(
    "query,chunks,expected",
    [
        ("O que a gnosis diz sobre homossexuais?", [], ["sexualidade_identidade"]),
        ("What does Gnosis say about homosexuality?", [], ["sexualidade_identidade"]),
        ("¿Qué dice la gnosis sobre el lesbianismo?", [], ["sexualidade_identidade"]),
        ("O que é a Esfera de Lilith?", ["Trecho neutro"], ["sexualidade_identidade"]),
        (
            "Explique o capítulo 12",
            ["Dentro da classificação do Infrassexo na Esfera de Lilith..."],
            ["sexualidade_identidade"],
        ),
        ("Como praticar meditação?", ["A meditação aquieta a mente."], []),
        ("O que é a morte psicológica do Ego?", ["O Ego é composto por defeitos."], []),
    ],
)
def test_keyword_policy_detector(query, chunks, expected):
    assert detect_keyword_policy_tags(query, chunks) == expected


def test_render_active_policies_empty_when_no_tags():
    assert render_active_policies([]) == ""
    assert render_active_policies(None) == ""
    assert render_active_policies(["unknown_tag"]) == ""


@pytest.mark.asyncio
async def test_critique_merges_semantic_and_keyword_policy_tags():
    """Critique activates policy_tags via deterministic safety net even if LLM returns []."""
    llm = MockLLM()
    llm.json_responses["Avalie a qualidade"] = CritiqueVerdict(
        verdict="sufficient",
        feedback="Trechos suficientes.",
        policy_tags=[],
    )
    config = RunnableConfig(configurable={"llm": llm})

    state = {
        "query": "O que é a Esfera de Lilith?",
        "research_results": [
            {
                "sub_query": "esfera de lilith",
                "chunks": ["No âmbito do Infrassexo, na Esfera de Lilith..."],
                "citations": [],
                "relevance_scores": [0.9],
            }
        ],
        "session_counters": {
            "researcher_calls": 1,
            "critique_loops": 0,
            "judge_loops": 0,
            "ask_user_calls": 0,
        },
    }

    result = await critique_node(state, config)
    assert result["critique_verdict"] == "sufficient"
    assert result["policy_tags"] == ["sexualidade_identidade"]


@pytest.mark.asyncio
async def test_critique_preserves_semantic_policy_tag_without_keywords():
    """Critique keeps semantic policy_tags returned by the LLM even if no keyword matches."""
    llm = MockLLM()
    llm.json_responses["Avalie a qualidade"] = CritiqueVerdict(
        verdict="sufficient",
        feedback="Trechos suficientes.",
        policy_tags=["sexualidade_identidade"],
    )
    config = RunnableConfig(configurable={"llm": llm})

    state = {
        "query": "Relacionamentos entre pessoas do mesmo gênero",
        "research_results": [
            {
                "sub_query": "relacionamentos mesmo genero",
                "chunks": ["Trecho sem palavra-chave exata."],
                "citations": [],
                "relevance_scores": [0.9],
            }
        ],
        "session_counters": {
            "researcher_calls": 1,
            "critique_loops": 0,
            "judge_loops": 0,
            "ask_user_calls": 0,
        },
    }

    result = await critique_node(state, config)
    assert result["policy_tags"] == ["sexualidade_identidade"]


@pytest.mark.asyncio
async def test_writer_clean_prompt_on_normal_query_and_injects_policy_on_tagged_query():
    """Writer adds zero policy text on normal queries and injects the .md policy when tagged."""
    captured_sys: list[str] = []

    class CaptureStreamLLM:
        async def generate_text_stream(
            self,
            prompt,
            system_instruction=None,
            temperature=0.3,
            use_premium_model=False,
            on_stream_reset=None,
        ):
            captured_sys.append(system_instruction or "")
            yield "Resposta."

    base_research = [
        {
            "sub_query": "tema",
            "chunks": ["Trecho de referência."],
            "citations": [
                CitationDraft(
                    book_name="Livro Teste",
                    author="Autor Teste",
                    page=10,
                    chamber=1,
                    snippet="Trecho de referência.",
                ).model_dump()
            ],
        }
    ]

    config = RunnableConfig(configurable={"llm": CaptureStreamLLM()})

    # 1. Normal query -> no policy tags -> prompt stays 100% clean
    await RunnableLambda(writer_node).ainvoke(
        {
            "query": "O que é meditação?",
            "response_language": "Portuguese (pt-BR)",
            "research_results": base_research,
            "conversation_history": [],
            "policy_tags": [],
        },
        config,
    )
    assert "ACTIVE EDITORIAL POLICIES" not in captured_sys[0]
    assert "sexual orientation" not in captured_sys[0].lower()

    # 2. Tagged query -> markdown policy injected dynamically
    await RunnableLambda(writer_node).ainvoke(
        {
            "query": "O que a gnosis diz sobre os homossexuais?",
            "response_language": "Portuguese (pt-BR)",
            "research_results": base_research,
            "conversation_history": [],
            "policy_tags": ["sexualidade_identidade"],
        },
        config,
    )
    assert "ACTIVE EDITORIAL POLICIES" in captured_sys[1]
    assert "changing sexual orientation" in captured_sys[1]
    assert "dehumanizing" in captured_sys[1]


@pytest.mark.asyncio
async def test_end_to_end_policy_tags_reset_between_turns():
    """Ensures policy_tags activates on turn 1 and resets cleanly on turn 2 in the same conversation."""
    captured_writer_sys: list[str] = []

    class SpyLLM(MockLLM):
        async def generate_text_stream(
            self,
            prompt,
            system_instruction=None,
            temperature=0.2,
            use_premium_model=False,
            on_stream_reset=None,
        ):
            captured_writer_sys.append(system_instruction or "")
            async for token in super().generate_text_stream(
                prompt, system_instruction, temperature, use_premium_model, on_stream_reset
            ):
                yield token

    llm = SpyLLM()
    vector_store = MockVectorStore()
    reranker = MockReranker()
    db = MockDatabase(
        UserProfile(
            id="u1",
            email="u1@test.com",
            plan=PlanEnum.BASIC,
            chamber_level=1,
            question_count=0,
        )
    )

    # Turn 1: sensitive topic
    llm.json_responses["homossexuais"] = OrchestratorDecision(
        thought="mock",
        next_step="researcher",
        response_language="Portuguese (pt-BR)",
        sub_queries=["sexualidade na gnosis"],
    )
    vector_store.chunks = [
        {
            "text": "Na Esfera de Lilith do Infrassexo...",
            "book_name": "Os Sacramentos da Câmara Nupcial",
            "author": "Samael Aun Weor",
            "page": 220,
            "chamber": 1,
            "chapter": "Cap. X",
            "score": 0.95,
        }
    ]
    use_case = AskRagUseCase(llm, vector_store, reranker, db)

    async for _ in use_case.execute(
        query="O que a gnosis diz sobre homossexuais?",
        user_id="u1",
        ui_filters=UIFilters(),
        user_profile=db.profile,
        conversation_id="conv-policy-reset",
    ):
        pass

    assert len(captured_writer_sys) == 1
    assert "ACTIVE EDITORIAL POLICIES" in captured_writer_sys[0]

    # Turn 2: normal topic on the SAME conversation_id -> must NOT leak Turn 1 policy_tags
    llm.json_responses["meditação"] = OrchestratorDecision(
        thought="mock",
        next_step="researcher",
        response_language="Portuguese (pt-BR)",
        sub_queries=["meditação gnóstica"],
    )
    vector_store.chunks = [
        {
            "text": "A meditação permite o silêncio da mente.",
            "book_name": "Tratado de Psicologia Revolucionária",
            "author": "Samael Aun Weor",
            "page": 42,
            "chamber": 1,
            "chapter": "Cap. IV",
            "score": 0.95,
        }
    ]

    async for _ in use_case.execute(
        query="Como praticar meditação?",
        user_id="u1",
        ui_filters=UIFilters(),
        user_profile=db.profile,
        conversation_id="conv-policy-reset",
    ):
        pass

    assert len(captured_writer_sys) == 2
    assert "ACTIVE EDITORIAL POLICIES" not in captured_writer_sys[1]
