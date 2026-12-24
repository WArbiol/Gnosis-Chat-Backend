"""Regenerate chunk JSONs with accurate start-page numbers and update Qdrant payloads in-place.

Usage:
  1. Regenerate local chunks from data/raw/*_yolox.json:
     python scripts/fix_chunk_pages.py --regenerate-chunks

  2. Dry-run Qdrant payload update (no writes):
     python scripts/fix_chunk_pages.py --update-qdrant --dry-run

  3. Apply Qdrant payload update in-place:
     python scripts/fix_chunk_pages.py --update-qdrant
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

from dotenv import load_dotenv
from qdrant_client import QdrantClient
from qdrant_client.models import SetPayload, SetPayloadOperation

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
PDFS_DIR = DATA_DIR / "pdfs"
RAW_DIR = DATA_DIR / "raw"
CHUNKS_DIR = DATA_DIR / "chunks"
COLLECTION_NAME = "gnosis_books"

sys.path.insert(0, str(Path(__file__).resolve().parent))

HEADER_PAGE_RE = re.compile(r"^(\[Obra: [^\n]*? \| Pág: )\d+(\]\n)")


def split_header_and_body(text: str) -> tuple[str, str]:
    if "\n" in text and text.startswith("[Obra: "):
        header, body = text.split("\n", 1)
        return header + "\n", body
    return "", text


def body_key(pdf_name: str, body: str) -> str:
    h = hashlib.sha256(body.strip().encode("utf-8")).hexdigest()
    return f"{pdf_name}::{h}"


def regenerate_chunks(dry_run: bool = False) -> dict[str, int]:
    from process_pdfs import build_chunks_from_elements

    pdfs_by_stem = {p.stem: p for p in PDFS_DIR.rglob("*.pdf")}
    raw_files = sorted(RAW_DIR.glob("*_yolox.json"))

    stats = {
        "books": len(raw_files),
        "total_chunks": 0,
        "changed_chunks": 0,
        "count_mismatches": 0,
        "body_mismatches": 0,
    }

    for rf in raw_files:
        stem = rf.name.replace("_yolox.json", "")
        cf = CHUNKS_DIR / f"{stem}_chunks.json"
        pdf_path = pdfs_by_stem.get(stem)

        old_chunks = json.loads(cf.read_text(encoding="utf-8"))
        raw_els = json.loads(rf.read_text(encoding="utf-8"))

        pdf_name = pdf_path.name if pdf_path else old_chunks[0]["metadata"]["pdf_name"]
        file_path_str = str(pdf_path) if pdf_path else ""
        new_chunks = build_chunks_from_elements(
            raw_els,
            pdf_name=pdf_name,
            file_path_str=file_path_str,
        )

        stats["total_chunks"] += len(new_chunks)
        if len(old_chunks) != len(new_chunks):
            stats["count_mismatches"] += 1
            raise RuntimeError(
                f"Chunk count mismatch for {stem}: old={len(old_chunks)} new={len(new_chunks)}"
            )

        for idx, (oc, nc) in enumerate(zip(old_chunks, new_chunks)):
            _, ob = split_header_and_body(oc["text"])
            _, nb = split_header_and_body(nc["text"])
            if ob != nb:
                stats["body_mismatches"] += 1
                raise RuntimeError(f"Body mismatch for {stem} chunk[{idx}]")
            if oc["metadata"]["page"] != nc["metadata"]["page"]:
                stats["changed_chunks"] += 1

        if not dry_run:
            cf.write_text(json.dumps(new_chunks, ensure_ascii=False, indent=2), encoding="utf-8")

    return stats


def load_chunk_page_index() -> tuple[dict[str, list[dict]], dict[str, list[dict]]]:
    """Build exact (pdf_name + body hash) index and per-pdf fallback list."""
    exact_index: dict[str, list[dict]] = defaultdict(list)
    by_pdf: dict[str, list[dict]] = defaultdict(list)

    for cf in sorted(CHUNKS_DIR.glob("*_chunks.json")):
        chunks = json.loads(cf.read_text(encoding="utf-8"))
        for c in chunks:
            pdf_name = c["metadata"]["pdf_name"]
            _, body = split_header_and_body(c["text"])
            entry = {
                "page": int(c["metadata"]["page"]),
                "char_count": int(c["metadata"]["char_count"]),
                "body": body.strip(),
            }
            exact_index[body_key(pdf_name, body)].append(entry)
            by_pdf[pdf_name].append(entry)

    return exact_index, by_pdf


def resolve_new_page(
    pdf_name: str,
    node_text: str,
    old_page: int,
    exact_index: dict[str, list[dict]],
    by_pdf: dict[str, list[dict]],
) -> tuple[int | None, str]:
    """Match a Qdrant point to its regenerated chunk and return (new_page, match_type)."""
    _, body = split_header_and_body(node_text)
    body_stripped = body.strip()
    if not body_stripped:
        return None, "empty_body"

    candidates = exact_index.get(body_key(pdf_name, body_stripped))
    if candidates:
        if len(candidates) == 1:
            return candidates[0]["page"], "exact"
        # Disambiguate identical bodies by closest page <= old_page
        best = min(candidates, key=lambda c: abs(c["page"] - old_page))
        return best["page"], "exact_multi"

    # Fallback for nodes split by LlamaIndex (body is a substring of a chunk)
    pdf_entries = by_pdf.get(pdf_name, [])
    sub_matches = [e for e in pdf_entries if body_stripped in e["body"]]
    if not sub_matches and len(body_stripped) >= 80:
        prefix = body_stripped[:80]
        sub_matches = [e for e in pdf_entries if prefix in e["body"]]

    if sub_matches:
        best = min(sub_matches, key=lambda c: abs(c["page"] - old_page))
        return best["page"], "substring"

    return None, "unmatched"


def update_qdrant_payloads(dry_run: bool = True, batch_size: int = 200) -> dict[str, int]:
    load_dotenv(BASE_DIR / ".env")
    url = os.getenv("QDRANT_CLOUD_URL")
    api_key = os.getenv("QDRANT_API_KEY")
    if not url or not api_key:
        raise RuntimeError("Missing QDRANT_CLOUD_URL or QDRANT_API_KEY in .env")

    exact_index, by_pdf = load_chunk_page_index()
    client = QdrantClient(url=url, api_key=api_key, timeout=60, check_compatibility=False)

    stats = {
        "scanned": 0,
        "matched_exact": 0,
        "matched_exact_multi": 0,
        "matched_substring": 0,
        "unmatched": 0,
        "needs_update": 0,
        "unchanged": 0,
        "updated": 0,
    }
    unmatched_samples: list[dict] = []
    pending_ops: list[SetPayloadOperation] = []

    def flush_ops() -> None:
        nonlocal pending_ops
        if not pending_ops or dry_run:
            pending_ops = []
            return
        client.batch_update_points(
            collection_name=COLLECTION_NAME,
            update_operations=pending_ops,
            wait=True,
        )
        stats["updated"] += len(pending_ops)
        pending_ops = []

    offset = None
    while True:
        points, next_offset = client.scroll(
            collection_name=COLLECTION_NAME,
            limit=500,
            offset=offset,
            with_payload=True,
            with_vectors=False,
        )
        if not points:
            break

        for pt in points:
            stats["scanned"] += 1
            payload = pt.payload or {}
            pdf_name = payload.get("pdf_name") or ""
            old_page = int(payload.get("page") or 1)
            raw_node_content = payload.get("_node_content")

            node_data = json.loads(raw_node_content) if raw_node_content else None
            node_text = (node_data.get("text") if node_data else None) or payload.get("text") or ""

            new_page, match_type = resolve_new_page(
                pdf_name=pdf_name,
                node_text=node_text,
                old_page=old_page,
                exact_index=exact_index,
                by_pdf=by_pdf,
            )

            if match_type == "exact":
                stats["matched_exact"] += 1
            elif match_type == "exact_multi":
                stats["matched_exact_multi"] += 1
            elif match_type == "substring":
                stats["matched_substring"] += 1
            else:
                stats["unmatched"] += 1
                if len(unmatched_samples) < 10:
                    unmatched_samples.append({
                        "id": str(pt.id),
                        "pdf_name": pdf_name,
                        "old_page": old_page,
                        "preview": node_text[:120],
                    })
                continue

            if new_page == old_page:
                stats["unchanged"] += 1
                continue

            stats["needs_update"] += 1

            new_payload: dict = {"page": new_page}
            if node_data is not None:
                updated_text = HEADER_PAGE_RE.sub(rf"\g<1>{new_page}\g<2>", node_text, count=1)
                new_char_count = len(updated_text)
                node_data["text"] = updated_text
                if isinstance(node_data.get("metadata"), dict):
                    node_data["metadata"]["page"] = new_page
                    if "char_count" in node_data["metadata"]:
                        node_data["metadata"]["char_count"] = new_char_count
                if node_data.get("end_char_idx") is not None and node_data.get("start_char_idx") == 0:
                    node_data["end_char_idx"] = new_char_count
                new_payload["_node_content"] = json.dumps(node_data, ensure_ascii=False)
                if "char_count" in payload:
                    new_payload["char_count"] = new_char_count

            if not dry_run:
                pending_ops.append(
                    SetPayloadOperation(
                        set_payload=SetPayload(
                            payload=new_payload,
                            points=[pt.id],
                        )
                    )
                )
                if len(pending_ops) >= batch_size:
                    flush_ops()

        if next_offset is None:
            break
        offset = next_offset

    flush_ops()

    if unmatched_samples:
        print("Unmatched samples:", json.dumps(unmatched_samples, ensure_ascii=False, indent=2))
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Fix chunk page numbers locally and in Qdrant.")
    parser.add_argument("--regenerate-chunks", action="store_true", help="Regenerate data/chunks/*.json from data/raw/*_yolox.json")
    parser.add_argument("--update-qdrant", action="store_true", help="Update payloads in Qdrant gnosis_books collection")
    parser.add_argument("--dry-run", action="store_true", help="Do not write any changes")
    args = parser.parse_args()

    if not args.regenerate_chunks and not args.update_qdrant:
        parser.error("Specify at least one of --regenerate-chunks or --update-qdrant")

    if args.regenerate_chunks:
        print(f"Running regenerate_chunks (dry_run={args.dry_run})...")
        r_stats = regenerate_chunks(dry_run=args.dry_run)
        print("Regenerate stats:", json.dumps(r_stats, indent=2))

    if args.update_qdrant:
        print(f"Running update_qdrant_payloads (dry_run={args.dry_run})...")
        q_stats = update_qdrant_payloads(dry_run=args.dry_run)
        print("Qdrant stats:", json.dumps(q_stats, indent=2))


if __name__ == "__main__":
    main()
