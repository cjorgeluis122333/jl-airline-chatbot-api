"""Limpieza y troceado de los documentos de `knowledge/static/` (los `.md` no se modifican).

Reglas en `PLAN_EMBEDDINGS.md`, sección 4.
"""

import hashlib
import itertools
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

MAX_TOKENS = 500
MIN_TOKENS = 40
SHORT_NOTES_TOKENS = 100
WIDE_TABLE_COLUMNS = 6
ROWS_PER_GROUP = 20

HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
LINK_RE = re.compile(
    r"!?\[((?:\\.|[^\]\\])*)\]\((?:[^()\s]|\([^()\s]*\))*(?:\s+\"[^\"]*\")?\)"
)
LEARN_MORE_RE = re.compile(
    r"^\s*(?:[-*]\s*)?\[\s*learn more\s*\]\([^)]*\)\s*$", re.IGNORECASE
)
# Elemento de lista formado solo por un enlace a airindia.com: es un menú de navegación.
MENU_ITEM_RE = re.compile(
    r"^\s*[-*]\s+\[[^\]]*\]\(https?://[^)\s]*airindia\.com[^)\s]*\)\s*$"
)
SPLIT_VALUE_RE = re.compile(
    r"^\s*(\**\w+\**)\s*<br\s*/?>\s*(\**\w+\**)\s*$", re.IGNORECASE
)
ESCAPE_RE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!|>~])")


def estimate_tokens(text: str) -> int:
    """Estimación sin tokenizador: unos 4 caracteres por token en inglés."""
    return max(1, round(len(text) / 4))


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Chunk:
    title: str
    section_path: str
    content: str

    @property
    def embedding_text(self) -> str:
        """Texto exacto que se envía al modelo (formato de documento de gemini-embedding-2)."""
        path = (
            self.title
            if self.section_path == self.title
            else f"{self.title} > {self.section_path}"
        )
        return f"title: {path} | text: {self.content}"

    @property
    def content_hash(self) -> str:
        return sha256(self.embedding_text)

    @property
    def token_count(self) -> int:
        return estimate_tokens(self.content)


@dataclass
class ParsedDocument:
    path: str
    title: str
    source_url: str
    category: str
    subcategory: str
    language: str
    content_status: str
    reviewed_at: date | None
    content_hash: str
    chunks: list[Chunk]


@dataclass
class _Node:
    heading: str
    level: int
    lines: list[str] = field(default_factory=list)
    children: list["_Node"] = field(default_factory=list)


@dataclass
class _Unit:
    parents: tuple[str, ...]
    names: tuple[str, ...]
    blocks: list[str]
    is_qa: bool

    @property
    def tokens(self) -> int:
        return estimate_tokens("\n\n".join(self.blocks))


# --- limpieza ---------------------------------------------------------------


def clean_inline(text: str) -> str:
    """Quita las URL de los enlaces, deshace escapes y sustituye `<br>`."""
    text = LINK_RE.sub(r"\1", text)
    # "North<br>America" o "USD<br>240" es un solo valor partido en dos líneas, no una lista.
    text = SPLIT_VALUE_RE.sub(r"\1 \2", text)
    text = re.sub(r"\s*<br\s*/?>\s*", ", ", text, flags=re.IGNORECASE)
    text = re.sub(r",\s*,", ",", text)
    return ESCAPE_RE.sub(r"\1", text).strip().strip(",").strip()


def _clean_text_block(block: str) -> str:
    lines = [
        clean_inline(line)
        if not line[:1].isspace()
        else " " * (len(line) - len(line.lstrip())) + clean_inline(line)
        for line in block.split("\n")
    ]
    return "\n".join(line for line in lines if line.strip())


# --- estructura -------------------------------------------------------------


def _split_header(text: str) -> tuple[str, dict[str, str], list[str]]:
    lines = text.replace("\r\n", "\n").split("\n")
    title = ""
    meta: dict[str, str] = {}
    index = 0
    for index, line in enumerate(lines):
        if match := HEADING_RE.match(line):
            if len(match[1]) == 1 and not title:
                title = clean_inline(match[2])
                continue
            break
        if not line.strip():
            continue
        key, separator, value = line.partition(":")
        if not separator or key not in {
            "Source",
            "URL",
            "Category",
            "Subcategory",
            "Language",
            "Last reviewed",
            "Content status",
        }:
            break
        meta[key] = value.strip()
    return title, meta, lines[index:]


def _build_tree(lines: list[str]) -> _Node:
    root = _Node("", 1)
    stack = [root]
    for line in lines:
        if match := HEADING_RE.match(line):
            level = len(match[1])
            node = _Node(clean_inline(match[2]).strip("*").strip(), level)
            while len(stack) > 1 and stack[-1].level >= level:
                stack.pop()
            stack[-1].children.append(node)
            stack.append(node)
        else:
            stack[-1].lines.append(line)
    return root


