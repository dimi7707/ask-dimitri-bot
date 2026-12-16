import logging
from types import SimpleNamespace

import pytest

from app.core.prompts import SCOPE_CLASSIFIER_PROMPT, SYSTEM_PROMPT
from app.integrations.generation.bedrock_provider import BedrockGenerationProvider, EmptyGenerationError
from app.integrations.vector_store.base import RetrievedChunk
from app.services.generation import classify_scope, generate_answer

QUESTION = "¿Qué stack maneja Dimitri?"


class FakeGenerationProvider:
    def __init__(self, answer: str = "Dimitri trabaja con Python y AWS."):
        self._answer = answer
        self.calls: list[dict] = []

    def generate(self, system_prompt: str, question: str, context: list[str]) -> str:
        self.calls.append({"system_prompt": system_prompt, "question": question, "context": context})
        return self._answer


def _chunk(text: str) -> RetrievedChunk:
    return RetrievedChunk(chunk_text=text, score=0.9, document_id="doc-1")


def test_generate_answer_returns_the_provider_answer():
    provider = FakeGenerationProvider(answer="Trabaja con Python, FastAPI y AWS.")

    answer = generate_answer(QUESTION, [_chunk("Python, FastAPI y AWS")], provider=provider)

    assert answer == "Trabaja con Python, FastAPI y AWS."


def test_generate_answer_uses_the_shared_system_prompt():
    provider = FakeGenerationProvider()

    generate_answer(QUESTION, [_chunk("Python")], provider=provider)

    assert provider.calls[0]["system_prompt"] == SYSTEM_PROMPT
    assert provider.calls[0]["question"] == QUESTION


def test_generate_answer_passes_the_retrieved_chunk_texts_as_context_in_order():
    provider = FakeGenerationProvider()
    chunks = [_chunk("mas relevante"), _chunk("menos relevante")]

    generate_answer(QUESTION, chunks, provider=provider)

    assert provider.calls[0]["context"] == ["mas relevante", "menos relevante"]


def test_generate_answer_without_chunks_passes_an_empty_context():
    provider = FakeGenerationProvider()

    generate_answer(QUESTION, [], provider=provider)

    assert provider.calls[0]["context"] == []


def test_classify_scope_accepts_a_question_the_classifier_marks_in_scope():
    provider = FakeGenerationProvider(answer="IN_SCOPE")

    assert classify_scope(QUESTION, provider=provider) is True
    assert provider.calls[0]["system_prompt"] == SCOPE_CLASSIFIER_PROMPT


def test_classify_scope_rejects_a_question_the_classifier_marks_out_of_scope():
    provider = FakeGenerationProvider(answer="OUT_OF_SCOPE")

    assert classify_scope("¿Cuál es la capital de Francia?", provider=provider) is False


def test_classify_scope_tolerates_surrounding_whitespace_and_casing():
    provider = FakeGenerationProvider(answer="  out_of_scope\n")

    assert classify_scope("¿Cuál es la capital de Francia?", provider=provider) is False


def test_classify_scope_never_sends_document_context_to_the_classifier():
    provider = FakeGenerationProvider(answer="IN_SCOPE")

    classify_scope(QUESTION, provider=provider)

    assert provider.calls[0]["context"] == []


def test_classify_scope_falls_back_to_in_scope_on_an_unexpected_classifier_answer():
    """The similarity threshold is the real backstop, so ambiguity must not silently drop a valid question."""
    provider = FakeGenerationProvider(answer="no estoy seguro")

    assert classify_scope(QUESTION, provider=provider) is True


def test_classify_scope_logs_that_the_verdict_was_unrecognized_and_its_length(caplog):
    provider = FakeGenerationProvider(answer="no estoy seguro")

    with caplog.at_level(logging.WARNING):
        classify_scope(QUESTION, provider=provider)

    assert "unrecognized verdict" in caplog.text
    assert "(15 characters)" in caplog.text


