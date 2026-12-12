from typing import Literal

SupportedLocale = Literal["pt", "es", "en"]
SUPPORTED_LOCALES: tuple[SupportedLocale, ...] = ("pt", "es", "en")

DEFAULT_CONVERSATION_TITLES: frozenset[str] = frozenset(
    {
        "Nova conversa",
        "Nueva conversación",
        "New conversation",
    }
)


def normalize_locale(raw: str | None) -> SupportedLocale | None:
    """Normalize a single language tag (e.g. 'pt-BR', 'es_MX', 'en') to pt/es/en."""
    if not raw:
        return None
    cleaned = raw.strip().lower().replace("_", "-")
    if not cleaned:
        return None
    primary = cleaned.split("-")[0]
    if primary == "pt":
        return "pt"
    if primary == "es":
        return "es"
    return "en"


def parse_accept_language(header_value: str | None) -> SupportedLocale | None:
    """Parse HTTP Accept-Language header honoring quality weights (q=)."""
    if not header_value or not header_value.strip():
        return None

    candidates: list[tuple[float, int, str]] = []
    for idx, part in enumerate(header_value.split(",")):
        token = part.strip()
        if not token:
            continue
        segments = [s.strip() for s in token.split(";")]
        lang = segments[0]
        if not lang or lang == "*":
            continue
        q = 1.0
        for seg in segments[1:]:
            if seg.lower().startswith("q="):
                try:
                    q = float(seg[2:])
                except ValueError:
                    q = 0.0
        candidates.append((q, -idx, lang))

    if not candidates:
        return None

    candidates.sort(reverse=True)
    for _, _, lang in candidates:
        primary = lang.strip().lower().replace("_", "-").split("-")[0]
        if primary == "pt":
            return "pt"
        if primary == "es":
            return "es"
        if primary == "en":
            return "en"

    # Non-pt, non-es language (e.g. fr-FR, de-DE, ja-JP) defaults to English
    return "en"


def resolve_locale(
    preferred_locale: str | None = None,
    accept_language: str | None = None,
    default_when_unspecified: SupportedLocale = "pt",
) -> SupportedLocale:
    """Resolve effective locale: explicit user preference > Accept-Language > fallback."""
    if preferred_locale:
        normalized = normalize_locale(preferred_locale)
        if normalized:
            return normalized
    from_header = parse_accept_language(accept_language)
    if from_header:
        return from_header
    return default_when_unspecified


