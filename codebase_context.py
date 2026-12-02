"""
Scan an existing project and collect its file paths, previews, and contents.
This module only reads project files; it does not modify them.
"""

import os
import tempfile
import zipfile
from pathlib import Path


# File types the scanner treats as text-based project files.
CODE_EXTENSIONS = {
    ".py", ".js", ".jsx", ".ts", ".tsx",
    ".java", ".go", ".rb", ".html", ".css",
    ".txt", ".json", ".yaml", ".yml", ".md",
}

# Folders that usually contain dependencies or generated files.
IGNORED_DIRECTORIES = {
    "node_modules",
    ".git",
    "venv",
    "__pycache__",
    "dist",
    "build",
    ".next",
}


def scan_codebase(root_path: str) -> dict:
    """Walk through a project folder and collect information about supported files."""
    root = Path(root_path)

    if not root.is_dir():
        raise NotADirectoryError(f"Project folder not found: {root_path}")

    file_tree = []
    file_previews = {}
    file_full_contents = {}

    for current_folder, folder_names, file_names in os.walk(root):
        # Prevent the scan from entering dependency and generated folders.
        folder_names[:] = [
            name
            for name in folder_names
            if name not in IGNORED_DIRECTORIES and not name.startswith(".")
        ]

        for file_name in file_names:
            file_path = Path(current_folder) / file_name

            if file_path.suffix.lower() not in CODE_EXTENSIONS:
                continue

            relative_path = file_path.relative_to(root).as_posix()

            try:
                full_content = file_path.read_text(
                    encoding="utf-8",
                    errors="ignore",
                )
            except OSError:
                # Skip a file if it cannot be read.
                continue

            file_tree.append(relative_path)
            file_previews[relative_path] = "\n".join(
                full_content.splitlines()[:30]
            )
            file_full_contents[relative_path] = full_content

    file_tree.sort()

    return {
        "root_path": str(root),
        "file_tree": file_tree,
        "file_previews": file_previews,
        "file_full_contents": file_full_contents,
    }


def _extract_zip_safely(zip_path: str, destination: str) -> None:
    """Extract a ZIP while rejecting paths that escape the destination folder."""
    destination_path = Path(destination).resolve()

    with zipfile.ZipFile(zip_path, "r") as archive:
        for member in archive.infolist():
            target_path = (destination_path / member.filename).resolve()

            # Do not allow a ZIP entry to write outside the extraction folder.
            try:
                target_path.relative_to(destination_path)
            except ValueError:
                raise ValueError(f"Unsafe path in ZIP file: {member.filename}")

        archive.extractall(destination_path)


def extract_and_scan(zip_bytes: bytes) -> dict:
    """Unpack uploaded ZIP bytes into a temporary folder, then scan that project."""
    temporary_folder = tempfile.mkdtemp(prefix="codebase_upload_")
    zip_path = Path(temporary_folder) / "project.zip"
    project_folder = Path(temporary_folder) / "extracted"
    project_folder.mkdir()

    zip_path.write_bytes(zip_bytes)
    _extract_zip_safely(str(zip_path), str(project_folder))

    return scan_codebase(str(project_folder))

