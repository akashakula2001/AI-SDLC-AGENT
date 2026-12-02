"""FastAPI backend that connects the browser UI to the LangGraph pipeline."""

import uuid
import zipfile
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from langgraph.types import Command
from pydantic import BaseModel
from rag.github_import import fetch_github_codebase, GitHubImportError

from codebase_context import extract_and_scan
from db import (
    get_codebase_context,
    save_codebase_context,
    save_codebase_files,
)
from graph import graph

from fastapi.staticfiles import StaticFiles
from os import getenv

from dotenv import load_dotenv
from starlette.middleware.sessions import SessionMiddleware

from auth import router as auth_router

from rag.rag_ingest import (
    answer_question,
    ingest_repo,
    init_rag_db,
    repo_is_ingested,
)
from auth import get_github_access_token, router as auth_router


load_dotenv()

session_secret = getenv("SESSION_SECRET_KEY")
if not session_secret:
    raise RuntimeError("SESSION_SECRET_KEY is missing from .env.")

app = FastAPI(title="AI SDLC Pipeline")

# Enable signed browser sessions for GitHub sign-in.
app.add_middleware(
    SessionMiddleware,
    secret_key=session_secret,
    same_site="lax",
    https_only=False,  # Local development uses HTTP.
    max_age=60 * 60 * 24 * 7,
)

# Serve CSS and JavaScript files from the static folder.
project_folder = Path(__file__).parent
static_folder = project_folder / "static"

app.mount(
    "/static",
    StaticFiles(directory=static_folder),
    name="static",
)

# Add the routes defined in auth.py.
app.include_router(auth_router)

# Create the RAG table in the existing SQLite app.db file.
init_rag_db()

class StartPipelineRequest(BaseModel):
    request_text: str
    codebase_id: str | None = None
    target_repository: str | None = None
    target_branch: str | None = None

class GitHubCodebaseRequest(BaseModel):
    repository: str
    branch: str | None = None

class RagIngestRequest(BaseModel):
    repo_full_name: str


class RagChatRequest(BaseModel):
    repo_full_name: str
    question: str


class ReviewDecision(BaseModel):
    approved: bool
    feedback: str | None = None


def _format_pipeline_response(thread_id: str, result: dict) -> dict:
    """Return either the next human review or the completed deployment result."""
    if result.get("__interrupt__"):
        review = result["__interrupt__"][0].value
        return {
            "status": "paused",
            "thread_id": thread_id,
            "stage": review["stage"],
            "data": review["data"],
        }

    return {
        "status": "completed",
        "thread_id": thread_id,
        "deploy_output": result.get("deploy_output"),
    }


@app.post("/codebase/upload")
async def upload_codebase(file: UploadFile = File(...)) -> dict:
    """Receive a project ZIP, scan it, and save its context and source files."""
    if not file.filename or not file.filename.lower().endswith(  ".zip"):
        raise HTTPException(status_code=400, detail="Please upload a .zip file.")

    zip_bytes = await file.read()

    if len(zip_bytes) > 20 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="ZIP must be smaller than 20 MB.")

    try:
        context = extract_and_scan(zip_bytes)
    except (ValueError, zipfile.BadZipFile) as error:
        raise HTTPException(status_code=400, detail=f"Could not read ZIP: {error}")

    codebase_id = uuid.uuid4().hex[:8]

    # Save the project map and full source files for later agent lookups.
    save_codebase_context(codebase_id, context)
    save_codebase_files(codebase_id, context["file_full_contents"])

    return {
        "codebase_id": codebase_id,
        "file_count": len(context["file_tree"]),
        "file_tree": context["file_tree"][:50],
    }

@app.post("/codebase/github")
def import_github_codebase(payload: GitHubCodebaseRequest) -> dict:
    """Fetch a GitHub repository and save it as codebase context."""
    try:
        context = fetch_github_codebase(
            payload.repository,
            branch=payload.branch,
        )
    except GitHubImportError as error:
        raise HTTPException(status_code=400, detail=str(error))

    codebase_id = uuid.uuid4().hex[:8]

    # Save the project map and source files for the pipeline and future RAG use.
    save_codebase_context(codebase_id, context)
    save_codebase_files(codebase_id, context["file_full_contents"])

    return {
        "codebase_id": codebase_id,
        "file_count": len(context["file_tree"]),
        "file_tree": context["file_tree"][:50],
    }

