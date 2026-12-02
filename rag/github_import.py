"""Fetch readable source files from a GitHub repository."""

import base64
import os
import re
from pathlib import PurePosixPath
from urllib.parse import quote, urlparse

import requests
from dotenv import load_dotenv

from codebase_context import CODE_EXTENSIONS


load_dotenv()

GITHUB_API = "https://api.github.com"

MAX_FILES = 150
MAX_FILE_BYTES = 200_000
MAX_TOTAL_BYTES = 5_000_000

IGNORED_DIRECTORIES = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    "dist",
    "build",
    ".next",
}


class GitHubImportError(Exception):
    """Raised when a GitHub repository cannot be imported."""


def _parse_repository(value: str) -> tuple[str, str]:
    """Accept a GitHub URL or owner/repository and return those two parts."""
    value = value.strip()

    if "://" in value:
        parsed = urlparse(value)

        if parsed.netloc.lower() not in {"github.com", "www.github.com"}:
            raise GitHubImportError("Please enter a URL from github.com.")

        parts = parsed.path.strip("/").split("/")
    else:
        value = value.removeprefix("github.com/")
        parts = value.strip("/").split("/")

    if len(parts) != 2:
        raise GitHubImportError(
            "Enter a GitHub repository as owner/repository or a GitHub URL."
        )

    owner, repository = parts
    repository = repository.removesuffix(".git")

    valid_name = re.compile(r"^[A-Za-z0-9_.-]+$")
    if not valid_name.fullmatch(owner) or not valid_name.fullmatch(repository):
        raise GitHubImportError("The GitHub owner or repository name is invalid.")

    return owner, repository


def _get_json(url: str, headers: dict, params: dict | None = None) -> dict:
    """Make a GitHub API request and turn common failures into helpful messages."""
    try:
        response = requests.get(
            url,
            headers=headers,
            params=params,
            timeout=20,
        )
    except requests.RequestException as error:
        raise GitHubImportError(f"Could not connect to GitHub: {error}") from error

    if response.status_code == 404:
        raise GitHubImportError(
            "Repository or branch not found. Check the repository name and access."
        )

    if response.status_code == 403:
        raise GitHubImportError(
            "GitHub denied the request or its API rate limit was reached. "
            "For a private repository, check that your token can access it."
        )

    if response.status_code == 401:
        raise GitHubImportError("The GitHub token was rejected.")

    if not response.ok:
        raise GitHubImportError(
            f"GitHub returned an error ({response.status_code})."
        )

    return response.json()


def _should_skip(path: str, file_size: int) -> bool:
    """Skip generated, hidden, binary, or oversized files."""
    path_parts = PurePosixPath(path).parts

    # Match the folders excluded by the local project scanner.
    if any(
        part.startswith(".") or part.lower() in IGNORED_DIRECTORIES
        for part in path_parts[:-1]
    ):
        return True

    extension = PurePosixPath(path).suffix.lower()

    if extension not in CODE_EXTENSIONS:
        return True

    return file_size > MAX_FILE_BYTES


def fetch_github_codebase(
    repository: str,
    branch: str | None = None,
    token: str | None = None,
) -> dict:
    """
    Fetch a repository and return the same context shape as the ZIP scanner.

    Public repositories can be fetched without a token. A private repository
    requires a GitHub token that has access to that repository.
    """
    owner, repo = _parse_repository(repository)

    # Use an explicitly supplied token, or the optional token in .env.
    token = token or os.getenv("GITHUB_PAT")

    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    repo_info = _get_json(
        f"{GITHUB_API}/repos/{owner}/{repo}",
        headers,
    )
    branch = branch or repo_info.get("default_branch", "main")

    tree_data = _get_json(
        f"{GITHUB_API}/repos/{owner}/{repo}/git/trees/{quote(branch, safe='')}",
        headers,
        params={"recursive": "1"},
    )

    if tree_data.get("truncated"):
        raise GitHubImportError(
            "This repository is too large to scan completely in one request."
        )

    candidates = [
        item
        for item in tree_data.get("tree", [])
        if item.get("type") == "blob"
        and not _should_skip(item["path"], item.get("size", 0))
    ]

    candidates.sort(key=lambda item: item["path"])
    candidates = candidates[:MAX_FILES]

    file_tree = []
    file_previews = {}
    file_full_contents = {}
    total_bytes = 0

    for item in candidates:
        if total_bytes >= MAX_TOTAL_BYTES:
            break

        blob = _get_json(
            f"{GITHUB_API}/repos/{owner}/{repo}/git/blobs/{item['sha']}",
            headers,
        )

        if blob.get("encoding") != "base64":
            continue

        try:
            content = base64.b64decode(blob["content"]).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            # Skip files that aren't readable text.
            continue

        content_size = len(content.encode("utf-8"))
        if total_bytes + content_size > MAX_TOTAL_BYTES:
            break

        path = item["path"]
        total_bytes += content_size
        file_tree.append(path)
        file_previews[path] = "\n".join(content.splitlines()[:30])
        file_full_contents[path] = content

    if not file_tree:
        raise GitHubImportError(
            "No supported, readable source files were found in this repository."
        )

    return {
        "root_path": f"github:{owner}/{repo}@{branch}",
        "file_tree": file_tree,
        "file_previews": file_previews,
        "file_full_contents": file_full_contents,
    }