"""Carga incremental de documentos en la base (`PLAN_EMBEDDINGS.md`, sección 7)."""

from collections.abc import Callable

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import ROOT_DIR
from app.models import Document, DocumentChunk
from app.services.chunking import ParsedDocument
from app.services.embeddings import Embedder

KNOWLEDGE_DIR = ROOT_DIR / "knowledge" / "static"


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
    emit: Callable[[str], None] = print,
) -> int:
    """Carga todos los documentos y borra los que ya no existen. Devuelve los vectores generados."""
    generated = 0
    for parsed in documents:
        count = await ingest_document(sessions, embedder, parsed)
        if count is None:
            emit(f"  sin cambios   {parsed.path}")
        else:
            generated += count
            emit(
                f"  actualizado   {parsed.path} ({len(parsed.chunks)} fragmentos, {count} vectores)"
            )

    async with sessions() as session, session.begin():
        removed = await session.scalars(
            delete(Document)
            .where(Document.path.not_in([d.path for d in documents]))
            .returning(Document.path)
        )
        for path in removed:
            emit(f"  borrado       {path}")
    return generated
