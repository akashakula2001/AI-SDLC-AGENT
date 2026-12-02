import json
import sqlite3
import uuid
from typing import TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from agent import generate_brd_json
from design_agent import generate_design_json
from dev_agent import generate_dev_plan_json
from dev_agent import generate_dev_plan_json, generate_all_code
from qa_agent import run_qa

import asyncio
import sys
from pathlib import Path

from fastmcp import Client
from fastmcp.client.transports import StdioTransport

from pathlib import Path
from uuid import uuid4

from codebase_context import scan_codebase, extract_and_scan
from db import save_codebase_context, save_codebase_files

from dev_agent import (
    generate_dev_plan_json,
    generate_all_code,
    generate_test_cases,  # Creates acceptance cases for the QA stage
)


# Shared data carried between pipeline stages
class PipelineState(TypedDict, total=False):
    user_request: str
    brd: dict
    approved: bool
    feedback: str | None
    design: dict
    dev_output: dict
    codegen_output: list[dict]
    qa_output: dict
    qa_retry_count: int
    qa_auto_retry: bool
    deploy_output: dict
    test_cases: list[dict]
    codebase_context: dict | None
    codebase_id: str | None
    target_repository: str | None
    target_branch: str | None


# Call the Requirements Agent and store its BRD in the workflow state
def requirements_node(state: PipelineState) -> dict:
    request_text = state["user_request"]

    # Include reviewer feedback when regenerating a rejected BRD
    if state.get("feedback"):
        request_text += (
            "\n\nReviewer feedback:\n"
            f"{state['feedback']}\n"
            "Regenerate the BRD and incorporate this feedback."
        )

    brd = generate_brd_json(request_text,
    codebase_context=state.get("codebase_context"))

    # Clear old feedback so it is not reused in a later review
    return {"brd": brd, "feedback": None}

# Generate a technical design from the approved BRD
def design_node(state: PipelineState) -> dict:
    design = generate_design_json(
        state["brd"],
        feedback=state.get("feedback"),
        codebase_context=state.get("codebase_context")
    )

    # Clear feedback after using it for this design revision
    return {"design": design, "feedback": None}

def dev_node(state: PipelineState) -> dict:
    # Create the file-by-file implementation plan from the approved design.
    plan = generate_dev_plan_json(
        state["design"],
        feedback=state.get("feedback"),
    )

    # Turn the original request and approved design into specific
    # Given/When/Then cases. These are criteria for QA to assess,
    # not executable browser tests.
    test_cases = generate_test_cases(
        user_request=state["user_request"],
        design_data=state["design"],
    )

    # Save both outputs in the shared graph state for later stages.
    # Clear any reviewer feedback after using it to revise the plan.
    return {
        "dev_output": plan,
        "test_cases": test_cases,
        "feedback": None,
    }
skill_content = None
# Generate the files listed in the approved development plan
def codegen_node(state: PipelineState) -> dict:
    generated_files = generate_all_code(
        dev_plan=state["dev_output"],
        design_data=state["design"],
        codebase_id=state.get("codebase_id"),
        feedback=state.get("feedback"),
        previous_codegen_output=state.get("codegen_output"),
        skill_content=skill_content,
    )

    return {
        "codegen_output": generated_files,
        "feedback": None,
    }

# Check the generated files and store the QA report
MAX_QA_RETRIES = 5


def qa_node(state: PipelineState) -> dict:
    # Give QA the generated files and acceptance cases to assess.
    qa_result = run_qa(
        state["codegen_output"],
        test_cases=state.get("test_cases"),
    )
    retry_count = state.get("qa_retry_count") or 0

    # Show the report for this run before deciding whether to retry.
    qa_result["attempt_number"] = retry_count + 1
    qa_result["retries_used"] = retry_count
    print(f"\nQA attempt {retry_count + 1} report:")
    print(json.dumps(qa_result, indent=2))

    should_retry = (
        qa_result["overall_status"] == "fail"
        and retry_count < MAX_QA_RETRIES
    )

    updates = {
        "qa_output": qa_result,
        "qa_auto_retry": should_retry,
    }

    if should_retry:
        issues_text = "\n".join(
            f"- {issue['file']}: {issue['description']}"
            for issue in qa_result["issues"]
        )

        updates["feedback"] = (
            f"QA found issues that must be fixed:\n{issues_text}"
        )
        updates["qa_retry_count"] = retry_count + 1

    return updates

