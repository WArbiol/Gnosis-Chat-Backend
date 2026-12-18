from typing import Any
from app.agents.policies import render_active_policies
from app.agents.state import GraphState
from app.application.interfaces.llm_gateway import LLMGateway
from app.schemas.conversation import CitationResponse

from langchain_core.runnables import RunnableConfig

async def writer_node(state: GraphState, config: RunnableConfig) -> dict[str, Any]:
    """Nó Writer que redige a resposta detalhada de alta qualidade esotérica."""
    from app.agents.nodes.utils import get_configurable_llm
    llm: LLMGateway = get_configurable_llm(config)
    query = state.get("query", "")
    research_results = state.get("research_results") or []
    history = state.get("conversation_history") or []

    # 1. Agregar chunks e citações com intercalação equilibrada (Round-Robin) entre as sub-queries.
    # Garante que os melhores resultados ranqueados pelo Vertex AI de CADA sub-query
    # entrem no contexto do Redator sem que uma sub-query monopolize todas as vagas.
    MAX_WRITER_CHUNKS = 14
    chunks: list[str] = []
    available_citations: list[CitationResponse] = []
    seen_chunks = set()

    sub_query_items: list[list[tuple[str, Any]]] = []
    for res in research_results:
        items = list(zip(res.get("chunks", []), res.get("citations", [])))
        if items:
            sub_query_items.append(items)

    if sub_query_items:
        max_depth = max(len(items) for items in sub_query_items)
        for depth in range(max_depth):
            for items in sub_query_items:
                if depth < len(items):
                    text, cit = items[depth]
                    if text not in seen_chunks:
                        seen_chunks.add(text)
                        chunks.append(text)
                        available_citations.append(cit)
                        if len(chunks) >= MAX_WRITER_CHUNKS:
                            break
            if len(chunks) >= MAX_WRITER_CHUNKS:
                break

    # 2. Construir contexto para o redator
    context_str = ""
    for idx, (text, cit) in enumerate(zip(chunks, available_citations)):
        b_name = cit.get("book_name") if isinstance(cit, dict) else getattr(cit, "book_name", "Unknown")
        b_author = cit.get("author") if isinstance(cit, dict) else getattr(cit, "author", "Unknown")
        b_page = cit.get("page") if isinstance(cit, dict) else getattr(cit, "page", 1)
        b_chamber = cit.get("chamber") if isinstance(cit, dict) else getattr(cit, "chamber", 1)
        b_chapter = cit.get("chapter") if isinstance(cit, dict) else getattr(cit, "chapter", "N/A")
        context_str += (
            f"[Source #{idx + 1}]\n"
            f"Book: {b_name}\n"
            f"Author: {b_author}\n"
            f"Page: {b_page}\n"
            f"Chamber: {b_chamber}\n"
            f"Chapter: {b_chapter or 'N/A'}\n"
            f"Text: {text}\n\n"
        )

    detected_lang = (state.get("response_language") or "").strip()
    if not detected_lang:
        user_profile = state.get("user")
        pref = (
            user_profile.get("preferred_locale")
            if isinstance(user_profile, dict)
            else getattr(user_profile, "preferred_locale", None)
        )
        lang_hint = {
            "en": "English",
            "es": "Spanish",
            "pt": "Portuguese (pt-BR)",
        }.get(pref or "", "")
        language_directive = (
            f"the EXACT same language as the User Question (if ambiguous, use {lang_hint})"
            if lang_hint
            else "the EXACT same language as the User Question"
        )
    else:
        language_directive = detected_lang

    system_instruction = (
        f"CRITICAL OUTPUT LANGUAGE REQUIREMENT (HIGHEST PRIORITY):\n"
        f"You MUST write your ENTIRE response — including the main answer, the '---RECAP---' section, and every bullet under '---SUGESTOES---' — strictly in {language_directive}.\n"
        "The reference sources below are mostly in Portuguese and Spanish. Even when ALL reference sources are in Portuguese or Spanish, "
        f"you MUST translate and synthesize the teachings faithfully into {language_directive}. NEVER default to Portuguese unless the user's question is in Portuguese.\n"
        "- If writing in Portuguese: use Brazilian Portuguese (pt-BR) with authentic Brazilian spelling (e.g., 'exata', 'fato') and always use 'Gnosis' instead of 'Gnose'.\n"
        "- Always preserve original book titles verbatim inside citations formatted as '[Book Title, p. X]'.\n\n"
        "Role: You are the Writer of Ask Gnosis (Pergunte à Gnosis). Your task is to write a deeply insightful, clear, solemn, and didactic theological/esoteric answer strictly grounded in the provided reference sources. Never invent information.\n"
        "Strict Rules:\n"
        "1. Write in clean, elegant Markdown.\n"
        "2. Include explicit inline citations linked to the provided sources using '[Book Title, p. X]'.\n"
        "3. Never mention internal source numbers (e.g., never write '[Source #1]'). Use only the book title and page number.\n"
        "4. Maintain a respectful, solemn, and didactic tone.\n"
        "5. IMPORTANT: Strictly distinguish reference book titles (bibliographic metadata) from theological concepts, beings, or entities described in the text. Never treat a book title (e.g., 'Pistis Sophia Desvelada', 'O Divino Daimon', 'O Livro Amarelo') as if it were a deity, process, or entity unless the source text explicitly establishes that relationship.\n"
        f"6. SUMMARY & FOLLOW-UPS: At the very end of your response, add a line containing exactly '---RECAP---' followed by 2 to 3 sentences synthesizing the learning journey strictly in {language_directive}. Then add a line containing exactly '---SUGESTOES---' and below it list 2 to 3 short, thought-provoking follow-up questions strictly in {language_directive} (one per line, starting with '- ')."
    )

    active_policies = render_active_policies(state.get("policy_tags"))
    if active_policies:
        system_instruction = f"{system_instruction}\n\n{active_policies}"

    prompt = (
        f"Reference Sources:\n{context_str}\n"
        f"Recent Conversation History (Auxiliary context):\n{history}\n\n"
        f"User Question: {query}\n\n"
        f"IMPORTANT: Write the entire answer, ---RECAP---, and ---SUGESTOES--- strictly in {language_directive} "
        "(matching the exact language of the User Question above), using only the facts from the Reference Sources."
    )

    from langchain_core.callbacks.manager import adispatch_custom_event
    
    # Chamada com o modelo Premium em stream com suporte a reset em fallback mid-stream
    chunks_text: list[str] = []

    async def _handle_stream_reset() -> None:
        chunks_text.clear()
        await adispatch_custom_event("writer_reset", {})

    async for token in llm.generate_text_stream(
        prompt=prompt,
        system_instruction=system_instruction,
        temperature=0.3,
        use_premium_model=True,
        on_stream_reset=_handle_stream_reset,
    ):
        chunks_text.append(token)
        await adispatch_custom_event("writer_token", {"text": token})
        
    full_text = "".join(chunks_text)
    answer = full_text
    recap = ""
    suggested_followups = []

    if "---RECAP---" in full_text:
        parts = full_text.split("---RECAP---")
        answer = parts[0].strip()
        remainder = parts[1]
        if "---SUGESTOES---" in remainder:
            recap_part, sug_part = remainder.split("---SUGESTOES---")
            recap = recap_part.strip()
            for line in sug_part.strip().split("\n"):
                clean_line = line.strip().lstrip("-* ").strip()
                if clean_line:
                    suggested_followups.append(clean_line)
        else:
            recap = remainder.strip()
    elif "---SUGESTOES---" in full_text:
        parts = full_text.split("---SUGESTOES---")
        answer = parts[0].strip()
        sug_block = parts[1].strip()
        for line in sug_block.split("\n"):
            clean_line = line.strip().lstrip("-* ").strip()
            if clean_line:
                suggested_followups.append(clean_line)

    # 3. Mapear e retornar apenas as citações que foram de fato relevantes/fornecidas
    seen = set()
    final_citations = []
    for cit in available_citations:
        b_name = cit.get("book_name") if isinstance(cit, dict) else getattr(cit, "book_name", "Desconhecido")
        b_page = cit.get("page") if isinstance(cit, dict) else getattr(cit, "page", 1)
        key = (b_name, b_page)
        if key not in seen:
            seen.add(key)
            final_citations.append(cit)

    return {
        "answer": answer,
        "citations": final_citations,
        "recap": recap,
        "suggested_followups": suggested_followups
    }
