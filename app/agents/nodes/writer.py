import re
from typing import Any
from app.agents.policies import render_active_policies
from app.agents.state import GraphState
from app.application.interfaces.llm_gateway import LLMGateway
from app.schemas.conversation import CitationResponse

from langchain_core.runnables import RunnableConfig

INLINE_CITATION_FORMAT = "inline-v1"

_RAW_CITATION_RE = re.compile(
    r"\[\[\s*cite\s*:\s*([0-9,\s;]+)\s*\]\]|\[\s*cite\s*:\s*([0-9,\s;]+)\s*\]",
    re.IGNORECASE,
)
_CANONICAL_CITATION_RE = re.compile(r"\[\[cite:(\d+)\]\]")


def strip_inline_citations(text: str) -> str:
    """Remove inline citation markers cleanly (for history/follow-ups)."""
    if not text:
        return text
    cleaned = _RAW_CITATION_RE.sub("", text)
    cleaned = re.sub(r"[ \t]+([,.;:?!\)])", r"\1", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    return cleaned.strip()


def _serialize_citation(cit: Any, sort_order: int) -> dict[str, Any]:
    if isinstance(cit, dict):
        book_name = cit.get("book_name") or cit.get("pdf_name") or "Unknown"
        data = {
            "book_name": book_name,
            "pdf_name": cit.get("pdf_name") or book_name,
            "author": cit.get("author", "Unknown"),
            "page": cit.get("page", 1),
            "chamber": cit.get("chamber", 1),
            "chapter": cit.get("chapter"),
            "snippet": cit.get("snippet", ""),
            "sort_order": sort_order,
        }
    else:
        book_name = getattr(cit, "book_name", None) or getattr(cit, "pdf_name", "Unknown")
        data = {
            "book_name": book_name,
            "pdf_name": getattr(cit, "pdf_name", None) or book_name,
            "author": getattr(cit, "author", "Unknown"),
            "page": getattr(cit, "page", 1),
            "chamber": getattr(cit, "chamber", 1),
            "chapter": getattr(cit, "chapter", None),
            "snippet": getattr(cit, "snippet", ""),
            "sort_order": sort_order,
        }
    return data


def _collect_round_robin_items(
    research_results: list[dict[str, Any]], max_chunks: int = 14
) -> tuple[list[str], list[Any]]:
    chunks: list[str] = []
    available_citations: list[Any] = []
    seen_chunks: set[str] = set()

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
                        if len(chunks) >= max_chunks:
                            break
            if len(chunks) >= max_chunks:
                break

    return chunks, available_citations


def _deduplicate_sources_for_inline(
    chunks: list[str], available_citations: list[Any]
) -> tuple[list[str], list[dict[str, Any]]]:
    """Group retrieved chunks by (book_name, page) BEFORE numbering [Source #1..#K]
    so every [[cite:N]] maps 1-to-1 to citations[N-1] with zero index drift."""
    key_to_idx: dict[tuple[str, int], int] = {}
    grouped_texts: list[list[str]] = []
    dedup_citations: list[dict[str, Any]] = []

    for text, cit in zip(chunks, available_citations):
        serialized = _serialize_citation(cit, sort_order=len(dedup_citations))
        if not serialized["snippet"] and text:
            serialized["snippet"] = text
        key = (str(serialized["book_name"]), int(serialized["page"]))
        if key not in key_to_idx:
            key_to_idx[key] = len(dedup_citations)
            grouped_texts.append([text])
            dedup_citations.append(serialized)
        else:
            grouped_texts[key_to_idx[key]].append(text)

    merged_chunks = ["\n...\n".join(parts) for parts in grouped_texts]
    return merged_chunks, dedup_citations


def _normalize_inline_citations(text: str) -> str:
    """Normalize malformed LLM citation markers like [[cite: 1, 2]] or [cite:1]
    into canonical [[cite:1]] [[cite:2]] tokens."""
    if not text:
        return text

    def _expand(match: re.Match[str]) -> str:
        raw_nums = match.group(1) or match.group(2) or ""
        nums = re.findall(r"\d+", raw_nums)
        if not nums:
            return ""
        return " ".join(f"[[cite:{int(n)}]]" for n in nums)

    normalized = _RAW_CITATION_RE.sub(_expand, text)
    # Ensure a space between closing LaTeX $ and [[cite:N]] so LatexInlineSyntax still matches
    normalized = re.sub(r"(?<=\$)(?=\[\[cite:)", " ", normalized)
    # Ensure adjacent citations have a single space between them
    normalized = re.sub(r"\]\]\[\[cite:", "]] [[cite:", normalized)
    return normalized


_PUNCT_AFTER_CITE_RE = re.compile(
    r"(?<![.!?;:,(\s])[ \t]*((?:\[\[cite:\d+\]\][ \t]*)+)([.!?;:,])"
)


def _place_citations_after_punctuation(text: str) -> str:
    """Move trailing clause/sentence punctuation before adjacent inline citations
    so prose closes cleanly (e.g. 'texto [[cite:1]].' -> 'texto. [[cite:1]]')."""
    if "[[cite:" not in text:
        return text

    def _swap(match: re.Match[str]) -> str:
        cites = re.sub(r"[ \t]+", " ", match.group(1)).strip()
        punct = match.group(2)
        return f"{punct} {cites}"

    return _PUNCT_AFTER_CITE_RE.sub(_swap, text)


def remap_and_filter_inline_citations(
    answer: str,
    recap: str,
    dedup_citations: list[dict[str, Any]],
) -> tuple[str, str, list[dict[str, Any]]]:
    """Normalize, strip out-of-range markers, filter to cited sources in order of
    first appearance, and deterministically remap [[cite:old]] -> [[cite:new]]."""
    total = len(dedup_citations)
    norm_answer = _normalize_inline_citations(answer)
    norm_recap = _normalize_inline_citations(recap)

    used_old_indices: list[int] = []
    seen_old: set[int] = set()
    for text in (norm_answer, norm_recap):
        for m in _CANONICAL_CITATION_RE.finditer(text):
            idx = int(m.group(1))
            if 1 <= idx <= total and idx not in seen_old:
                seen_old.add(idx)
                used_old_indices.append(idx)

    old_to_new = {old: new for new, old in enumerate(used_old_indices, start=1)}

    def _replace_marker(match: re.Match[str]) -> str:
        old_idx = int(match.group(1))
        new_idx = old_to_new.get(old_idx)
        if new_idx is None:
            return ""
        return f"[[cite:{new_idx}]]"

    def _cleanup_spaces(text: str) -> str:
        cleaned = _CANONICAL_CITATION_RE.sub(_replace_marker, text)
        cleaned = _place_citations_after_punctuation(cleaned)
        cleaned = re.sub(r"[ \t]+([,.;:?!\)])", r"\1", cleaned)
        cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
        return cleaned.strip()

    final_answer = _cleanup_spaces(norm_answer)
    final_recap = _cleanup_spaces(norm_recap)

    if used_old_indices:
        final_citations: list[dict[str, Any]] = []
        for new_sort_order, old_idx in enumerate(used_old_indices):
            cit_copy = dict(dedup_citations[old_idx - 1])
            cit_copy["sort_order"] = new_sort_order
            final_citations.append(cit_copy)
        return final_answer, final_recap, final_citations

    # Zero valid markers emitted by LLM -> keep all deduplicated citations as fallback
    return final_answer, final_recap, dedup_citations


async def writer_node(state: GraphState, config: RunnableConfig) -> dict[str, Any]:
    """Nó Writer que redige a resposta detalhada de alta qualidade esotérica."""
    from app.agents.nodes.utils import get_configurable_llm
    from langchain_core.callbacks.manager import adispatch_custom_event

    llm: LLMGateway = get_configurable_llm(config)
    query = state.get("query", "")
    research_results = state.get("research_results") or []
    history = state.get("conversation_history") or []
    use_inline_citations = state.get("citation_format") == INLINE_CITATION_FORMAT

    # 1. Agregar chunks e citações com intercalação equilibrada (Round-Robin) entre as sub-queries.
    MAX_WRITER_CHUNKS = 14
    chunks, available_citations = _collect_round_robin_items(
        research_results, max_chunks=MAX_WRITER_CHUNKS
    )

    dedup_inline_citations: list[dict[str, Any]] = []
    if use_inline_citations:
        chunks, dedup_inline_citations = _deduplicate_sources_for_inline(
            chunks, available_citations
        )
        source_citations: list[Any] = dedup_inline_citations
        if dedup_inline_citations:
            await adispatch_custom_event(
                "writer_sources",
                {"citations": dedup_inline_citations},
            )
    else:
        source_citations = available_citations

    # 2. Construir contexto para o redator
    context_str = ""
    for idx, (text, cit) in enumerate(zip(chunks, source_citations)):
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

    if use_inline_citations:
        citation_rules = (
            "- Whenever you cite a source, insert ONLY the exact inline token `[[cite:N]]` where `N` is the number from `[Source #N]` above.\n"
            "- ALWAYS place `[[cite:N]]` AFTER the closing punctuation of the sentence or clause (e.g., `...o Íntimo é o Espírito. [[cite:1]]`, NOT `...Espírito [[cite:1]].`).\n"
            "- For multiple sources on the same claim, separate tokens with a space after the punctuation: `...estado atual. [[cite:1]] [[cite:2]]` (never combine them like `[[cite:1, 2]]`).\n"
            "- Do NOT write manual bracket citations like `[Book Title, p. X]` or `[Source #1]` — the UI automatically renders `[[cite:N]]` as an interactive book pill.\n"
            "- Only cite source numbers that actually exist in the Reference Sources below.\n"
            "- Never place `[[cite:N]]` tokens inside `---RECAP---` or `---SUGESTOES---`.\n"
        )
        strict_citation_rules = (
            "2. Include explicit inline citations using `[[cite:N]]` linked strictly to the `[Source #N]` number of the supporting passage.\n"
            "3. Never write `[Source #N]` or manual `[Book Title, p. X]` brackets for citations; use `[[cite:N]]` exclusively.\n"
        )
    else:
        citation_rules = (
            "- Always preserve original book titles verbatim inside citations formatted as '[Book Title, p. X]'.\n"
        )
        strict_citation_rules = (
            "2. Include explicit inline citations linked to the provided sources using '[Book Title, p. X]'.\n"
            "3. Never mention internal source numbers (e.g., never write '[Source #1]'). Use only the book title and page number.\n"
        )

    system_instruction = (
        f"CRITICAL OUTPUT LANGUAGE REQUIREMENT (HIGHEST PRIORITY):\n"
        f"You MUST write your ENTIRE response — including the main answer, the '---RECAP---' section, and every bullet under '---SUGESTOES---' — strictly in {language_directive}.\n"
        "The reference sources below are mostly in Portuguese and Spanish. Even when ALL reference sources are in Portuguese or Spanish, "
        f"you MUST translate and synthesize the teachings faithfully into {language_directive}. NEVER default to Portuguese unless the user's question is in Portuguese.\n"
        "- If writing in Portuguese: use Brazilian Portuguese (pt-BR) with authentic Brazilian spelling (e.g., 'exata', 'fato') and always use 'Gnosis' instead of 'Gnose'.\n"
        f"{citation_rules}\n"
        "Role: You are the Writer of Ask Gnosis (Pergunte à Gnosis). Your task is to write a deeply insightful, clear, solemn, and didactic theological/esoteric answer strictly grounded in the provided reference sources. Never invent information.\n"
        "Strict Rules:\n"
        "1. Write in clean, elegant Markdown.\n"
        f"{strict_citation_rules}"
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
    suggested_followups: list[str] = []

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

    # 3. Mapear e retornar citações finais
    if use_inline_citations:
        answer, recap, final_citations = remap_and_filter_inline_citations(
            answer, recap, dedup_inline_citations
        )
        suggested_followups = [
            cleaned
            for s in suggested_followups
            if (cleaned := strip_inline_citations(s))
        ]
    else:
        seen: set[tuple[Any, Any]] = set()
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
        "suggested_followups": suggested_followups,
    }