def _split_blocks(lines: list[str]) -> list[tuple[str, list[str]]]:
    """Divide el cuerpo de una sección en bloques `table`, `item` o `text`."""
    blocks: list[tuple[str, list[str]]] = []
    current: list[str] = []
    kind = "text"

    def flush() -> None:
        nonlocal current, kind
        if current:
            blocks.append((kind, current))
        current, kind = [], "text"

    for line in lines:
        if LEARN_MORE_RE.match(line) or MENU_ITEM_RE.match(line):
            continue
        if not line.strip():
            flush()
        elif line.lstrip().startswith("|"):
            if kind != "table":
                flush()
                kind = "table"
            current.append(line.strip())
        elif LIST_ITEM_RE.match(line):
            if line[:1].isspace() and kind == "item":
                current.append(line)  # sublista: va con su elemento padre
            else:
                flush()
                kind = "item"
                current = [line]
        elif kind == "item" and line[:1].isspace():
            current.append(line)
        else:
            if kind != "text":
                flush()
            current.append(line)
    flush()
    return blocks


# --- tablas -----------------------------------------------------------------


def _cells(row: str) -> list[str]:
    return [
        clean_inline(cell) for cell in re.split(r"(?<!\\)\|", row.strip().strip("|"))
    ]


def _parse_table(lines: list[str]) -> tuple[list[str], list[list[str]]]:
    header = _cells(lines[0])
    rows = [_cells(line) for line in lines[1:] if not re.fullmatch(r"[\s|:-]+", line)]
    return header, rows


def _wide_row(header: list[str], row: list[str]) -> str:
    if [name.lower() for name in header[:2]] == ["from", "to"]:
        label, start = f"{row[0]} -> {row[1]}.", 2
    else:
        label, start = f"{header[0]}: {row[0]}.", 1
    values = [
        f"{name}: {value}" for name, value in zip(header[start:], row[start:]) if value
    ]
    return f"{label} {'; '.join(values)}"


def _markdown_table(header: list[str], rows: list[list[str]]) -> str:
    def line(cells: list[str]) -> str:
        return "| " + " | ".join(cell.replace("|", "\\|") for cell in cells) + " |"

    return "\n".join([line(header), "|" + "---|" * len(header), *map(line, rows)])


def _group_rows(header: list[str], rows: list[list[str]]) -> list[list[list[str]]]:
    """Agrupa filas por el valor de la primera columna, sin pasar de filas ni tokens."""

    def fits(group: list[list[str]]) -> bool:
        return (
            len(group) <= ROWS_PER_GROUP
            and estimate_tokens(_markdown_table(header, group))
            <= MAX_TOKENS - SHORT_NOTES_TOKENS
        )

    regions: list[list[list[str]]] = []
    for row in rows:
        if regions and regions[-1][0][0] == row[0]:
            regions[-1].append(row)
        else:
            regions.append([row])

    groups: list[list[list[str]]] = [[]]
    for region in regions:
        if fits(groups[-1] + region):
            groups[-1] += region
            continue
        if fits(region):
            groups.append(list(region))
            continue
        for row in region:  # región demasiado grande: se parte por filas
            if groups[-1] and not fits(groups[-1] + [row]):
                groups.append([])
            groups[-1].append(row)
    return [group for group in groups if group]


def _table_parts(lines: list[str]) -> list[str]:
    header, rows = _parse_table(lines)
    if len(header) >= WIDE_TABLE_COLUMNS:
        parts: list[str] = []
        for text in (_wide_row(header, row) for row in rows):
            joined = f"{parts[-1]}\n{text}" if parts else text
            if parts and estimate_tokens(joined) <= MAX_TOKENS - SHORT_NOTES_TOKENS:
                parts[-1] = joined
            else:
                parts.append(text)
        return parts
    whole = _markdown_table(header, rows)
    if estimate_tokens(whole) <= MAX_TOKENS:
        return [whole]
    return [_markdown_table(header, group) for group in _group_rows(header, rows)]


# --- bloques y fragmentos ---------------------------------------------------


def _split_long_text(block: str) -> list[str]:
    """Parte un párrafo o elemento demasiado largo por líneas y, si hace falta, por frases."""
    if estimate_tokens(block) <= MAX_TOKENS:
        return [block]
    pieces: list[str] = []
    for line in block.split("\n"):
        if estimate_tokens(line) <= MAX_TOKENS:
            pieces.append(line)
        else:
            pieces.extend(re.split(r"(?<=[.!?;])\s+", line))
    return _pack(pieces, "\n")


def _pack(blocks: list[str], separator: str = "\n\n") -> list[str]:
    """Une bloques consecutivos sin pasar de MAX_TOKENS."""
    packed: list[list[str]] = []
    for block in blocks:
        if (
            packed
            and not _repeats_table(packed[-1], block)
            and estimate_tokens(separator.join([*packed[-1], block])) <= MAX_TOKENS
        ):
            packed[-1].append(block)
            continue
        # Una frase introductoria ("Points to remember:") acompaña a lo que introduce.
        lead = []
        if packed and len(packed[-1]) > 1 and packed[-1][-1].endswith(":"):
            lead = [packed[-1].pop()]
        packed.append([*lead, block])
    return [_join(group, separator) for group in packed]


