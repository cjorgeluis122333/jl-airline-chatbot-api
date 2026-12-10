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

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import get_engine, get_sessionmaker
from app.models import Document, DocumentChunk
from app.services.chunking import ParsedDocument, load_documents
from app.services.embeddings import Embedder, get_embedder

KNOWLEDGE_DIR = ROOT_DIR / "knowledge" / "static"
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


async def ingest_document(
    sessions: async_sessionmaker[AsyncSession],
    embedder: Embedder,
    parsed: ParsedDocument,
) -> int | None:
    """Actualiza un documento en una transacción. Devuelve los vectores generados o None."""
    async with sessions() as session, session.begin():
        document = await session.scalar(
            select(Document).where(Document.path == parsed.path)
        )
        stored: dict[str, list[float]] = {}
        stored_hashes: list[str] = []
        if document is not None:
            rows = (
                await session.execute(
                    select(
                        DocumentChunk.content_hash,
                        DocumentChunk.embedding,
                        DocumentChunk.embedding_model,
                    )
                    .where(DocumentChunk.document_id == document.id)
                    .order_by(DocumentChunk.chunk_index)
                )
            ).all()
            stored = {
                r.content_hash: r.embedding
                for r in rows
                if r.embedding_model == embedder.model
            }
            stored_hashes = [
                r.content_hash for r in rows if r.embedding_model == embedder.model
            ]

        # Se comparan también los fragmentos: un cambio en el troceado no altera el .md.
        if (
            document is not None
            and document.content_hash == parsed.content_hash
            and stored_hashes == [chunk.content_hash for chunk in parsed.chunks]
        ):
            return None

        pending = {
            c.content_hash: c for c in parsed.chunks if c.content_hash not in stored
        }
        if pending:
            vectors = await embedder.embed_documents(list(pending.values()))
            stored.update(zip(pending, vectors, strict=True))

        if document is None:
            document = Document(path=parsed.path)
            session.add(document)
        for name in (
            "title",
            "source_url",
            "category",
            "subcategory",
            "language",
            "content_status",
            "reviewed_at",
            "content_hash",
        ):
            setattr(document, name, getattr(parsed, name))
        await session.flush()

        # Borrar y reinsertar: al insertar fragmentos en medio se desplazan los índices.
        await session.execute(
            delete(DocumentChunk).where(DocumentChunk.document_id == document.id)
        )
        session.add_all(
            DocumentChunk(
                document_id=document.id,
                chunk_index=index,
                section_path=chunk.section_path,
                content=chunk.content,
                token_count=chunk.token_count,
                content_hash=chunk.content_hash,
                embedding=stored[chunk.content_hash],
                embedding_model=embedder.model,
            )
            for index, chunk in enumerate(parsed.chunks)
        )
        return len(pending)


async def ingest(
    sessions: async_sessionmaker[AsyncSession],
    embedder: Embedder,
    documents: list[ParsedDocument],
) -> int:
    """Carga todos los documentos y borra los que ya no existen. Devuelve los vectores generados."""
    generated = 0
    for parsed in documents:
        count = await ingest_document(sessions, embedder, parsed)
        if count is None:
            print(f"  sin cambios   {parsed.path}")
        else:
            generated += count
            print(
                f"  actualizado   {parsed.path} ({len(parsed.chunks)} fragmentos, {count} vectores)"
            )

    async with sessions() as session, session.begin():
        removed = await session.scalars(
            delete(Document)
            .where(Document.path.not_in([d.path for d in documents]))
            .returning(Document.path)
        )
        for path in removed:
            print(f"  borrado       {path}")
    return generated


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
