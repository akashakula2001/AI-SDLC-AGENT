"""Save and retrieve scanned project files using SQLite."""

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path


# The database file is created beside this db.py file when first used.
DATABASE_PATH = Path(__file__).with_name("app.db")


@contextmanager
def _connection():
    """Open the database, ensure its tables exist, then close it safely."""
    connection = sqlite3.connect(str(DATABASE_PATH))

    try:
        connection.execute("PRAGMA foreign_keys = ON")

        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS codebase_contexts (
                codebase_id TEXT PRIMARY KEY,
                context_json TEXT NOT NULL
            )
            """
        )

        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS codebase_files (
                codebase_id TEXT NOT NULL,
                file_path TEXT NOT NULL,
                content TEXT NOT NULL,
                PRIMARY KEY (codebase_id, file_path),
                FOREIGN KEY (codebase_id)
                    REFERENCES codebase_contexts(codebase_id)
                    ON DELETE CASCADE
            )
            """
        )

        yield connection
        connection.commit()

    except Exception:
        connection.rollback()
        raise

    finally:
        connection.close()


def save_codebase_context(codebase_id: str, context: dict) -> None:
    """Save project details such as its file tree and file previews."""
    # Full source text is stored separately in codebase_files.
    summary = {
        key: value
        for key, value in context.items()
        if key != "file_full_contents"
    }

    with _connection() as connection:
        connection.execute(
            """
            INSERT OR REPLACE INTO codebase_contexts (codebase_id, context_json)
            VALUES (?, ?)
            """,
            (codebase_id, json.dumps(summary, ensure_ascii=False)),
        )


def save_codebase_files(codebase_id: str, files: dict[str, str]) -> None:
    """Save each source file under its project ID and relative path."""
    with _connection() as connection:
        connection.executemany(
            """
            INSERT OR REPLACE INTO codebase_files
                (codebase_id, file_path, content)
            VALUES (?, ?, ?)
            """,
            [
                (codebase_id, file_path, content)
                for file_path, content in files.items()
            ],
        )


def get_codebase_context(codebase_id: str) -> dict | None:
    """Retrieve the saved project details for Requirements and Design."""
    with _connection() as connection:
        row = connection.execute(
            """
            SELECT context_json
            FROM codebase_contexts
            WHERE codebase_id = ?
            """,
            (codebase_id,),
        ).fetchone()

    if row is None:
        return None

    return json.loads(row[0])


def get_codebase_file(codebase_id: str, file_path: str) -> str | None:
    """Retrieve one source file by project ID and relative path."""
    with _connection() as connection:
        row = connection.execute(
            """
            SELECT content
            FROM codebase_files
            WHERE codebase_id = ? AND file_path = ?
            """,
            (codebase_id, file_path),
        ).fetchone()

    if row is None:
        return None

    return row[0]