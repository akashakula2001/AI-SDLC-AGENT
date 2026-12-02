"""Split source code into useful chunks for repository Q&A."""

from tree_sitter_language_pack import get_parser


# Limits keep chunks small enough to retrieve and include in a model prompt.
MAX_CHUNK_CHARS = 2_000
FALLBACK_CHUNK_SIZE = 1_200
FALLBACK_OVERLAP = 150


# File extensions mapped to Tree-sitter grammar names.
EXTENSION_TO_LANGUAGE = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".go": "go",
    ".java": "java",
    ".rb": "ruby",
    ".rs": "rust",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".hpp": "cpp",
    ".php": "php",
}


# Syntax node names differ by language, so list the useful boundaries per parser.
CHUNK_NODE_TYPES = {
    "python": {"function_definition", "class_definition"},
    "javascript": {
        "function_declaration",
        "class_declaration",
        "method_definition",
    },
    "typescript": {
        "function_declaration",
        "class_declaration",
        "method_definition",
        "interface_declaration",
    },
    "tsx": {
        "function_declaration",
        "class_declaration",
        "method_definition",
        "interface_declaration",
    },
    "go": {"function_declaration", "method_declaration"},
    "java": {
        "method_declaration",
        "class_declaration",
        "interface_declaration",
    },
    "ruby": {"method", "class"},
    "rust": {"function_item", "impl_item", "struct_item"},
    "c": {"function_definition"},
    "cpp": {"function_definition", "class_specifier"},
    "php": {
        "function_definition",
        "method_declaration",
        "class_declaration",
    },
}


def _detect_language(file_path: str) -> str | None:
    """Find the parser language from the file extension."""

    if "." not in file_path:
        return None

    extension = "." + file_path.rsplit(".", 1)[-1].lower()
    return EXTENSION_TO_LANGUAGE.get(extension)


def _char_chunks(text: str, base_line: int = 1) -> list[dict]:
    """Split text into overlapping windows when AST parsing is unavailable."""

    if not text.strip():
        return []

    chunks = []
    start = 0

    while start < len(text):
        end = min(start + FALLBACK_CHUNK_SIZE, len(text))
        piece = text[start:end]

        if piece.strip():
            chunks.append({
                "content": piece,
                "node_type": "text",
                "name": None,
                "start_line": base_line + text[:start].count("\n"),
                "end_line": base_line + text[:end].count("\n"),
            })

        if end == len(text):
            break

        # Overlap keeps some context between neighboring text chunks.
        start = end - FALLBACK_OVERLAP

    return chunks


def _node_name(node, source: bytes) -> str | None:
    """Get a function or class name from its syntax node, if available."""

    for child in node.children:
        if child.type in {"identifier", "name", "property_identifier"}:
            return source[child.start_byte:child.end_byte].decode(
                "utf-8",
                errors="replace",
            )

    return None


def _collect_chunks(node, source: bytes, chunk_types: set[str]) -> list[dict]:
    """Keep a manageable function/class whole; split oversized nodes smaller."""

    if node.type in chunk_types:
        node_text = source[node.start_byte:node.end_byte].decode(
            "utf-8",
            errors="replace",
        )

        if len(node_text) <= MAX_CHUNK_CHARS:
            return [{
                "content": node_text,
                "node_type": node.type,
                "name": _node_name(node, source),
                "start_line": node.start_point[0] + 1,
                "end_line": node.end_point[0] + 1,
            }]

        # Large classes may contain smaller functions or methods worth indexing.
        smaller_chunks = []
        for child in node.children:
            smaller_chunks.extend(
                _collect_chunks(child, source, chunk_types)
            )

        if smaller_chunks:
            return smaller_chunks

        # If no smaller code unit exists, split the large node as plain text.
        return _char_chunks(
            node_text,
            base_line=node.start_point[0] + 1,
        )

    chunks = []
    for child in node.children:
        chunks.extend(_collect_chunks(child, source, chunk_types))

    return chunks


def ast_chunk_file(path: str, content: str) -> list[dict] | None:
    """Return syntax-aware chunks, or None if this file cannot be parsed."""

    language = _detect_language(path)
    if language is None:
        return None

    try:
        parser = get_parser(language)
        source = content.encode("utf-8")
        syntax_tree = parser.parse(source)
    except Exception:
        # The caller can use text chunks if the grammar or parser is unavailable.
        return None

    chunk_types = CHUNK_NODE_TYPES.get(language, set())
    chunks = []

    # Keep top-level functions/classes syntax-aware. Preserve imports,
    # constants, and other module-level text with the fallback splitter.
    for node in syntax_tree.root_node.children:
        if node.type in chunk_types:
            chunks.extend(_collect_chunks(node, source, chunk_types))
        else:
            top_level_text = source[node.start_byte:node.end_byte].decode(
                "utf-8",
                errors="replace",
            )
            chunks.extend(
                _char_chunks(
                    top_level_text,
                    base_line=node.start_point[0] + 1,
                )
            )

    return chunks if chunks else None