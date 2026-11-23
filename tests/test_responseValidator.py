import pytest

from app.responseValidator import ValidationFailure, cli_schema, load_schema, validate_lesson
from tests.conftest import lesson


def test_valid_solved_lesson():
    out = validate_lesson(lesson())
    assert out["status"] == "solved" and len(out["steps"]) == 3


@pytest.mark.parametrize("status", ["ambiguous", "unreadable", "not_math"])
def test_non_solved_statuses_strip_answers(status):
    out = validate_lesson(lesson(status=status, message="Please show one problem."))
    assert out["steps"] == [] and out["finalAnswerLatex"] == "" and out["commonMistake"] == ""
    assert out["message"] == "Please show one problem."


def test_non_solved_without_message_rejected_by_schema():
    with pytest.raises(ValidationFailure):
        validate_lesson(lesson(status="unreadable", message=""))


@pytest.mark.parametrize("mutate", [
    lambda d: d.update(status="error"),               # app-only status, model may not return it
    lambda d: d.update(status="maybe"),
    lambda d: d.update(extra="nope"),
    lambda d: d.pop("finalAnswerLatex"),
    lambda d: d.update(steps=[]),                     # solved needs steps
    lambda d: d.update(finalAnswerLatex=""),          # solved needs an answer
    lambda d: d.update(problemLatex=""),
    lambda d: d.update(steps=[{"title": "a", "explanation": "b", "latex": "c"}] * 13),
    lambda d: d.update(problemText="x" * 1001),
    lambda d: d["steps"][0].update(html="<b>x</b>"),
    lambda d: d["steps"][0].update(title=""),
    lambda d: d["steps"][0].update(title="   "),
])
def test_invalid_lessons_rejected(mutate):
    import copy
    d = copy.deepcopy(lesson())
    mutate(d)
    with pytest.raises(ValidationFailure):
        validate_lesson(d)


@pytest.mark.parametrize("bad", [None, [], "solved", 42])
def test_non_object(bad):
    with pytest.raises(ValidationFailure):
        validate_lesson(bad)


def test_cli_schema_has_no_conditionals():
    s = cli_schema()
    assert "allOf" not in s and "$schema" not in s
    assert "allOf" in load_schema()  # Python side still enforces them
