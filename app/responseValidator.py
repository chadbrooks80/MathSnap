"""Strict validation of the lesson object Claude returns."""
from __future__ import annotations

import copy
import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from app.config import PROJECT_ROOT

SCHEMA_PATH = PROJECT_ROOT / "schemas" / "math_solution.schema.json"
MODEL_STATUSES = ("solved", "ambiguous", "unreadable", "not_math")

DEFAULT_MESSAGES = {
    "ambiguous": "I can see more than one possible problem. Please show one clearly and try again.",
    "unreadable": "I couldn't read the problem clearly. Zoom in and try again.",
    "not_math": "I didn't find a math problem on the screen. Show a math problem and try again.",
}


class ValidationFailure(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


@lru_cache(maxsize=1)
def load_schema(path: Path = SCHEMA_PATH) -> dict[str, Any]:
    schema = json.loads(path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return schema


def cli_schema() -> dict[str, Any]:
    """Schema sent to the Claude CLI.

    The API's structured-output feature rejects if/then conditionals, so the
    status-specific rules (allOf) are enforced only on the Python side.
    """
    schema = copy.deepcopy(load_schema())
    schema.pop("allOf", None)
    return schema


@lru_cache(maxsize=1)
def _validator() -> Draft202012Validator:
    return Draft202012Validator(load_schema())


def validate_lesson(data: Any) -> dict[str, Any]:
    """Validate and normalise a model lesson. Raises ValidationFailure."""
    if not isinstance(data, dict):
        raise ValidationFailure("Claude's answer was not a JSON object.")
    errors = sorted(_validator().iter_errors(data), key=lambda e: list(e.path))
    if errors:
        first = errors[0]
        where = "/".join(str(p) for p in first.path) or "(root)"
        raise ValidationFailure(f"Claude's answer did not match the lesson format at {where}: {first.message[:200]}")

    lesson = copy.deepcopy(data)
    if lesson["status"] == "solved":
        for i, step in enumerate(lesson["steps"]):
            if not step["title"].strip() or not step["explanation"].strip():
                raise ValidationFailure(f"Step {i + 1} is missing its title or explanation.")
        if not lesson["finalAnswerLatex"].strip() or not lesson["problemLatex"].strip():
            raise ValidationFailure("A solved lesson must include the problem and a final answer.")
    else:
        # Never show steps or an answer for a problem the model said it could not solve.
        lesson["steps"] = []
        lesson["finalAnswerLatex"] = ""
        lesson["commonMistake"] = ""
        if not lesson["message"].strip():
            lesson["message"] = DEFAULT_MESSAGES[lesson["status"]]
    return lesson