def qa_result_router(state: PipelineState) -> str:
    if state.get("qa_auto_retry"):
        return "codegen"

    return "qa_review"

MCP_SERVER_PATH = (
    Path(__file__).parent / "mcp_server" / "github_mcp_server.py"
)


async def run_github_deploy(
    codegen_output: list[dict],
    repository: str,
    base_branch: str,
) -> dict:
    """Create a branch, write generated files, and open a PR in the selected repo."""

    branch_name = f"pipeline-{uuid.uuid4().hex[:8]}"
    written_files = []
    failed_files = []

    transport = StdioTransport(
        command=sys.executable,
        args=[str(MCP_SERVER_PATH)],
    )

    async with Client(transport) as client:
        # Start the new branch from the selected repository's default branch.
        await client.call_tool(
            "create_branch",
            {
                "repository": repository,
                "base_branch": base_branch,
                "branch_name": branch_name,
            },
        )

        # Write each successfully generated file to that branch.
        for file_result in codegen_output:
            if file_result.get("status") != "ok":
                continue

            try:
                await client.call_tool(
                    "write_file",
                    {
                        "repository": repository,
                        "branch_name": branch_name,
                        "file_path": file_result["path"],
                        "content": file_result["updated_content"],
                        "commit_message": (
                            f"Add pipeline-generated file: "
                            f"{file_result['path']}"
                        ),
                    },
                )
                written_files.append(file_result["path"])
            except Exception as error:
                failed_files.append({
                    "path": file_result["path"],
                    "error": str(error),
                })

        if not written_files:
            return {
                "status": "failed",
                "repository": repository,
                "branch": branch_name,
                "note": "No generated files were written; no PR was opened.",
                "failed_files": failed_files,
            }

        # Open the PR against the selected repository's default branch.
        pr_result = await client.call_tool(
            "open_pull_request",
            {
                "repository": repository,
                "base_branch": base_branch,
                "branch_name": branch_name,
                "title": f"Pipeline changes: {branch_name}",
                "body": "Generated files:\n"
                + "\n".join(f"- {path}" for path in written_files),
            },
        )

    return {
        "status": "partial" if failed_files else "success",
        "repository": repository,
        "base_branch": base_branch,
        "branch": branch_name,
        "files_written": written_files,
        "files_failed": failed_files,
        "pull_request": pr_result.data,
    }


def deploy_node(state: PipelineState) -> dict:
    """Deploy generated files to the repository selected in the UI."""

    codegen_output = state.get("codegen_output") or []
    repository = state.get("target_repository")
    base_branch = state.get("target_branch")

    if not repository or not base_branch:
        return {
            "deploy_output": {
                "status": "failed",
                "note": (
                    "Select a GitHub repository before starting the pipeline "
                    "so the generated files have a deployment destination."
                ),
            }
        }

    if not any(file.get("status") == "ok" for file in codegen_output):
        return {
            "deploy_output": {
                "status": "failed",
                "note": "There are no successfully generated files to send.",
            }
        }

    try:
        result = asyncio.run(
            run_github_deploy(
                codegen_output=codegen_output,
                repository=repository,
                base_branch=base_branch,
            )
        )
    except Exception as error:
        result = {
            "status": "failed",
            "repository": repository,
            "base_branch": base_branch,
            "error": str(error),
        }

    return {"deploy_output": result}



