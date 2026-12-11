"""Carga `knowledge/static/` en la base de datos (`PLAN_EMBEDDINGS.md`, sección 7).

Uso:
  uv run python scripts/ingest_documents.py --dry-run   # solo trocea; sin API ni base
  uv run python scripts/ingest_documents.py             # carga incremental
"""

import argparse
import asyncio
import json
import statistics
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR))


from app.core.db import get_engine, get_sessionmaker
from app.services.chunking import ParsedDocument, load_documents
from app.services.embeddings import get_embedder
from app.services.ingest import KNOWLEDGE_DIR, ingest

CHUNKS_FILE = ROOT_DIR / "data" / "chunks.jsonl"


def dry_run(documents: list[ParsedDocument]) -> None:
    CHUNKS_FILE.parent.mkdir(exist_ok=True)
    with CHUNKS_FILE.open("w", encoding="utf-8") as file:
        for document in documents:
            for index, chunk in enumerate(document.chunks):
                record = {
                    "path": document.path,
                    "chunk_index": index,
                    "section_path": chunk.section_path,
                    "token_count": chunk.token_count,
                    "content": chunk.content,
                }
                file.write(json.dumps(record, ensure_ascii=False) + "\n")

    for document in documents:
        print(f"{len(document.chunks):4d}  {document.path}")
    sizes = [chunk.token_count for document in documents for chunk in document.chunks]
    total = sum(sizes)
    print(
        f"\n{len(documents)} documentos, {len(sizes)} fragmentos, ~{total} tokens\n"
        f"Tamaño (tokens): mínimo {min(sizes)}, mediana {statistics.median(sizes):.0f}, "
        f"máximo {max(sizes)}\n"
        f"Detalle en {CHUNKS_FILE}"
    )


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="trocear sin llamar a la API ni a la base",
    )
    args = parser.parse_args()

    documents = load_documents(KNOWLEDGE_DIR)
    if not documents:  # evita borrar toda la base por una ruta equivocada
        raise SystemExit(f"No hay documentos en {KNOWLEDGE_DIR}")
    if args.dry_run:
        dry_run(documents)
        return

    try:
        generated = await ingest(get_sessionmaker(), get_embedder(), documents)
        print(f"Hecho: {generated} vectores generados.")
    finally:
        await get_engine().dispose()


if __name__ == "__main__":
    asyncio.run(main())
