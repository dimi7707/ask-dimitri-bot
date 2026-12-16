import logging

from app.core.prompts import IN_SCOPE_LABEL, OUT_OF_SCOPE_LABEL, SCOPE_CLASSIFIER_PROMPT, SYSTEM_PROMPT
from app.integrations.generation.base import GenerationProvider
from app.integrations.vector_store.base import RetrievedChunk

logger = logging.getLogger(__name__)


def generate_answer(
    question: str,
    chunks: list[RetrievedChunk],
    *,
    provider: GenerationProvider,
) -> str:
    """Answer `question` grounded in `chunks`, which the provider passes as delimited context."""
    return provider.generate(
        system_prompt=SYSTEM_PROMPT,
        question=question,
        context=[chunk.chunk_text for chunk in chunks],
    )


def classify_scope(question: str, *, provider: GenerationProvider) -> bool:
    """Return whether `question` is about Dimitri's professional profile.

    Runs before retrieval so off-topic questions are declined without touching the vector store.
    An unrecognized classifier answer is treated as in-scope: the similarity threshold still
    guards the response, so ambiguity should not cost a legitimate question its answer.
    """
    verdict = provider.generate(system_prompt=SCOPE_CLASSIFIER_PROMPT, question=question, context=[])
    normalized_verdict = verdict.strip().upper()
    if normalized_verdict not in (OUT_OF_SCOPE_LABEL, IN_SCOPE_LABEL):
        # Length only: the verdict is unbounded model output and can echo the question back, and a log
        # line must never carry the question (adb-005 AC-5; amends adb-003's raw-verdict logging).
        logger.warning("classify_scope received an unrecognized verdict (%d characters)", len(verdict))
    return normalized_verdict != OUT_OF_SCOPE_LABEL
