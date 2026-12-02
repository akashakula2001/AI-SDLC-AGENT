# Load configuration and connect to Gemini
from dotenv import load_dotenv
from google import genai
from google.genai import types
import json

# Load settings such as GEMINI_API_KEY from the .env file
load_dotenv()

# Create the Gemini client; it reads GEMINI_API_KEY from the environment
client = genai.Client()


# Define the structure the Requirements Agent should return
BRD_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "executive_summary": {"type": "string"},
        "business_objectives": {
            "type": "array",
            "items": {"type": "string"}
        },
        "in_scope": {
            "type": "array",
            "items": {"type": "string"}
        },
        "out_of_scope": {
            "type": "array",
            "items": {"type": "string"}
        },
        "functional_requirements": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "description": {"type": "string"},
                    "priority": {
                        "type": "string",
                        "enum": ["Must", "Should", "Could"]
                    }
                },
                "required": ["id", "description", "priority"]
            }
        },
        "assumptions": {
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
        "executive_summary",
        "business_objectives",
        "in_scope",
        "out_of_scope",
        "functional_requirements",
        "assumptions",
        "open_questions"
    ]
}


# Tell the model how to analyze a business request
SYSTEM_PROMPT = """You are a Business Requirements Analyst.

Turn the user's business request into a clear draft Business Requirements
Document (BRD).

Include:
- Executive summary
- Business objectives
- In-scope and out-of-scope items
- Functional requirements with IDs and priorities
- Assumptions
- Open questions

Do not invent facts. If information is unclear, record it as an open
question instead of guessing."""


def generate_brd_json(
    user_request: str,
    codebase_context: dict | None = None,
) -> dict:
    """Generate a structured BRD from a request and optional project context."""

    # The business request is the main content sent to Gemini.
    contents = user_request

    # Add up to 50 project paths as context, if a project was provided.
    if codebase_context:
        file_tree = "\n".join(codebase_context["file_tree"][:50])
        contents += (
            "\n\nThis feature is being added to an existing codebase."
            f"\nHere are some of its file paths:\n{file_tree}"
            "\nUse this structure as context. Do not assume the feature "
            "must be built from scratch."
        )

    # Ask Gemini to create a BRD that follows our schema.
    response = client.models.generate_content(
        model="gemini-3.8-flash",
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            response_mime_type="application/json",
            response_schema=BRD_SCHEMA,
        ),
    )

    # Make sure Gemini returned content before trying to parse it.
    if not response.text:
        raise ValueError("Gemini returned an empty response.")

    # Convert the JSON text into a Python dictionary for the pipeline.
    return json.loads(response.text)


# Run the Requirements Agent when this file is executed directly
if __name__ == "__main__":
    user_request = input("Describe the feature or business need: ").strip()

    if not user_request:
        raise SystemExit("No request entered.")

    # Generate the BRD and display it in readable JSON format
    brd = generate_brd_json(user_request)
    print(json.dumps(brd, indent=2))