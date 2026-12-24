import asyncio
import logging
from typing import AsyncGenerator, Any
from app.core.i18n import SupportedLocale, resolve_locale, t
from app.domain.exceptions import QuotaExceededException
from app.schemas.user import UserProfile, PlanEnum, PlanLimits
from app.schemas.chat import UIFilters
from app.application.interfaces.llm_gateway import LLMGateway
from app.application.interfaces.vector_store_gateway import VectorStoreGateway
from app.application.interfaces.reranker_gateway import RerankerGateway
from app.application.interfaces.database_gateway import DatabaseGateway
from app.agents.graph import compiled_graph
from app.agents.nodes.writer import strip_inline_citations

logger = logging.getLogger(__name__)

class AskRagUseCase:
    """Caso de uso de negócio para processar perguntas através do RAG agêntico."""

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
        query: str,
        user_id: str,
        ui_filters: UIFilters,
        user_profile: UserProfile,
        conversation_id: str | None = None,
        locale: SupportedLocale | None = None,
        citation_format: str | None = None,
    ) -> AsyncGenerator[dict[str, Any], None]:
        """Executa o RAG agêntico em streaming, emitindo eventos parciais e persistindo dados."""
        effective_locale = locale or resolve_locale(
            preferred_locale=user_profile.preferred_locale if user_profile else None
        )

        # Validação de cotas baseada no question_count incrementado (perguntas bem sucedidas)
        limit = PlanLimits.get_question_limit(user_profile.plan)
        if user_profile.question_count >= limit:
            if user_profile.plan == PlanEnum.FREE:
                raise QuotaExceededException(
                    t("quota_exceeded_free", effective_locale, limit=limit),
                    code="LIMIT_EXCEEDED"
                )
            else:
                raise QuotaExceededException(
                    t(
                        "quota_exceeded_paid",
                        effective_locale,
                        limit=limit,
                        plan=user_profile.plan.value.upper(),
                    ),
                    code="LIMIT_EXCEEDED"
                )

        # 2. Criar ou validar ID da conversa
        if not conversation_id:
            # Criamos uma nova conversa mock que o usuário verá no Flutter
            # Para o MVP do RAG, o backend apenas gera o ID se não vier nada
            import uuid
            conversation_id = str(uuid.uuid4())
            # Idealmente salvamos no banco de conversas
            # Mas como o Flutter faz o CRUD pelo Supabase SDK diretamente, 
            # garantimos que temos um ID válido para persistir mensagens
        
        # 3. Salvar a pergunta do usuário no banco de forma otimista
        await self.database.save_message(
            conversation_id=conversation_id,
            role="user",
            content=query
        )

        # 4. Configurar estado inicial do grafo, recuperando o histórico prévio (sem duplicar a pergunta atual)
        recent_messages = await self.database.get_recent_messages(conversation_id, limit=6) if conversation_id else []
        if recent_messages and recent_messages[-1].get("role") == "user" and recent_messages[-1].get("content") == query:
            recent_messages = recent_messages[:-1]

        # Strip prior turn [[cite:N]] markers so stale source indices never confuse Turn 2+ Writer/Orchestrator
        sanitized_history = [
            {
                **msg,
                "content": strip_inline_citations(msg.get("content", ""))
                if msg.get("role") == "assistant"
                else msg.get("content", ""),
            }
            for msg in recent_messages
        ]

        user_state = user_profile.model_dump() if user_profile else {}
        user_state["preferred_locale"] = effective_locale

        initial_state = {
            "query": query,
            "user": user_state,
            "ui_filters": ui_filters.model_dump() if ui_filters else {},
            "conversation_history": sanitized_history,
            "citation_format": citation_format,
            "session_counters": {
                "researcher_calls": 0,
                "critique_loops": 0,
                "judge_loops": 0,
                "ask_user_calls": 0
            },
            # Limpar chaves da rodada anterior para evitar reuso indevido do checkpoint
            "next_step": None,
            "response_language": None,
            "sub_queries": [],
            "orchestrator_checklist": {},
            "research_results": [],
            "metadata_filters": {},
            "critique_verdict": None,
            "critique_feedback": None,
            "policy_tags": [],
            "answer": "",
            "citations": [],
            "judge_verdict": None,
            "judge_feedback": None,
            "recap": "",
            "chamber_warning": None,
            "direct_answer": None,
            "clarification_question": None,
            "user_clarification": None
        }

        # Configurações de runtime injetando gateways via Clean Architecture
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

        # 5. Executar o grafo em streaming de eventos
        final_state = {}
        
        STATUS_MESSAGES = {
            "orchestrator": "Compreendendo o propósito e o escopo...",
            "researcher": "Pesquisando os ensinamentos no acervo da Gnosis...",
            "critique": "Avaliando a relevância dos trechos encontrados...",
            "writer": "Redigindo resposta clara e fundamentada...",
            "judge": "Verificando a exatidão e fidelidade das citações...",
            "recap": "Sintetizando a jornada de aprendizado...",
            "direct_response": "Elaborando resposta direta...",
            "ask_user": "Aguardando seus esclarecimentos..."
        }
        
        queue = asyncio.Queue()

        async def run_graph_and_save():
            final_state = {}
            try:
                async for event in compiled_graph.astream_events(
                    initial_state,
                    config=config,
                    version="v2"
                ):
                    await queue.put({"type": "event", "data": event})
                    if event.get("event") == "on_chain_end" and event.get("name") == "LangGraph":
                        final_state = event.get("data", {}).get("output", {})

                # 6. Processamento pós-grafo (Persistir Resposta e Citações)
                answer = final_state.get("answer", "")
                citations = final_state.get("citations") or []
                recap = final_state.get("recap", "")
                next_step = final_state.get("next_step")

                # Se houver aviso de câmara restrita, anexar ao final da resposta
                chamber_warning = final_state.get("chamber_warning")
                if chamber_warning and answer:
                    answer = f"{answer}\n\n{chamber_warning}"

                # Tratar caso de Human-in-the-Loop
                is_hil = next_step == "ask_user" or answer.startswith("PAUSE_HIL:")
                suggested_followups = final_state.get("suggested_followups") or []

                # Se não for HIL, persistir e descontar cota
                if not is_hil:
                    db_content = answer
                    if recap:
                        db_content = f"{answer}\n\n> {recap}"
                    msg_id = await self.database.save_message(
                        conversation_id=conversation_id,
                        role="assistant",
                        content=db_content,
                        route=final_state.get("next_step", "RAG"),
                        token_count=len(db_content.split()),
                        suggested_followups=suggested_followups
                    )
                    
                    if citations:
                        await self.database.save_citations(msg_id, citations)

                    await self.database.increment_user_question_count(
                        user_id,
                        current_count=user_profile.question_count
                    )
                else:
                    clean_question = answer.replace("PAUSE_HIL: ", "")
                    await self.database.save_message(
                        conversation_id=conversation_id,
                        role="assistant",
                        content=clean_question,
                        route="ASK_USER"
                    )

                clean_answer = answer.replace("PAUSE_HIL: ", "") if is_hil else answer
                serialized_citations = []
                for idx, cit in enumerate(citations):
                    cit_dict = dict(cit) if isinstance(cit, dict) else cit.model_dump()
                    if "pdf_name" not in cit_dict and "book_name" in cit_dict:
                        cit_dict["pdf_name"] = cit_dict["book_name"]
                    cit_dict.setdefault("sort_order", idx)
                    serialized_citations.append(cit_dict)
                final_payload = {
                    "event": "final",
                    "answer": clean_answer,
                    "citations": serialized_citations,
                    "recap": recap,
                    "suggested_followups": suggested_followups,
                    "conversation_id": conversation_id,
                    "is_hil": is_hil
                }
                await queue.put({"type": "final_payload", "data": final_payload})
                
            except Exception as e:
                if "23503" in str(e) and "messages_conversation_id_fkey" in str(e):
                    logger.info(
                        f"Conversa {conversation_id} foi removida antes do salvamento final; ignorando persistência."
                    )
                else:
                    logger.error(f"Erro na execução do RAG agêntico em background: {e}", exc_info=True)
                    await queue.put({"type": "error", "error": str(e)})
            finally:
                await queue.put({"type": "done"})

        # Start the background task
        bg_task = asyncio.create_task(run_graph_and_save())
        last_emitted_node = "orchestrator"

        # Immediately yield initial status to establish SSE headers and provide instant feedback
        yield {
            "event": "status",
            "agent": "orchestrator",
            "message": STATUS_MESSAGES["orchestrator"]
        }

        tokens_emitted = 0
        try:
            while True:
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=5.0)
                except asyncio.TimeoutError:
                    if bg_task.done():
                        break
                    if last_emitted_node == "writer" and tokens_emitted == 0:
                        yield {
                            "event": "status",
                            "agent": "writer_slow",
                            "message": "Consultando obras e redigindo com rigor..."
                        }
                    else:
                        yield {
                            "event": "ping",
                            "message": "keepalive"
                        }
                    continue

                if msg["type"] == "done":
                    break
                elif msg["type"] == "error":
                    raw_err = str(msg["error"])
                    is_overloaded = any(
                        k in raw_err.lower()
                        for k in ["timeout", "overloaded", "unavailable", "503", "429", "spikes"]
                    )
                    if is_overloaded:
                        user_msg = t("ai_overloaded", effective_locale)
                        err_code = "AI_OVERLOADED"
                    else:
                        user_msg = t("rag_error", effective_locale, error=raw_err)
                        err_code = "INTERNAL_ERROR"
                    yield {
                        "event": "error",
                        "code": err_code,
                        "message": user_msg
                    }
                    break
                elif msg["type"] == "final_payload":
                    yield msg["data"]
                elif msg["type"] == "event":
                    event = msg["data"]
                    event_type = event.get("event")
                    node_name = event.get("metadata", {}).get("langgraph_node")
                    current_node = node_name if node_name in STATUS_MESSAGES else event.get("name")
                    if event_type in ("on_chain_start", "on_node_start") and current_node in STATUS_MESSAGES and current_node != last_emitted_node:
                        last_emitted_node = current_node
                        yield {
                            "event": "status",
                            "agent": current_node,
                            "message": STATUS_MESSAGES[current_node]
                        }

                    elif event_type == "on_custom_event" and event.get("name") == "writer_sources":
                        sources = event.get("data", {}).get("citations") or []
                        if sources:
                            yield {
                                "event": "sources",
                                "citations": sources,
                            }

                    elif event_type == "on_custom_event" and event.get("name") == "writer_reset":
                        tokens_emitted = 0
                        last_emitted_node = "writer"
                        yield {
                            "event": "status",
                            "agent": "writer",
                            "message": STATUS_MESSAGES["writer"]
                        }

                    elif event_type == "on_custom_event" and event.get("name") == "writer_token":
                        text = event.get("data", {}).get("text")
                        if text:
                            tokens_emitted += 1
                            yield {
                                "event": "token",
                                "text": text
                            }
        except asyncio.CancelledError:
            logger.info("Cliente desconectou durante o streaming. A tarefa de background continuará executando.")
            # Do NOT cancel bg_task so it finishes saving to DB!
            return
        except Exception as e:
            logger.error(f"Erro no streaming loop: {e}", exc_info=True)
            yield {
                "event": "error",
                "code": "INTERNAL_ERROR",
                "message": t("internal_error", effective_locale)
            }
