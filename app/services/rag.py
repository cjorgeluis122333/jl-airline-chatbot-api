"""Búsqueda de fragmentos por similitud (`PLAN_EMBEDDINGS.md`, sección 8)."""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models import Document, DocumentChunk
from app.services.embeddings import Embedder, get_embedder

NEIGHBOR_RESULTS = 3  # resultados (los mejores) a los que se añaden fragmentos vecinos
DUPLICATE_OVERLAP = 0.85


@dataclass(frozen=True)
class SearchResult:
    document_id: int
    chunk_index: int
    path: str
    title: str
    source_url: str
    section_path: str
    content: str
    token_count: int
    similarity: float
    is_neighbor: bool = False


def _words(text: str) -> frozenset[str]:
    return frozenset(re.findall(r"\w+", text.lower()))


def deduplicate(results: Sequence[SearchResult]) -> list[SearchResult]:
    """Quita contenidos casi idénticos; se queda el primero (el de mayor similitud).

    Dos fragmentos que solo cambian una cifra o un país no son duplicados: por eso se
    exige además que tengan los mismos números.
    """
    kept: list[tuple[frozenset[str], SearchResult]] = []
    for result in results:
        words = _words(result.content)
        numbers = {word for word in words if word.isdigit()}
        duplicate = any(
            words
            and len(words & other) / len(words | other) >= DUPLICATE_OVERLAP
            and numbers == {word for word in other if word.isdigit()}
            for other, _ in kept
        )
        if not duplicate:
            kept.append((words, result))
    return [result for _, result in kept]


def _result(
    chunk: DocumentChunk,
    document: Document,
    similarity: float,
    is_neighbor: bool = False,
) -> SearchResult:
    return SearchResult(
        document_id=chunk.document_id,
        chunk_index=chunk.chunk_index,
        path=document.path,
        title=document.title,
        source_url=document.source_url,
        section_path=chunk.section_path,
        content=chunk.content,
        token_count=chunk.token_count,
        similarity=similarity,
        is_neighbor=is_neighbor,
    )


async def _neighbors(session: AsyncSession, result: SearchResult) -> list[SearchResult]:
    rows = await session.execute(
        select(DocumentChunk, Document)
        .join(Document)
        .where(
            DocumentChunk.document_id == result.document_id,
            DocumentChunk.chunk_index.in_(
                [result.chunk_index - 1, result.chunk_index + 1]
            ),
            DocumentChunk.section_path == result.section_path,
        )
        .order_by(DocumentChunk.chunk_index)
    )
    return [
        _result(chunk, document, result.similarity, True) for chunk, document in rows
    ]


async def search(
    session: AsyncSession,
    question: str,
    k: int = 5,
    category: str | None = None,
    *,
    min_similarity: float | None = None,
    max_tokens: int | None = None,
    neighbors: bool = True,
    embedder: Embedder | None = None,
) -> list[SearchResult]:
    """Los `k` fragmentos más parecidos a la pregunta, cada uno seguido de sus vecinos.

    Lista vacía significa que no hay dato. Con el respaldo Gemma, usar `k=3` y `max_tokens`.
    """
    embedder = embedder or get_embedder()
    if min_similarity is None:
        min_similarity = get_settings().rag_min_similarity

    vector = await embedder.embed_query(question)
    distance = DocumentChunk.embedding.cosine_distance(vector)
    query = (
        select(DocumentChunk, Document, distance)
        .join(Document)
        .where(DocumentChunk.embedding_model == embedder.model)
        .order_by(distance)
        .limit(k * 3)  # margen para los duplicados
    )
    if category:
        query = query.where(Document.category == category)
    rows = await session.execute(query)
    candidates = [
        _result(chunk, document, 1 - value) for chunk, document, value in rows
    ]
    # El umbral decide si hay dato (mira solo el mejor); no recorta los demás resultados.
    if not candidates or candidates[0].similarity < min_similarity:
        return []
    best = deduplicate(candidates)[:k]

    # Primero los resultados y después los vecinos, para que el límite de tokens recorte vecinos.
    seen = {(r.document_id, r.chunk_index) for r in best}
    extra: dict[tuple[int, int], list[SearchResult]] = {}
    if neighbors:
        for result in best[:NEIGHBOR_RESULTS]:
            for neighbor in await _neighbors(session, result):
                key = (neighbor.document_id, neighbor.chunk_index)
                if key not in seen:
                    seen.add(key)
                    extra.setdefault(
                        (result.document_id, result.chunk_index), []
                    ).append(neighbor)

    return _within_budget(best, extra, max_tokens)


def _within_budget(
    best: list[SearchResult],
    extra: dict[tuple[int, int], list[SearchResult]],
    max_tokens: int | None,
) -> list[SearchResult]:
    selected: set[SearchResult] = set()
    used = 0
    for item in [*best, *(n for group in extra.values() for n in group)]:
        if max_tokens is None or not selected or used + item.token_count <= max_tokens:
            selected.add(item)
            used += item.token_count

    ordered: list[SearchResult] = []
    for result in best:
        group = [result, *extra.get((result.document_id, result.chunk_index), [])]
        ordered.extend(
            sorted((r for r in group if r in selected), key=lambda r: r.chunk_index)
        )
    return ordered