# Pause the workflow and show the BRD to a human reviewer
def requirements_approval_node(state: PipelineState) -> dict:
    decision = interrupt({
        "question": "Approve the Requirements BRD?",
        "stage": "Requirements",
        "data": state["brd"],
    })

    # Save the human's decision and any requested changes
    return {
        "approved": decision["approved"],
        "feedback": decision.get("feedback"),
    }

# Pause so a human can review the generated technical design
def design_approval_node(state: PipelineState) -> dict:
    decision = interrupt({
        "question": "Approve the technical design?",
        "stage": "Design",
        "data": state["design"],
    })

    # Save the review decision and any requested changes
    return {
        "approved": decision["approved"],
        "feedback": decision.get("feedback"),
    }


# Choose whether to finish this stage or regenerate the design
def route_after_design_review(state: PipelineState) -> str:
    if state["approved"]:
        return "approved"

    return "revise"

# Choose whether to finish this stage or regenerate the BRD
def route_after_requirements_review(state: PipelineState) -> str:
    if state["approved"]:
        return "approved"

    return "revise"

# Pause so a human can review the implementation plan
def dev_approval_node(state: PipelineState) -> dict:
    decision = interrupt({
        "question": "Approve the implementation plan?",
        "stage": "Development Plan",
        "data": state["dev_output"],
    })

    # Save the decision and any requested changes
    return {
        "approved": decision["approved"],
        "feedback": decision.get("feedback"),
    }


# Choose whether to finish this stage or regenerate the plan
def route_after_dev_review(state: PipelineState) -> str:
    if state["approved"]:
        return "approved"

    return "revise"


# Pause so a human can review the generated files
def codegen_approval_node(state: PipelineState) -> dict:
    decision = interrupt({
        "question": "Approve the generated code?",
        "stage": "Generated Code",
        "data": state["codegen_output"],
    })

    # Save the review decision and any requested changes
    return {
        "approved": decision["approved"],
        "feedback": decision.get("feedback"),
    }


# Choose whether to finish this stage or regenerate the code
def route_after_codegen_review(state: PipelineState) -> str:
    if state["approved"]:
        return "approved"

    return "revise"

# Pause so a human can review the QA report
def qa_approval_node(state: PipelineState) -> dict:
    decision = interrupt({
        "question": "Approve the QA results?",
        "stage": "QA",
        "data": state["qa_output"],
    })

    # Save the decision and any instructions for code changes
    return {
        "approved": decision["approved"],
        "feedback": decision.get("feedback"),
    }


# Choose whether to finish this workflow version or revise the code
def route_after_qa_review(state: PipelineState) -> str:
    if state["approved"]:
        return "approved"

    return "revise"

# Create the workflow using the shared state structure
graph_builder = StateGraph(PipelineState)

# Register each workflow step
graph_builder.add_node("requirements", requirements_node)
graph_builder.add_node("requirements_review", requirements_approval_node)
graph_builder.add_node("design", design_node)
graph_builder.add_node("design_review", design_approval_node)
graph_builder.add_node("dev", dev_node)
graph_builder.add_node("dev_review", dev_approval_node)
graph_builder.add_node("codegen", codegen_node)
graph_builder.add_node("codegen_review", codegen_approval_node)
graph_builder.add_node("qa", qa_node)
graph_builder.add_node("qa_review", qa_approval_node)
graph_builder.add_node("deploy", deploy_node)

# Start with Requirements and pause for review
graph_builder.add_edge(START, "requirements")
graph_builder.add_edge("requirements", "requirements_review")

# Approved requirements move to Design; rejected ones are regenerated
graph_builder.add_conditional_edges(
    "requirements_review",
    route_after_requirements_review,
    {
        "approved": "design",
        "revise": "requirements",
    },
)

# Generate Design and pause for review
graph_builder.add_edge("design", "design_review")

# Approved Design moves to Development Planning
graph_builder.add_conditional_edges(
    "design_review",
    route_after_design_review,
    {
        "approved": "dev",
        "revise": "design",
    },
)

