import asyncio
from typing import Any
from app.agents.state import GraphState, ResearchResult
from app.application.interfaces.llm_gateway import LLMGateway
from app.application.interfaces.vector_store_gateway import VectorStoreGateway
from app.application.interfaces.reranker_gateway import RerankerGateway
from app.schemas.chat import CitationDraft

async def transform_query(llm: LLMGateway, query: str) -> str:
    """Melhora a query original usando sinônimos e expansão para otimizar busca vetorial."""
    prompt = (
        "Reescreva a seguinte consulta gnóstica para torná-la mais propensa a encontrar correspondências "
        "relevantes em uma busca vetorial de livros. Adicione sinônimos e termos relacionados usados em gnosticismo, "
        "sem alterar o significado original.\n"
        f"Consulta original: {query}\n"
        "Retorne apenas a consulta reformulada final, sem explicações."
    )
    return await llm.generate_text(
        prompt=prompt,
        temperature=0.3,
        use_premium_model=False # Lite (Flash 3.0 Lite)
    )

async def process_single_query(
    sub_query: str,
    metadata_filters: dict[str, Any],
    llm: LLMGateway,
    vector_store: VectorStoreGateway,
    reranker: RerankerGateway,
    skip_transform: bool = False,
    top_n: int = 14
) -> ResearchResult:
    """Processa uma única sub-query: transform, embed, retrieval e re-rank."""
    # 1. Query Transformation
    if skip_transform:
        transformed = sub_query
    else:
        transformed = await transform_query(llm, sub_query)

    # 2. Embedding Generation
    vector = await llm.generate_embeddings(transformed)

    # 3. Vector Database Retrieval (busca até 30 chunks, sempre restrito ao acervo público / chamber = 1)
    raw_chunks = await vector_store.search_books(
        query_vector=vector,
        limit=30,
        books=metadata_filters.get("books"),
        authors=metadata_filters.get("authors"),
        chamber_levels=[1],
        chapters=metadata_filters.get("chapters"),
        page_start=metadata_filters.get("page_start"),
        page_end=metadata_filters.get("page_end")
    )

    if not raw_chunks:
        return {
            "sub_query": sub_query,
            "chunks": [],
            "citations": [],
            "relevance_scores": []
        }

    # 4. Cross-Encoder Re-Ranking (Vertex AI) -> seleciona top N (padrão 14)
    ranked_chunks = await reranker.rerank(
        query=sub_query,
        documents=raw_chunks,
        top_n=top_n
    )

    # Mapear chunks reordenados
    chunks: list[str] = []
    citations: list[CitationDraft] = []
    scores: list[float] = []

    for item in ranked_chunks:
        chunks.append(item["text"])
        citations.append(
            CitationDraft(
                book_name=item["book_name"],
                author=item["author"],
                page=item["page"],
                chamber=item["chamber"],
                chapter=item["chapter"],
                snippet=item["text"]
            ).model_dump()
        )
        scores.append(item["score"])

    return {
        "sub_query": sub_query,
        "chunks": chunks,
        "citations": citations,
        "relevance_scores": scores
    }

from langchain_core.runnables import RunnableConfig

async def researcher_node(state: GraphState, config: RunnableConfig) -> dict[str, Any]:
    """Nó Researcher executando buscas paralelas em lote para todas as sub-queries."""
    from app.agents.nodes.utils import (
        get_configurable_llm,
        get_configurable_vector_store,
        get_configurable_reranker
    )
    llm: LLMGateway = get_configurable_llm(config)
    vector_store: VectorStoreGateway = get_configurable_vector_store(config)
    reranker: RerankerGateway = get_configurable_reranker(config)

    sub_queries = state.get("sub_queries") or [state.get("query", "")]
    metadata_filters = state.get("metadata_filters") or {}
    counters = state.get("session_counters")

    critique_loops = counters.get("critique_loops", 0) if counters else 0
    skip_transform = (critique_loops == 0)

    # Busca Adaptativa: Aumenta a quantidade de chunks re-ranqueados em buscas de refino
    if critique_loops == 0:
        adaptive_top_n = 14
    elif critique_loops == 1:
        adaptive_top_n = 18
    else:
        adaptive_top_n = 22

    # 1. Executar pesquisas assíncronas com leve espaçamento entre sub-queries para prevenir burst rate-limits (429) no embedding
    async def _execute_with_delay(index: int, query_text: str) -> ResearchResult:
        if index > 0:
            await asyncio.sleep(index * 0.08)
        return await process_single_query(
            query_text,
            metadata_filters,
            llm,
            vector_store,
            reranker,
            skip_transform=skip_transform,
            top_n=adaptive_top_n
        )

    tasks = [
        _execute_with_delay(i, sq)
        for i, sq in enumerate(sub_queries[:6])
    ]
    results = await asyncio.gather(*tasks)

    # 2. Incrementar contador de chamadas
    if counters:
        counters["researcher_calls"] += 1

    # Agregar os novos resultados aos existentes para não perder o contexto das buscas anteriores
    existing_results = state.get("research_results") or []
    combined_results = existing_results + results

    return {
        "research_results": combined_results,
        "session_counters": counters
    }
