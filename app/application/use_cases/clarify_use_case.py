import logging
from typing import AsyncGenerator, Any
from app.core.i18n import SupportedLocale, t
from app.application.interfaces.llm_gateway import LLMGateway
from app.application.interfaces.vector_store_gateway import VectorStoreGateway
from app.application.interfaces.reranker_gateway import RerankerGateway
from app.application.interfaces.database_gateway import DatabaseGateway
from app.agents.graph import compiled_graph

logger = logging.getLogger(__name__)

class ClarifyUseCase:
    """Caso de uso para responder a esclarecimentos e retomar a execução do grafo RAG."""

    def __init__(
        self,
        llm: LLMGateway,
        vector_store: VectorStoreGateway,
        reranker: RerankerGateway,
        database: DatabaseGateway
    ) -> None:
        self.llm = llm
        self.vector_store = vector_store
        self.reranker = reranker
        self.database = database

    async def execute(
        self,
        conversation_id: str,
        user_response: str,
        user_id: str,
        locale: SupportedLocale = "pt",
        citation_format: str | None = None,
    ) -> AsyncGenerator[dict[str, Any], None]:
        """Atualiza o estado do checkpoint e retoma a execução do grafo em tempo real."""
        
        # 1. Salvar a resposta do usuário no banco de mensagens
        await self.database.save_message(
            conversation_id=conversation_id,
            role="user",
            content=user_response
        )

        # 2. Configurar o thread_id para o checkpointer
        config = {
            "configurable": {
                "thread_id": conversation_id,
                "llm": self.llm,
                "vector_store": self.vector_store,
                "reranker": self.reranker,
                "database": self.database
            },
            "recursion_limit": 50
        }

        # 3. Executar o grafo no mesmo thread com o input da clarificação
        initial_state = {
            "user_clarification": user_response,
            "citation_format": citation_format,
        }

        final_state = {}
        try:
            async for event in compiled_graph.astream_events(
                initial_state,
                config=config,
                version="v2"
            ):
                event_type = event.get("event")
                node_name = event.get("metadata", {}).get("langgraph_node")

                # Emitir transição de nós
                if event_type == "on_node_start":
                    node = event.get("name")
                    msg = "Processando..."
                    if node == "orchestrator":
                        msg = "Orquestrador processando a clarificação do usuário..."
                    elif node == "researcher":
                        msg = "Pesquisando com base no novo contexto..."
                    elif node == "writer":
                        msg = "Redigindo resposta final esclarecida..."
                    elif node == "judge":
                        msg = "Judge validando resposta esclarecida..."
                    elif node == "recap":
                        msg = "Sintetizando resposta esclarecida..."

                    yield {
                        "event": "status",
                        "agent": node,
                        "message": msg
                    }

                elif event_type == "on_custom_event" and event.get("name") == "writer_sources":
                    sources = event.get("data", {}).get("citations") or []
                    if sources:
                        yield {
                            "event": "sources",
                            "citations": sources,
                        }

                elif event_type == "on_custom_event" and event.get("name") == "writer_reset":
                    yield {
                        "event": "status",
                        "agent": "writer",
                        "message": "Redigindo resposta final esclarecida...",
                    }

                elif event_type == "on_custom_event" and event.get("name") == "writer_token":
                    text = event.get("data", {}).get("text")
                    if text:
                        yield {
                            "event": "token",
                            "text": text,
                        }

                # Streaming de tokens (fallback legado)
                elif event_type == "on_chat_model_stream" and node_name == "writer":
                    chunk = event.get("data", {}).get("chunk")
                    text = ""
                    if hasattr(chunk, "text"):
                        text = chunk.text
                    elif isinstance(chunk, dict) and "text" in chunk:
                        text = chunk["text"]
                    elif hasattr(chunk, "content"):
                        text = chunk.content
                        
                    if text:
                        yield {
                            "event": "token",
                            "text": text
                        }

                # Obter estado final
                elif event_type == "on_chain_end" and event.get("name") == "LangGraph":
                    final_state = event.get("data", {}).get("output", {})

            # 5. Pós-processamento e persistência
            answer = final_state.get("answer", "")
            citations = final_state.get("citations") or []
            recap = final_state.get("recap", "")
            next_step = final_state.get("next_step")
            chamber_warning = final_state.get("chamber_warning")
            if chamber_warning and answer:
                answer = f"{answer}\n\n{chamber_warning}"

            is_hil = next_step == "ask_user" or answer.startswith("PAUSE_HIL:")
            suggested_followups = final_state.get("suggested_followups") or []

            if not is_hil:
                # Salvar mensagem com o resumo (recap) formatado em blockquote
                db_content = answer
                if recap:
                    db_content = f"{answer}\n\n> {recap}"
                msg_id = await self.database.save_message(
                    conversation_id=conversation_id,
                    role="assistant",
                    content=db_content,
                    route=final_state.get("next_step", "RAG_CLARIFIED"),
                    token_count=len(db_content.split()),
                    suggested_followups=suggested_followups,
                )

                # Salvar citações
                if citations:
                    await self.database.save_citations(msg_id, citations)

                # Incrementar cotas
                await self.database.increment_user_question_count(user_id)
            else:
                clean_question = answer.replace("PAUSE_HIL: ", "")
                await self.database.save_message(
                    conversation_id=conversation_id,
                    role="assistant",
                    content=clean_question,
                    route="ASK_USER"
                )

            # Emitir resultado final (removendo prefixo interno PAUSE_HIL se houver)
            clean_answer = answer.replace("PAUSE_HIL: ", "") if is_hil else answer
            serialized_citations = []
            for idx, cit in enumerate(citations):
                cit_dict = dict(cit) if isinstance(cit, dict) else cit.model_dump()
                if "pdf_name" not in cit_dict and "book_name" in cit_dict:
                    cit_dict["pdf_name"] = cit_dict["book_name"]
                cit_dict.setdefault("sort_order", idx)
                serialized_citations.append(cit_dict)
            yield {
                "event": "final",
                "answer": clean_answer,
                "citations": serialized_citations,
                "recap": recap,
                "suggested_followups": suggested_followups,
                "conversation_id": conversation_id,
                "is_hil": is_hil
            }

        except Exception as e:
            logger.error(f"Erro ao retomar grafo na clarificação: {e}", exc_info=True)
            yield {
                "event": "error",
                "code": "INTERNAL_ERROR",
                "message": t("clarify_error", locale),
            }
