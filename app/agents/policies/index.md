# Editorial Policy Wiki Index

This directory is the single source of truth for on-demand editorial policies in the Ask Gnosis RAG pipeline.
Policies are loaded **only** when activated by `critique` (semantic classification + deterministic keyword safety net) and injected into `writer` before streaming begins, keeping normal queries completely free of extra prompt context.

## Active Policies

| Tag | File | Trigger Scope |
| --- | --- | --- |
| `sexualidade_identidade` | `sexualidade_identidade.md` | Questions or retrieved book chunks addressing sexual orientation (e.g., homosexuality, lesbianism, LGBTQIA+) or doctrinal terms commonly linked to those passages (e.g., *Esfera de Lilith*, *Infrassexo*). |

## How to Add a New Policy

1. Create a focused `<tag>.md` file in this directory with clear, concise editorial guidelines.
2. Register the tag in `PolicyTag` and `POLICY_CATALOG` inside `loader.py` (with its file name, short classifier description for `critique`, and optional deterministic keywords).
3. Add the tag to the table above in `index.md`.
4. Add unit tests in `tests/test_policy_wiki.py` verifying activation and non-interference on unrelated queries.
