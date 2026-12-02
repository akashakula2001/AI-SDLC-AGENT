# Load configuration and prepare the Gemini client
from dotenv import load_dotenv
from google import genai
from google.genai import types
import json
from db import get_codebase_file

# Load settings such as GEMINI_API_KEY from the .env file
load_dotenv()

# Create the client that will send planning requests to Gemini
client = genai.Client()


# Define the structure the Development Planning Agent should return
DEV_PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "summary": {"type": "string"},
        "files": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "purpose": {"type": "string"},
                    "implements_component": {"type": "string"},
                    "key_functions_or_classes": {
                        "type": "array",
                        "items": {"type": "string"}
                    }
                },
                "required": [
                    "path",
                    "purpose",
                    "implements_component",
                    "key_functions_or_classes"
                ]
            }
        },
        "dependencies": {
            "type": "array",
            "items": {"type": "string"}
        },
        "implementation_risks": {
            "type": "array",
            "items": {"type": "string"}
        },
        "open_questions": {
            "type": "array",
            "items": {"type": "string"}
        }
    },
    "required": [
        "title",
        "summary",
        "files",
        "dependencies",
        "implementation_risks",
        "open_questions"
    ]
}

# Tell Gemini to create an implementation plan, not write the code
DEV_SYSTEM_PROMPT = """You are a senior software engineer creating an
implementation plan from an approved technical design.

Rules:
- Do not write actual code. Describe the files to create or change,
  their purpose, and the functions or classes they should contain.
- For each file, use the exact design component name it implements.
- List dependencies implied by the design's technology suggestions.
  Do not add unrelated dependencies.
- Focus implementation risks on development concerns, such as integration
  complexity and tricky edge cases.
- Put unresolved implementation details in open_questions instead of guessing."""

# Turn an approved technical design into a proposed implementation plan
def generate_dev_plan_json(
    design_data: dict,
    feedback: str | None = None
) -> dict:
    """Generate a file-by-file implementation plan from a technical design."""

    # Turn the design dictionary into readable JSON for Gemini
    design_as_text = json.dumps(design_data, indent=2)

    # Make the approved design the main input to this agent
    contents = f"Here is the approved technical design:\n\n{design_as_text}"

    # Include reviewer feedback if the plan is being revised
    if feedback:
        contents += (
            f"\n\nReviewer feedback: {feedback}\n"
            "Regenerate the implementation plan and incorporate this feedback."
        )

    # Ask Gemini for a plan that matches our schema
    response = client.models.generate_content(
        model="gemini-3.8-flash",
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=DEV_SYSTEM_PROMPT,
            response_mime_type="application/json",
            response_schema=DEV_PLAN_SCHEMA,
            http_options=types.HttpOptions(timeout=60_000),
        ),
    )

    # Make sure Gemini returned content, then parse its JSON
    if not response.text:
        raise ValueError("Gemini returned an empty implementation plan.")

    return json.loads(response.text)

# Define the structure of the acceptance cases Gemini should return
TEST_CASE_SCHEMA = {
    "type": "object",
    "properties": {
        "test_cases": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "given": {"type": "string"},
                    "when": {"type": "string"},
                    "then": {"type": "string"},
                },
                "required": ["id", "given", "when", "then"],
            },
        }
    },
    "required": ["test_cases"],
}


TEST_CASE_SYSTEM_PROMPT = """You are a QA engineer writing acceptance test
cases from a feature request and its approved technical design.

Rules:
- Write 3 to 6 useful cases in Given/When/Then form.
- Cover the feature's requested behavior.
- Do not add requirements or edge cases that were not requested.
- Describe outcomes a person could verify by inspecting the feature.
- These cases will be evaluated by reading code; they will not be executed.
"""


def generate_test_cases(
    user_request: str,
    design_data: dict,
) -> list[dict]:
    """Generate acceptance cases for QA to compare against the code."""

    design_text = json.dumps(design_data, indent=2)

    contents = (
        f"Original feature request:\n{user_request}\n\n"
        f"Approved technical design:\n{design_text}"
    )

    response = client.models.generate_content(
        model="gemini-3.8-flash",
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=TEST_CASE_SYSTEM_PROMPT,
            response_mime_type="application/json",
            response_schema=TEST_CASE_SCHEMA,
            http_options=types.HttpOptions(timeout=60_000),
        ),
    )

    if not response.text:
        raise ValueError("Gemini returned no acceptance test cases.")

    result = json.loads(response.text)
    return result["test_cases"]

