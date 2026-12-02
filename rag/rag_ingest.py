"""Repository ingestion, semantic retrieval, and grounded RAG answers."""

import json
import math
import sqlite3

from dotenv import load_dotenv
from google import genai

from db import DATABASE_PATH
from rag.ast_chunker import ast_chunk_file, _char_chunks
from rag.github_import import fetch_github_codebase


# Load the same project-level Gemini API key used by the other agents.
load_dotenv()

DB_PATH = DATABASE_PATH
EMBEDDING_MODEL = "gemini-embedding-001"
CHAT_MODEL = "gemini-3.8-flash"
EMBED_BATCH_SIZE = 20
TOP_K = 6

_client = None


def _get_client():
    """Create one Gemini client the first time an embedding or answer is needed."""

    global _client

    if _client is None:
        _client = genai.Client()

    return _client


def init_rag_db() -> None:
    """Create the SQLite table that stores this RAG index."""

    connection = sqlite3.connect(str(DB_PATH))

    try:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS rag_chunks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                repo TEXT NOT NULL,
                path TEXT NOT NULL,
                chunk_index INTEGER NOT NULL,
                content TEXT NOT NULL,
                embedding TEXT NOT NULL,
                node_type TEXT,
                name TEXT,
                start_line INTEGER,
                end_line INTEGER,
                created_at TEXT DEFAULT (datetime('now'))
            )
            """
        )

        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_rag_chunks_repo
            ON rag_chunks(repo)
            """
        )

        connection.commit()
    finally:
        connection.close()


def chunk_file(file_path: str, content: str) -> list[dict]:
    """Use syntax-aware chunks when possible, with text chunks as a fallback."""

    syntax_chunks = ast_chunk_file(file_path, content)

    if syntax_chunks is not None:
        return syntax_chunks

    return _char_chunks(content)


def _embed_batch(texts: list[str]) -> list[list[float]]:
    """Turn several text chunks, or a question, into Gemini embedding vectors."""

    if not texts:
        return []

    response = _get_client().models.embed_content(
        model=EMBEDDING_MODEL,
        contents=texts,
    )

    if not response.embeddings:
        raise ValueError("Gemini returned no embeddings.")

    return [embedding.values for embedding in response.embeddings]


