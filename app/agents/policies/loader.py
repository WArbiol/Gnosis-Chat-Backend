from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re
from typing import Literal, get_args
import unicodedata

PolicyTag = Literal["sexualidade_identidade"]
VALID_POLICY_TAGS: frozenset[str] = frozenset(get_args(PolicyTag))

_POLICIES_DIR = Path(__file__).resolve().parent


@dataclass(frozen=True)
class PolicySpec:
    tag: PolicyTag
    filename: str
    critique_description: str
    keyword_patterns: tuple[re.Pattern[str], ...]


POLICY_CATALOG: dict[PolicyTag, PolicySpec] = {
    "sexualidade_identidade": PolicySpec(
        tag="sexualidade_identidade",
        filename="sexualidade_identidade.md",
        critique_description=(
            "Ative SOMENTE quando a pergunta do usuário OU algum trecho recuperado das obras "
            "tratar EXPLICITAMENTE de orientação sexual (homossexualidade, lesbianismo, pessoas LGBTQIA+) "
            "ou dos termos 'Esfera de Lilith' / 'Infrassexo' / 'Infrassexualidade'. "
            "NUNCA ative para temas gerais de ego, essência, personalidade, identidade espiritual ou sexualidade genérica."
        ),
        keyword_patterns=(
            re.compile(r"\bhomossexua\w*"),
            re.compile(r"\bhomosexua\w*"),
            re.compile(r"\blesbian\w*"),
            re.compile(r"\blesbic\w*"),
            re.compile(r"\blgbt\w*"),
            re.compile(r"\bgays?\b"),
            re.compile(r"\besfera\s+de\s+lilith\b"),
            re.compile(r"\binfrassex\w*"),
            re.compile(r"\binfrasex\w*"),
            re.compile(r"\borientacao\s+sexual\b"),
            re.compile(r"\borientacion\s+sexual\b"),
            re.compile(r"\bsexual\s+orientation\b"),
            re.compile(r"\bcura\s+gay\b"),
        ),
    ),
}


def _normalize_text(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch)).lower()


@lru_cache(maxsize=32)
def load_policy_content(tag: PolicyTag) -> str:
    """Loads a policy markdown file once and caches it in memory."""
    spec = POLICY_CATALOG[tag]
    return (_POLICIES_DIR / spec.filename).read_text(encoding="utf-8").strip()


def build_critique_policy_catalog() -> str:
    """Builds the compact policy index appended to the Critique system instruction."""
    lines = [
        "DETECÇÃO DE POLÍTICAS EDITORIAIS (policy_tags):",
        "Por padrão (na grande maioria das perguntas), retorne lista vazia [].",
        "Analise a pergunta do usuário E os trechos recuperados das obras e SÓ inclua uma tag se houver menção explícita e inequívoca ao critério abaixo:",
    ]
    for spec in POLICY_CATALOG.values():
        lines.append(f"- '{spec.tag}': {spec.critique_description}")
    return "\n".join(lines)


def detect_keyword_policy_tags(query: str, chunks: list[str]) -> list[PolicyTag]:
    """Deterministic safety-net detector over normalized query and retrieved chunks."""
    combined = _normalize_text("\n".join([query, *chunks]))
    matched: list[PolicyTag] = []
    for tag, spec in POLICY_CATALOG.items():
        if any(pattern.search(combined) for pattern in spec.keyword_patterns):
            matched.append(tag)
    return matched


def merge_policy_tags(*tag_groups: list[str] | None) -> list[PolicyTag]:
    """Deduplicates and validates policy tags while preserving catalog/input order."""
    merged: list[PolicyTag] = []
    seen: set[str] = set()
    for group in tag_groups:
        if not group:
            continue
        for tag in group:
            if tag in VALID_POLICY_TAGS and tag not in seen:
                seen.add(tag)
                merged.append(tag)  # type: ignore[arg-type]
    return merged


def render_active_policies(tags: list[str] | None) -> str:
    """Renders active policy markdown documents for injection into the Writer prompt."""
    valid_tags = merge_policy_tags(tags)
    if not valid_tags:
        return ""

    sections = [load_policy_content(tag) for tag in valid_tags]
    joined = "\n\n---\n\n".join(sections)
    return (
        "ACTIVE EDITORIAL POLICIES (MANDATORY — APPLY TO MAIN ANSWER, '---RECAP---', AND '---SUGESTOES---'):\n\n"
        f"{joined}"
    )
