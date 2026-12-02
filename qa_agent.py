# Tools for checking generated files and reviewing them with Gemini
import ast
import json
from dotenv import load_dotenv
from google import genai
from google.genai import types
from jinja2 import Environment, TemplateSyntaxError
from pyflakes.checker import Checker

# Load settings such as GEMINI_API_KEY from the .env file
load_dotenv()

# Create the Gemini client for the semantic review stage
client = genai.Client()


# Define the structure returned by the QA review
QA_SCHEMA = {
    "type": "object",
    "properties": {
        "overall_status": {
            "type": "string",
            "enum": ["pass", "fail"]
        },
        "issues": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "file": {"type": "string"},
                    "severity": {
                        "type": "string",
                        "enum": ["critical", "warning"]
                    },
                    "description": {"type": "string"}
                },
                "required": ["file", "severity", "description"]
            }
        },
        "test_case_results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "test_case_id": {"type": "string"},
                    "satisfied": {"type": "boolean"},
                    "notes": {"type": "string"}
                },
                "required": ["test_case_id", "satisfied", "notes"]
            }
        }
    },
    "required": [
        "overall_status",
        "issues",
        "test_case_results"
    ]
}


# Tell Gemini what to look for during its semantic code review
QA_SYSTEM_PROMPT = """You are a senior code reviewer checking generated files
before they move toward deployment.

You will receive the full contents of all generated files together.
Focus on real correctness problems that can be found by comparing files, such as:
- A page uses a field that the backend model does not define.
- A route or URL used in one file does not match the route defined elsewhere.
- One file depends on a function, field, or table that is not defined in the files.

Do not flag style preferences. Do not recheck syntax; deterministic checks
handle that separately.

Use "critical" for an issue likely to cause broken or visibly incorrect behavior.
Use "warning" for something risky that a human should review.

If acceptance test cases are provided, report a result for every supplied case.
Do not invent test cases. If none are provided, return an empty
test_case_results list.

If you find no issues, return overall_status "pass" and an empty issues list."""

# Check whether a generated file has valid syntax
def check_syntax(path: str, content: str) -> dict:
    """Parse supported file types without running the code."""

    # Python's parser reports syntax errors in Python files
    if path.endswith(".py"):
        try:
            ast.parse(content)
            return {"valid": True, "error": None}
        except SyntaxError as error:
            return {
                "valid": False,
                "error": f"Python syntax error: {error}",
            }

    # Jinja2's parser checks template syntax in HTML files
    if path.endswith(".html"):
        try:
            Environment().parse(content)
            return {"valid": True, "error": None}
        except TemplateSyntaxError as error:
            return {
                "valid": False,
                "error": f"Jinja2 template syntax error: {error}",
            }

    # Skip syntax checking for file types this function doesn't support
    return {"valid": True, "error": None}

# Treat these Pyflakes findings as serious correctness issues
LINT_CRITICAL_TYPES = {
    "UndefinedName",
    "UndefinedLocal",
    "UndefinedExport",
    "DuplicateArgument",
}


# Check Python files for likely coding mistakes
def check_lint(path: str, content: str) -> list[dict]:
    """Return Pyflakes findings for a Python file."""

    # Pyflakes checks Python, so skip other file types
    if not path.endswith(".py"):
        return []

    try:
        syntax_tree = ast.parse(content)
    except SyntaxError:
        # Syntax errors are already reported by check_syntax()
        return []

    checker = Checker(syntax_tree, filename=path)
    issues = []

    for message in checker.messages:
        issue_type = message.__class__.__name__
        severity = (
            "critical"
            if issue_type in LINT_CRITICAL_TYPES
            else "warning"
        )

        issues.append({
            "file": path,
            "severity": severity,
            "description": (
                f"Pyflakes ({issue_type}): "
                f"{message.message % message.message_args}"
            ),
        })

    return issues