MESSAGES: dict[str, dict[SupportedLocale, str]] = {
    "quota_exceeded_free": {
        "pt": "Você atingiu o limite de {limit} perguntas do plano Gratuito. Faça o upgrade para continuar explorando o conhecimento gnóstico livremente.",
        "es": "Has alcanzado el límite de {limit} preguntas del plan Gratuito. Mejora tu plan para seguir explorando el conocimiento gnóstico libremente.",
        "en": "You have reached the {limit}-question limit on the Free plan. Upgrade to keep exploring gnostic wisdom freely.",
    },
    "quota_exceeded_paid": {
        "pt": "Você atingiu o limite de {limit} mensagens mensais do plano {plan}.",
        "es": "Has alcanzado el límite de {limit} mensajes mensuales del plan {plan}.",
        "en": "You have reached the {limit} monthly messages limit for the {plan} plan.",
    },
    "ai_overloaded": {
        "pt": "Os servidores de inteligência artificial estão com alta demanda temporária. Por favor, tente enviar sua pergunta novamente em alguns instantes.",
        "es": "Los servidores de inteligencia artificial presentan alta demanda temporal. Por favor, intenta enviar tu pregunta nuevamente en unos instantes.",
        "en": "Our AI servers are experiencing temporary high demand. Please try sending your question again in a few moments.",
    },
    "rag_error": {
        "pt": "Não foi possível concluir a resposta: {error}",
        "es": "No fue posible completar la respuesta: {error}",
        "en": "Could not complete the response: {error}",
    },
    "internal_error": {
        "pt": "Ocorreu um erro interno ao processar sua pergunta.",
        "es": "Ocurrió un error interno al procesar tu pregunta.",
        "en": "An internal error occurred while processing your question.",
    },
    "clarify_error": {
        "pt": "Ocorreu um erro ao retomar o processamento da clarificação.",
        "es": "Ocurrió un error al reanudar el procesamiento de la aclaración.",
        "en": "An error occurred while resuming clarification processing.",
    },
    "rate_limit": {
        "pt": "Muitas requisições. Por favor, aguarde um momento antes de enviar a próxima pergunta.",
        "es": "Demasiadas solicitudes. Por favor, espera un momento antes de enviar la siguiente pregunta.",
        "en": "Too many requests. Please wait a moment before sending your next question.",
    },
    "second_chamber_granted": {
        "pt": "Acesso concedido.",
        "es": "Acceso concedido.",
        "en": "Access granted.",
    },
    "second_chamber_invalid": {
        "pt": "Passe incorreto. Tente novamente.",
        "es": "Pase incorrecto. Inténtalo de nuevo.",
        "en": "Incorrect passcode. Please try again.",
    },
    "account_deleted": {
        "pt": "Conta e dados excluídos com sucesso.",
        "es": "Cuenta y datos eliminados con éxito.",
        "en": "Account and data deleted successfully.",
    },
    "fallback_direct_answer": {
        "pt": "Como posso te ajudar hoje?",
        "es": "¿Cómo puedo ayudarte hoy?",
        "en": "How can I help you today?",
    },
    "fallback_clarification": {
        "pt": "Poderia esclarecer melhor a sua pergunta?",
        "es": "¿Podrías aclarar mejor tu pregunta?",
        "en": "Could you please clarify your question?",
    },
    "chamber_warning_books": {
        "pt": "obras da Segunda Câmara (ex: *{items}*)",
        "es": "obras de la Segunda Cámara (ej.: *{items}*)",
        "en": "Second Chamber works (e.g., *{items}*)",
    },
    "chamber_warning_authors": {
        "pt": "autores restritos à Segunda Câmara (ex: *{items}*)",
        "es": "autores restringidos a la Segunda Cámara (ej.: *{items}*)",
        "en": "authors restricted to the Second Chamber (e.g., *{items}*)",
    },
    "chamber_warning_conjunction": {
        "pt": " e ",
        "es": " y ",
        "en": " and ",
    },
    "chamber_warning_body": {
        "pt": (
            "⚠️ **Nota de Acesso à Câmara**: Identificamos que a sua pergunta faz referência a {details}. "
            "Como a sua conta atual possui acesso apenas à **Primeira Câmara (Público)**, buscamos as informações e "
            "correspondências disponíveis nas obras públicas da Primeira Câmara. Caso queira acessar o conteúdo restrito da Segunda Câmara, "
            "verifique com a administração a liberação correspondente."
        ),
        "es": (
            "⚠️ **Nota de Acceso a la Cámara**: Identificamos que tu pregunta hace referencia a {details}. "
            "Como tu cuenta actual tiene acceso solo a la **Primera Cámara (Público)**, buscamos la información y "
            "correspondencias disponibles en las obras públicas de la Primera Cámara. Si deseas acceder al contenido restringido de la Segunda Cámara, "
            "solicita la habilitación correspondiente desde tu perfil."
        ),
        "en": (
            "⚠️ **Chamber Access Note**: We noticed your question references {details}. "
            "Since your account currently has access only to the **First Chamber (Public)**, we searched the available "
            "information and correspondences in public First Chamber works. If you wish to access restricted Second Chamber content, "
            "unlock Second Chamber access from your profile."
        ),
    },
}


def t(key: str, locale: SupportedLocale = "pt", **kwargs: object) -> str:
    """Return a localized backend string formatted with optional kwargs."""
    translations = MESSAGES.get(key)
    if not translations:
        return key
    template = translations.get(locale) or translations.get("en") or translations["pt"]
    return template.format(**kwargs) if kwargs else template