def test_unrecognized_verdict_logs_only_its_length(caplog):
    """The model can echo the question as its verdict; the log must carry neither the echo nor a prefix."""
    provider = FakeGenerationProvider(answer=QUESTION)

    with caplog.at_level(logging.WARNING):
        classify_scope(QUESTION, provider=provider)

    assert QUESTION not in caplog.text
    assert QUESTION[:10] not in caplog.text
    assert f"({len(QUESTION)} characters)" in caplog.text


def test_classify_scope_does_not_log_an_explicit_in_scope_verdict(caplog):
    provider = FakeGenerationProvider(answer="IN_SCOPE")

    with caplog.at_level(logging.WARNING):
        classify_scope(QUESTION, provider=provider)

    assert caplog.text == ""


def test_classify_scope_does_not_log_an_explicit_out_of_scope_verdict(caplog):
    provider = FakeGenerationProvider(answer="OUT_OF_SCOPE")

    with caplog.at_level(logging.WARNING):
        classify_scope(QUESTION, provider=provider)

    assert caplog.text == ""


def test_classify_scope_log_never_contains_the_question_text(caplog):
    provider = FakeGenerationProvider(answer="no estoy seguro")

    with caplog.at_level(logging.WARNING):
        classify_scope(QUESTION, provider=provider)

    assert QUESTION not in caplog.text


class _ChatModelReturning:
    def __init__(self, content: object):
        self._content = content

    def invoke(self, messages):
        return SimpleNamespace(content=self._content)


def _real_provider_returning(content: object) -> BedrockGenerationProvider:
    """The real Bedrock provider over a fake chat model, so the content-shape handling is in the path."""
    return BedrockGenerationProvider(
        model_id="anthropic.claude-test",
        region="us-east-1",
        connect_timeout=1,
        read_timeout=2,
        max_attempts=3,
        chat_model=_ChatModelReturning(content),
    )


def _blocks(text: str) -> list[dict]:
    return [{"type": "thinking", "thinking": "..."}, {"type": "text", "text": text}]


def test_generate_answer_returns_the_same_answer_for_list_content_as_for_str_content():
    answer = "Trabaja con Python, FastAPI y AWS."

    from_str = generate_answer(QUESTION, [_chunk("x")], provider=_real_provider_returning(answer))
    from_blocks = generate_answer(QUESTION, [_chunk("x")], provider=_real_provider_returning(_blocks(answer)))

    assert from_blocks == from_str == answer


@pytest.mark.parametrize(
    ("verdict", "expected"),
    [("OUT_OF_SCOPE", False), ("IN_SCOPE", True), ("  out_of_scope\n", False)],
)
def test_classify_scope_gives_the_same_verdict_for_list_content_as_for_str_content(verdict, expected):
    from_str = classify_scope(QUESTION, provider=_real_provider_returning(verdict))
    from_blocks = classify_scope(QUESTION, provider=_real_provider_returning(_blocks(verdict)))

    assert from_blocks is from_str is expected


def test_classify_scope_fails_on_a_response_with_no_text_instead_of_falling_back_to_in_scope(caplog):
    provider = _real_provider_returning([{"type": "thinking", "thinking": "..."}])

    with caplog.at_level(logging.WARNING), pytest.raises(EmptyGenerationError):
        classify_scope(QUESTION, provider=provider)

    assert "unrecognized verdict" not in caplog.text


def test_generate_answer_fails_on_a_response_with_no_text():
    with pytest.raises(EmptyGenerationError):
        generate_answer(QUESTION, [_chunk("x")], provider=_real_provider_returning(""))


def test_classify_scope_keeps_the_in_scope_fallback_and_warning_for_a_non_blank_unrecognized_verdict(caplog):
    with caplog.at_level(logging.WARNING):
        result = classify_scope(QUESTION, provider=_real_provider_returning(_blocks("MAYBE")))

    assert result is True
    assert "unrecognized verdict" in caplog.text
    assert "(5 characters)" in caplog.text
    assert "MAYBE" not in caplog.text