@app.post("/rag/ingest")
def rag_ingest_endpoint(
    payload: RagIngestRequest,
    request: Request,
) -> dict:
    """Fetch, chunk, embed, and index the selected GitHub repository."""

    repo_full_name = payload.repo_full_name.strip()
    if not repo_full_name:
        raise HTTPException(
            status_code=400,
            detail="Select a GitHub repository to ingest.",
        )

    # Use the signed-in user's GitHub access for repository ingestion.
    access_token = get_github_access_token(request)

    try:
        return ingest_repo(
            repo_full_name,
            token=access_token,
        )
    except GitHubImportError as error:
        raise HTTPException(status_code=400, detail=str(error))
    except Exception as error:
        raise HTTPException(
            status_code=502,
            detail=f"RAG ingestion failed: {error}",
        )


@app.get("/rag/status")
def rag_status(repo_full_name: str) -> dict:
    """Check whether a repository already has a RAG index."""

    repo_full_name = repo_full_name.strip()
    if not repo_full_name:
        raise HTTPException(
            status_code=400,
            detail="Provide a GitHub repository name.",
        )

    return {
        "repository": repo_full_name,
        "ingested": repo_is_ingested(repo_full_name),
    }


@app.post("/rag/chat")
def rag_chat_endpoint(
    payload: RagChatRequest,
    request: Request,
) -> dict:
    """Answer a question using code retrieved from the selected repository."""

    repo_full_name = payload.repo_full_name.strip()
    question = payload.question.strip()

    if not repo_full_name:
        raise HTTPException(
            status_code=400,
            detail="Select a GitHub repository.",
        )

    if not question:
        raise HTTPException(
            status_code=400,
            detail="Enter a question about the repository.",
        )

    # Require GitHub sign-in, as the reference chat does.
    get_github_access_token(request)

    try:
        return answer_question(repo_full_name, question)
    except Exception as error:
        raise HTTPException(
            status_code=502,
            detail=f"RAG chat failed: {error}",
        )

@app.post("/pipeline/start")
def start_pipeline(payload: StartPipelineRequest) -> dict:
    """Start a new pipeline run and return its first approval pause."""
    request_text = payload.request_text.strip()
    if not request_text:
        raise HTTPException(status_code=400, detail="Enter a business requirement.")

    codebase_context = None

    if payload.codebase_id:
        codebase_context = get_codebase_context(payload.codebase_id)
        if codebase_context is None:
            raise HTTPException(status_code=404, detail="Uploaded codebase was not found.")

    # ZIP uploads are source codebases; send their approved changes to the demo repo.
    target_repository = payload.target_repository
    target_branch = payload.target_branch
    if payload.codebase_id and not target_repository:
        target_repository = "akashakula2001/TEST-I-O"
        target_branch = "main"

    thread_id = str(uuid.uuid4())
    config = {"configurable": {"thread_id": thread_id}}

    result = graph.invoke(
       {
        "user_request": request_text,
        "codebase_context": codebase_context,
        "codebase_id": payload.codebase_id,
        "target_repository": target_repository,
        "target_branch": target_branch,
    },
    config=config,
    )

    return _format_pipeline_response(thread_id, result)


@app.post("/pipeline/{thread_id}/resume")
def resume_pipeline(thread_id: str, decision: ReviewDecision) -> dict:
    """Send a human approval or revision request back into the paused graph."""
    config = {"configurable": {"thread_id": thread_id}}

    result = graph.invoke(
        Command(
            resume={
                "approved": decision.approved,
                "feedback": decision.feedback,
            }
        ),
        config=config,
    )

    return _format_pipeline_response(thread_id, result)


@app.get("/")
def serve_homepage():
    """Serve the browser UI; we will add index.html next."""
    return FileResponse(static_folder / "index.html")