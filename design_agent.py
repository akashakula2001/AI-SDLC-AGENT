# Load configuration and prepare the Gemini client
from dotenv import load_dotenv
from google import genai
from google.genai import types
import json

# Load settings such as GEMINI_API_KEY from the .env file
load_dotenv()

# Create the client that will send design requests to Gemini
client = genai.Client()

# Define the structure the Design Agent should return
DESIGN_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "architecture_overview": {"type": "string"},
        "components": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "responsibility": {"type": "string"},
                    "addresses_requirement_ids": {
                        "type": "array",
                        "items": {"type": "string"}
                    }
                },
                "required": [
                    "name",
                    "responsibility",
                    "addresses_requirement_ids"
                ]
            }
        },
        "data_model": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "entity": {"type": "string"},
                    "key_fields": {
                        "type": "array",
                        "items": {"type": "string"}
                    }
                },
                "required": ["entity", "key_fields"]
            }
        },
        "tech_stack_suggestions": {
            "type": "array",
            "items": {"type": "string"}
        },
        "design_risks": {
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
        "architecture_overview",
        "components",
        "data_model",
        "tech_stack_suggestions",
        "design_risks",
        "open_questions"
    ]
}

# Tell Gemini how to turn an approved BRD into a technical design
DESIGN_SYSTEM_PROMPT = """You are a Solutions Architect.

You will receive an approved Business Requirements Document (BRD) as JSON.
Create a technical design that addresses its functional requirements.

Rules:
- Every functional requirement marked "Must" must be addressed by at least one component.
- Use the exact requirement IDs from the BRD in addresses_requirement_ids.
- Do not silently assume a technology, database, platform, or existing system.
  Put possible choices in tech_stack_suggestions and unresolved decisions in
  open_questions.
- List technical risks such as security, performance, scalability, and
  integration complexity in design_risks.
- Keep the architecture overview concise. Describe the shape of the solution,
  not implementation details."""

# Convert an approved BRD into structured technical design data
def generate_design_json(
    brd_data: dict,
    feedback: str | None = None,
    codebase_context: dict | None = None
    
) -> dict:
    """Generate a technical design based on a structured BRD."""

    # Turn the BRD dictionary into readable JSON for Gemini
    brd_as_text = json.dumps(brd_data, indent=2)

    # Make the approved BRD the main input to the Design Agent
    contents = f"Here is the approved BRD:\n\n{brd_as_text}"

    # Include reviewer feedback if this design is being revised
    if feedback:
        contents += (
            f"\n\nReviewer feedback: {feedback}\n"
            "Regenerate the design and incorporate this feedback."
        )

    # Give the Design Agent the project's structure, if one was provided.
    if codebase_context:
        file_tree = "\n".join(codebase_context["file_tree"][:50])
        contents += (
            "\n\nThis feature is being added to an existing codebase."
            f"\nHere are some of its file paths:\n{file_tree}"
            "\nDesign components that fit the existing structure and naming "
            "implied by these paths. The source code is not included here."
        )

    # Ask Gemini to create a design that follows our schema
    response = client.models.generate_content(
        model="gemini-3.8-flash",
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=DESIGN_SYSTEM_PROMPT,
            response_mime_type="application/json",
            response_schema=DESIGN_SCHEMA,
        ),
    )

    # Check that Gemini returned content, then parse its JSON
    if not response.text:
        raise ValueError("Gemini returned an empty design response.")

    return json.loads(response.text)