# Run the syntax check on every successfully generated file
def run_syntax_checks(codegen_output: list[dict]) -> list[dict]:
    """Return generated-file results with syntax-check results attached."""

    results = []

    for file_result in codegen_output:
        # Keep generation failures; there is no file content to parse
        if file_result.get("status") != "ok":
            results.append(file_result)
            continue

        syntax_result = check_syntax(
            file_result["path"],
            file_result["updated_content"],
        )

        # Preserve the code-generation result and add the syntax finding
        results.append({
            **file_result,
            "syntax": syntax_result,
        })

    return results

# Ask Gemini to review valid generated files for cross-file issues
def generate_semantic_review(
    files_for_review: list[dict],
    test_cases: list[dict] | None = None,
) -> dict:
    """Review how the generated files work together."""

    # If there are no valid files to review, return an empty passing report
    if not files_for_review:
        return {
            "overall_status": "pass",
            "issues": [],
            "test_case_results": [],
        }

    # Give Gemini the full contents of each file, labeled by path
    files_text = "\n\n".join(
        f"--- {file['path']} ---\n{file['updated_content']}"
        for file in files_for_review
    )
    contents = f"Here are the generated files:\n\n{files_text}"

    # Include acceptance criteria when the pipeline provides them
    if test_cases:
        test_case_text = "\n".join(
            f"- [{case['id']}] Given {case['given']}, "
            f"when {case['when']}, then {case['then']}"
            for case in test_cases
        )
        contents += f"\n\nAcceptance test cases:\n{test_case_text}"

    # Request a structured QA report
    response = client.models.generate_content(
        model="gemini-3.8-flash",
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=QA_SYSTEM_PROMPT,
            response_mime_type="application/json",
            response_schema=QA_SCHEMA,
            http_options=types.HttpOptions(timeout=60_000),
        ),
    )

    if not response.text:
        raise ValueError("Gemini returned an empty QA review.")

    return json.loads(response.text)

# Run the syntax, lint, and cross-file review checks together
def run_qa(
    codegen_output: list[dict],
    test_cases: list[dict] | None = None,
) -> dict:
    """Return one QA report for all generated files."""

    # First, check syntax and keep those results with each file
    checked_files = run_syntax_checks(codegen_output)

    # Turn syntax errors into QA issues
    syntax_issues = [
        {
            "file": file["path"],
            "severity": "critical",
            "description": file["syntax"]["error"],
        }
        for file in checked_files
        if file.get("syntax") and not file["syntax"]["valid"]
    ]

    # Only files that generated successfully and parsed can go to later checks
    valid_files = [
        file for file in checked_files
        if file.get("status") == "ok"
        and file.get("syntax", {}).get("valid", True)
    ]

    # Run Pyflakes on each valid Python file
    lint_issues = []
    for file in valid_files:
        lint_issues.extend(
            check_lint(file["path"], file["updated_content"])
        )

    # Ask Gemini to review the files together
    semantic_result = generate_semantic_review(
        valid_files,
        test_cases=test_cases,
    )

    # Unsatisfied acceptance cases count as critical issues
    test_case_issues = [
        {
            "file": "acceptance test cases",
            "severity": "critical",
            "description": (
                f"[{result['test_case_id']}] not satisfied: "
                f"{result['notes']}"
            ),
        }
        for result in semantic_result.get("test_case_results", [])
        if not result.get("satisfied", True)
    ]

    # Combine findings from all QA checks
    all_issues = (
        syntax_issues
        + lint_issues
        + semantic_result.get("issues", [])
        + test_case_issues
    )

    # Critical issues fail QA; warnings remain visible for review
    overall_status = (
        "fail"
        if any(issue["severity"] == "critical" for issue in all_issues)
        else "pass"
    )

    return {
        "overall_status": overall_status,
        "issues": all_issues,
        "test_case_results": semantic_result.get("test_case_results", []),
        "files_checked": [
            file["path"]
            for file in checked_files
            if file.get("status") == "ok"
        ],
    }