# Define the structure Gemini returns for each generated file
CODE_SCHEMA = {
    "type": "object",
    "properties": {
        "path": {"type": "string"},
        "is_new_file": {"type": "boolean"},
        "updated_content": {"type": "string"}
    },
    "required": [
        "path",
        "is_new_file",
        "updated_content"
    ]
}

# Tell Gemini how to generate each planned file
CODE_SYSTEM_PROMPT = """You are a senior software engineer implementing an
approved development plan.

Rules:
- Return the complete content of one file, not a diff or partial snippet.
- Follow the approved plan and technical design; don't add unrelated features.
- If the file already exists, preserve its existing behavior and style while
  making only the changes required by the plan.
- If the file is new, follow the project conventions provided to you.
- Return data matching the requested schema, with no extra prose."""

# Generate the complete contents for one planned file
def generate_code_for_file(
    file_plan: dict,
    current_content: str | None,
    design_summary: str,
    feedback: str | None = None,
    skill_content: str | None = None,
) -> dict:
    """Generate or update one file according to the approved plan."""

    # Tell Gemini which file to create or update and what it should contain
    contents = (
        f"Design context:\n{design_summary}\n\n"
        f"File to change: {file_plan['path']}\n"
        f"Purpose: {file_plan['purpose']}\n"
        f"Should contain: "
        f"{', '.join(file_plan['key_functions_or_classes'])}\n\n"
    )

    # Include the existing file so Gemini can preserve its current behavior
    if current_content is None:
        contents += (
            "This is a new file. Write it from scratch using the "
            "project conventions provided."
        )
    else:
        contents +=(
            f"\nExisting source code:\n"
            f"```text\n{current_content}\n```\n"
            "Update this file according to the plan and preserve "
            "its other behavior."
        )

    # Include optional project conventions or QA feedback
    if skill_content:
        contents += f"\n\nFollow these project conventions:\n{skill_content}"

    if feedback:
        contents += f"\n\nAddress these review or QA issues:\n{feedback}"

    # Ask Gemini to return the file details in the required structure
    response = client.models.generate_content(
        model="gemini-3.8-flash",
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=CODE_SYSTEM_PROMPT,
            response_mime_type="application/json",
            response_schema=CODE_SCHEMA,
            http_options=types.HttpOptions(timeout=120_000),
        ),
    )

    if not response.text:
        raise ValueError(
            f"Gemini returned an empty response for {file_plan['path']}."
        )

    return json.loads(response.text)


# Generate code for every file listed in the approved plan
def generate_all_code(
    dev_plan: dict,
    design_data: dict,
    codebase_id: str | None = None,
    feedback: str | None = None,
    skill_content: str | None = None,
    previous_codegen_output: list[dict] | None = None,
) -> list[dict]:
    """Generate each planned file, using prior retry output when available."""

    # Index successful files from the previous attempt by their path.
    previous_content_by_path = {}

    if previous_codegen_output:
        for previous_file in previous_codegen_output:
            if (
                previous_file.get("status") == "ok"
                and previous_file.get("updated_content") is not None
            ):
                previous_content_by_path[previous_file["path"]] = (
                    previous_file["updated_content"]
                )

    # Give each file-generation call the overall design context.
    design_summary = (
        f"{design_data['title']}: "
        f"{design_data['architecture_overview']}"
    )

    results = []



    for file_plan in dev_plan["files"]:
        file_path = file_plan["path"]

        try:
            # On a QA retry, revise the last generated version first.
            if file_path in previous_content_by_path:
                current_content = previous_content_by_path[file_path]

            # Otherwise, look for the file in the imported project.
            elif codebase_id:
                current_content = get_codebase_file(codebase_id, file_path)

            # No previous or existing file: generate a new one.
            else:
                current_content = None

            code_result = generate_code_for_file(
                file_plan=file_plan,
                current_content=current_content,
                design_summary=design_summary,
                feedback=feedback,
                skill_content=skill_content,
            )

            results.append({
                **code_result,
                "path": file_path,
                "status": "ok",
            })

        except Exception as error:
            # Keep going if one planned file fails to generate.
            results.append({
                "path": file_path,
                "status": "failed",
                "error": str(error),
            })

    return results