# Generate the Development Plan and pause for review
graph_builder.add_edge("dev", "dev_review")

# Approved plan moves to Code Generation
graph_builder.add_conditional_edges(
    "dev_review",
    route_after_dev_review,
    {
        "approved": "codegen",
        "revise": "dev",
    },
)

# Generate files and pause for code review
graph_builder.add_edge("codegen", "codegen_review")

# Approved code moves to QA; rejected code is regenerated
graph_builder.add_conditional_edges(
    "codegen_review",
    route_after_codegen_review,
    {
        "approved": "qa",
        "revise": "codegen",
    },
)

# Retry code generation when QA finds critical issues; otherwise, send the report for human review
graph_builder.add_conditional_edges(
    "qa",
    qa_result_router,
    {
        "codegen": "codegen",
        "qa_review": "qa_review",
    },
)

# Approved QA ends this workflow version; rejection returns to Code Generation
graph_builder.add_conditional_edges(
    "qa_review",
    route_after_qa_review,
    {
        "approved": "deploy",
        "revise": "codegen",
    },
)

graph_builder.add_edge("deploy", END)

# Save workflow state so it can resume after human review
connection = sqlite3.connect(
    "checkpoints.db",
    check_same_thread=False,
)
checkpointer = SqliteSaver(connection)

# Compile the graph with checkpointing enabled
graph = graph_builder.compile(checkpointer=checkpointer)


def prepare_optional_codebase() -> tuple[dict | None, str | None]:
    """Optionally scan a project folder or ZIP and save it for Code Generation."""
    source_path = input(
        "Path to an existing project folder or ZIP "
        "(press Enter to skip): "
    ).strip()

    # No path means this is a from-scratch request.
    if not source_path:
        return None, None

    path = Path(source_path)

    if path.is_dir():
        context = scan_codebase(str(path))
    elif path.is_file() and path.suffix.lower() == ".zip":
        context = extract_and_scan(path.read_bytes())
    else:
        raise ValueError("Enter a project folder path or a .zip file path.")

    # Give this uploaded/scanned project an ID so its files can be found later.
    codebase_id = uuid4().hex[:8]

    # Save the project map and source-file contents separately.
    save_codebase_context(codebase_id, context)
    save_codebase_files(codebase_id, context["file_full_contents"])

    print(f"Scanned {len(context['file_tree'])} project files.")
    return context, codebase_id

# Run the requirements workflow from the terminal
if __name__ == "__main__":
    user_request = input("Describe your business requirement: ").strip()

    if not user_request:
        raise SystemExit("No request entered.")

    # A thread ID lets LangGraph find this run's saved state when resuming
    thread_id = str(uuid.uuid4())
    config = {"configurable": {"thread_id": thread_id}}

    codebase_context, codebase_id = prepare_optional_codebase()

    # Start the workflow; it pauses when it reaches the review interrupt
    result = graph.invoke(
        {"user_request": user_request,
         "codebase_context": codebase_context,
        "codebase_id": codebase_id,},
        config=config,
    )

    # Handle each review pause until the stage is approved
    while "__interrupt__" in result:
        review = result["__interrupt__"][0].value

        print(f"\nApproval needed: {review['stage']}")
        print(json.dumps(review["data"], indent=2))

        answer = input("\nApprove this? (yes/no): ").strip().lower()

        if answer == "yes":
            resume_value = {
                "approved": True,
                "feedback": None,
            }
        else:
            feedback = input("What should change? ").strip()
            resume_value = {
                "approved": False,
                "feedback": feedback,
            }

        # Resume this same workflow at the paused review step
        result = graph.invoke(
            Command(resume=resume_value),
            config=config,
        )

    print("\n Pipeline complete.")
    print(json.dumps(result["brd"], indent=2))

    print("Deployment result:")
    print(json.dumps(result.get("deploy_output"), indent=2))

    