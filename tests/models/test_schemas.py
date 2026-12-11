import pytest
from pydantic import ValidationError

from app.models.schemas import ChatRequest


def test_question_over_500_characters_is_rejected():
    with pytest.raises(ValidationError):
        ChatRequest(question="x" * 501)


def test_question_at_exactly_500_characters_is_accepted():
    request = ChatRequest(question="x" * 500)

    assert len(request.question) == 500


def test_question_well_under_the_limit_is_accepted_and_stripped():
    request = ChatRequest(question="  ¿Qué stack maneja Dimitri?  ")

    assert request.question == "¿Qué stack maneja Dimitri?"