def _repeats_table(group: list[str], block: str) -> bool:
    """Dos partes de la misma tabla no se juntan: repetirían encabezado y notas."""
    header = block.split("\n", 1)[0]
    return header.startswith("|") and any(item.startswith(header) for item in group)


def _join(blocks: list[str], separator: str) -> str:
    """Une bloques; los elementos de una misma lista no se separan con línea en blanco."""
    text = blocks[0]
    for previous, block in itertools.pairwise(blocks):
        same_list = LIST_ITEM_RE.match(previous) and LIST_ITEM_RE.match(block)
        text += ("\n" if same_list else separator) + block
    return text


def _section_blocks(lines: list[str]) -> list[str]:
    """Bloques limpios de una sección, con las notas de las tablas partidas."""
    raw = _split_blocks(lines)
    result: list[str] = []
    index = 0
    while index < len(raw):
        kind, content = raw[index]
        if kind != "table":
            if text := _clean_text_block("\n".join(content)):
                result.extend(_split_long_text(text))
            index += 1
            continue
        parts = _table_parts(content)
        end = index + 1
        while end < len(raw) and raw[end][0] != "table":
            end += 1
        notes = [
            t for _, c in raw[index + 1 : end] if (t := _clean_text_block("\n".join(c)))
        ]
        joined = "\n\n".join(notes)
        if len(parts) > 1 and notes and estimate_tokens(joined) < SHORT_NOTES_TOKENS:
            result.extend(f"{part}\n\n{joined}" for part in parts)
            index = end
        else:
            result.extend(parts)
            index += 1
    return result


def _subtree_blocks(node: _Node) -> list[str]:
    """Sub-encabezados de una pregunta de FAQ, con su texto."""
    blocks: list[str] = []
    for child in node.children:
        inner = _section_blocks(child.lines) + _subtree_blocks(child)
        if inner:
            blocks.append(f"{child.heading}\n{inner[0]}")
            blocks.extend(inner[1:])
        else:
            blocks.append(child.heading)
    return blocks


def _collect_units(node: _Node, names: tuple[str, ...], faq: bool) -> list[_Unit]:
    units: list[_Unit] = []
    blocks = _section_blocks(node.lines)
    question = node.heading.endswith("?") or (faq and node.level == 3)
    if question:
        blocks += _subtree_blocks(node)
    if blocks:
        units.append(_Unit(names[:-1], names, blocks, question))
    if not question:
        for child in node.children:
            units.extend(_collect_units(child, (*names, child.heading), faq))
    return units


def _merge_short(units: list[_Unit]) -> list[_Unit]:
    """Une las secciones muy cortas (que no son pregunta/respuesta) a la siguiente hermana."""
    result: list[_Unit] = []
    pending: list[str] = []
    for index, unit in enumerate(units):
        following = units[index + 1] if index + 1 < len(units) else None
        label = unit.names[-1] if unit.names else ""
        if (
            not unit.is_qa
            and unit.tokens < MIN_TOKENS
            and following is not None
            and following.names[: len(unit.parents)] == unit.parents
        ):
            pending.append("\n".join(filter(None, [label, *unit.blocks])))
            continue
        if pending:
            own = "\n".join(filter(None, [label, unit.blocks[0]]))
            unit = _Unit(
                unit.parents, unit.names, [*pending, own, *unit.blocks[1:]], unit.is_qa
            )
            pending = []
        result.append(unit)
    return result


def chunk_markdown(text: str, relative_path: str) -> ParsedDocument:
    title, meta, lines = _split_header(text)
    if not title:
        raise ValueError(f"{relative_path}: falta el título (# ...)")
    missing = {"URL", "Category"} - meta.keys()
    if missing:
        raise ValueError(f"{relative_path}: faltan metadatos {sorted(missing)}")

    root = _build_tree(lines)
    units = _merge_short(_collect_units(root, (), faq="FAQ" in title.upper()))

    chunks: list[Chunk] = []
    for unit in units:
        path = " > ".join(unit.names) or title
        chunks.extend(Chunk(title, path, content) for content in _pack(unit.blocks))

    reviewed = meta.get("Last reviewed")
    return ParsedDocument(
        path=relative_path,
        title=title,
        source_url=meta["URL"],
        category=meta["Category"],
        subcategory=meta.get("Subcategory", ""),
        language=meta.get("Language", "English"),
        content_status=meta.get("Content status", ""),
        reviewed_at=date.fromisoformat(reviewed) if reviewed else None,
        content_hash=sha256(text),
        chunks=chunks,
    )


def load_documents(knowledge_dir: Path) -> list[ParsedDocument]:
    return [
        chunk_markdown(
            path.read_text(encoding="utf-8"), path.relative_to(knowledge_dir).as_posix()
        )
        for path in sorted(knowledge_dir.rglob("*.md"))
    ]
