"""GitHub MCP tools for creating a branch, writing files, and opening a PR."""

import base64
import os
from pathlib import PurePosixPath
from urllib.parse import quote

import requests
from dotenv import load_dotenv
from fastmcp import FastMCP


# Load the GitHub token from the project's .env file.
load_dotenv()

GITHUB_PAT = os.getenv("GITHUB_PAT")

if not GITHUB_PAT:
    raise RuntimeError("GITHUB_PAT is missing from the project's .env file.")

HEADERS = {
    "Authorization": f"Bearer {GITHUB_PAT}",
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}

mcp = FastMCP("github-mcp-server")


def repository_api_url(repository: str) -> str:
    """Build a GitHub API URL after checking the owner/repository value."""

    parts = repository.split("/")

    if len(parts) != 2 or not all(parts):
        raise ValueError(
            "Repository must use the format owner/repository."
        )

    owner, repo_name = parts

    if any(part in {".", ".."} for part in parts):
        raise ValueError("Invalid repository name.")

    return (
        "https://api.github.com/repos/"
        f"{quote(owner, safe='')}/{quote(repo_name, safe='')}"
    )


@mcp.tool()
def create_branch(
    repository: str,
    base_branch: str,
    branch_name: str,
) -> str:
    """Create a branch in the selected repository from its selected base branch."""

    api_url = repository_api_url(repository)
    encoded_base_branch = quote(base_branch, safe="/")

    base_response = requests.get(
        f"{api_url}/git/ref/heads/{encoded_base_branch}",
        headers=HEADERS,
        timeout=30,
    )
    base_response.raise_for_status()
    base_commit_sha = base_response.json()["object"]["sha"]

    response = requests.post(
        f"{api_url}/git/refs",
        headers=HEADERS,
        json={
            "ref": f"refs/heads/{branch_name}",
            "sha": base_commit_sha,
        },
        timeout=30,
    )
    response.raise_for_status()

    return (
        f"Created branch '{branch_name}' in '{repository}' "
        f"from '{base_branch}'."
    )


@mcp.tool()
def write_file(
    repository: str,
    branch_name: str,
    file_path: str,
    content: str,
    commit_message: str,
) -> str:
    """Create or update one file on the new branch."""

    api_url = repository_api_url(repository)

    # Reject paths that could escape the repository's file tree.
    safe_path = PurePosixPath(file_path)
    if safe_path.is_absolute() or ".." in safe_path.parts:
        raise ValueError(f"Unsafe repository file path: {file_path}")

    encoded_file_path = quote(file_path, safe="/")

    existing_response = requests.get(
        f"{api_url}/contents/{encoded_file_path}",
        headers=HEADERS,
        params={"ref": branch_name},
        timeout=30,
    )

    if existing_response.status_code == 200:
        existing_file_sha = existing_response.json()["sha"]
    elif existing_response.status_code == 404:
        existing_file_sha = None
    else:
        existing_response.raise_for_status()

    file_data = {
        "message": commit_message,
        "content": base64.b64encode(
            content.encode("utf-8")
        ).decode("utf-8"),
        "branch": branch_name,
    }

    # GitHub requires the existing file's SHA when updating it.
    if existing_file_sha:
        file_data["sha"] = existing_file_sha

    response = requests.put(
        f"{api_url}/contents/{encoded_file_path}",
        headers=HEADERS,
        json=file_data,
        timeout=30,
    )
    response.raise_for_status()

    action = "Updated" if existing_file_sha else "Created"
    return (
        f"{action} '{file_path}' in '{repository}' "
        f"on branch '{branch_name}'."
    )


@mcp.tool()
def open_pull_request(
    repository: str,
    base_branch: str,
    branch_name: str,
    title: str,
    body: str,
) -> str:
    """Open a pull request in the selected repository."""

    api_url = repository_api_url(repository)

    response = requests.post(
        f"{api_url}/pulls",
        headers=HEADERS,
        json={
            "title": title,
            "body": body,
            "head": branch_name,
            "base": base_branch,
        },
        timeout=30,
    )
    response.raise_for_status()

    return f"Opened pull request: {response.json()['html_url']}"


if __name__ == "__main__":
    # graph.py starts this server and calls its tools.
    mcp.run(transport="stdio")