def ingest_repo(
    repo_full_name: str,
    token: str | None = None,
) -> dict:
    """Fetch a GitHub repo, embed its chunks, and replace its saved RAG index."""

    # Reuse the existing GitHub importer; the token is supplied by the API route.
    codebase = fetch_github_codebase(
        f"github.com/{repo_full_name}",
        token=token,
    )

    records = []

    # Split every readable source file into chunks and retain its source details.
    for file_path, file_content in codebase["file_full_contents"].items():
        for chunk_index, chunk in enumerate(chunk_file(file_path, file_content)):
            records.append((file_path, chunk_index, chunk))

    if not records:
        return {
            "repository": repo_full_name,
            "files_processed": len(codebase["file_tree"]),
            "chunks_stored": 0,
        }

    # Generate vectors in batches so a large repo is not sent as one request.
    rows_to_store = []

    for batch_start in range(0, len(records), EMBED_BATCH_SIZE):
        batch = records[batch_start:batch_start + EMBED_BATCH_SIZE]
        texts = [record[2]["content"] for record in batch]
        vectors = _embed_batch(texts)

        for (file_path, chunk_index, chunk), vector in zip(batch, vectors):
            rows_to_store.append((
                repo_full_name,
                file_path,
                chunk_index,
                chunk["content"],
                json.dumps(vector),
                chunk.get("node_type"),
                chunk.get("name"),
                chunk.get("start_line"),
                chunk.get("end_line"),
            ))

    # Replace the old index only after all embeddings were generated successfully.
    connection = sqlite3.connect(str(DB_PATH))

    try:
        with connection:
            connection.execute(
                "DELETE FROM rag_chunks WHERE repo = ?",
                (repo_full_name,),
            )

            connection.executemany(
                """
                INSERT INTO rag_chunks (
                    repo,
                    path,
                    chunk_index,
                    content,
                    embedding,
                    node_type,
                    name,
                    start_line,
                    end_line
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows_to_store,
            )
    finally:
        connection.close()

    return {
        "repository": repo_full_name,
        "files_processed": len(codebase["file_tree"]),
        "chunks_stored": len(rows_to_store),
    }


def repo_is_ingested(repo_full_name: str) -> bool:
    """Return whether this repository currently has chunks in the RAG table."""

    connection = sqlite3.connect(str(DB_PATH))

    try:
        row = connection.execute(
            """
            SELECT 1
            FROM rag_chunks
            WHERE repo = ?
            LIMIT 1
            """,
            (repo_full_name,),
        ).fetchone()
    finally:
        connection.close()

    return row is not None


def _cosine_similarity(
    first: list[float],
    second: list[float],
) -> float:
    """Measure how similar two embedding vectors point in meaning-space."""

    if not first or len(first) != len(second):
        return 0.0

    dot_product = sum(a * b for a, b in zip(first, second))
    first_length = math.sqrt(sum(value * value for value in first))
    second_length = math.sqrt(sum(value * value for value in second))

    if first_length == 0 or second_length == 0:
        return 0.0

    return dot_product / (first_length * second_length)


def retrieve_relevant_chunks(
    repo_full_name: str,
    question: str,
    top_k: int = TOP_K,
) -> list[dict]:
    """Embed a question and rank that repo's chunks by cosine similarity."""

    connection = sqlite3.connect(str(DB_PATH))

    try:
        rows = connection.execute(
            """
            SELECT
                path,
                chunk_index,
                content,
                embedding,
                node_type,
                name,
                start_line,
                end_line
            FROM rag_chunks
            WHERE repo = ?
            """,
            (repo_full_name,),
        ).fetchall()
    finally:
        connection.close()

    if not rows:
        return []

    question_vector = _embed_batch([question])[0]
    ranked_chunks = []

    # Python compares the question vector with each saved chunk vector.
    for (
        file_path,
        chunk_index,
        content,
        embedding_json,
        node_type,
        name,
        start_line,
        end_line,
    ) in rows:
        chunk_vector = json.loads(embedding_json)

        ranked_chunks.append({
            "path": file_path,
            "chunk_index": chunk_index,
            "content": content,
            "node_type": node_type,
            "name": name,
            "start_line": start_line,
            "end_line": end_line,
            "score": _cosine_similarity(question_vector, chunk_vector),
        })

    ranked_chunks.sort(
        key=lambda chunk: chunk["score"],
        reverse=True,
    )

    return ranked_chunks[:top_k]


def answer_question(repo_full_name: str, question: str) -> dict:
    """Answer a repository question using retrieved code and report its sources."""

    chunks = retrieve_relevant_chunks(repo_full_name, question)

    if not chunks:
        return {
            "answer": (
                "This repository has not been ingested yet, "
                "or no matching code chunks were found."
            ),
            "sources": [],
        }

    # Keep each code excerpt tied to its path and line range for traceable answers.
    excerpts = []

    for chunk in chunks:
        line_range = ""

        if chunk["start_line"] is not None:
            line_range = f":{chunk['start_line']}"
            if chunk["end_line"] is not None:
                line_range += f"-{chunk['end_line']}"

        symbol = f" ({chunk['name']})" if chunk.get("name") else ""

        excerpts.append(
            f"--- {chunk['path']}{line_range}{symbol} ---\n"
            f"{chunk['content']}"
        )

    prompt = (
        f"You are answering a question about the repository "
        f"'{repo_full_name}'. Use only the code excerpts below. "
        "If they do not provide enough evidence to answer, say so "
        "instead of guessing.\n\n"
        f"CODE EXCERPTS:\n{chr(10).join(excerpts)}\n\n"
        f"QUESTION:\n{question}"
    )

    response = _get_client().models.generate_content(
        model=CHAT_MODEL,
        contents=prompt,
    )

    return {
        "answer": response.text or "Gemini returned an empty answer.",
        "sources": [
            {
                "path": chunk["path"],
                "name": chunk.get("name"),
                "start_line": chunk.get("start_line"),
                "end_line": chunk.get("end_line"),
                "score": round(chunk["score"], 3),
            }
            for chunk in chunks
        ],
    }