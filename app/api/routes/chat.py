from fastapi import APIRouter, Depends, Response

from app.api.deps import get_app_settings, get_embedder, get_generator, get_rate_limiter, get_vector_store
from app.core.config import Settings
from app.core.language import detect_language
from app.core.prompts import NO_INFORMATION_ANSWER, OFF_TOPIC_ANSWER, RATE_LIMIT_ANSWER
from app.integrations.embeddings.base import EmbeddingProvider
from app.integrations.generation.base import GenerationProvider
from app.integrations.rate_limit.base import RateLimitProvider
from app.integrations.vector_store.base import VectorStoreProvider
from app.models.schemas import ChatRequest, ChatResponse, DebugChunk, DebugContext
from app.services.generation import classify_scope, generate_answer
from app.services.question_limit import check_daily_limit
from app.services.request_summary import AnsweredBy, RequestSummary
from app.services.retrieval import RetrievalResult, retrieve

router = APIRouter()


@router.post(
    "/chat",
    response_model=ChatResponse,
    response_model_exclude_none=True,
    responses={
        429: {
            "model": ChatResponse,
            "description": (
                "The daily question limit was reached: `answer` holds a friendly message in the "
                "question's language and `Retry-After` the seconds until the next day. A 429 whose body "
                "is `{\"detail\": ...}` instead means an upstream provider throttled the request."
            ),
        }
    },
)
def chat(
    request: ChatRequest,
    response: Response,
    settings: Settings = Depends(get_app_settings),
    embedder: EmbeddingProvider = Depends(get_embedder),
    vector_store: VectorStoreProvider = Depends(get_vector_store),
    generator: GenerationProvider = Depends(get_generator),
    limiter: RateLimitProvider = Depends(get_rate_limiter),
) -> ChatResponse:
    """Answer a question about Dimitri's professional profile from the ingested documents.

    The daily question limit is checked before anything else costs money: once the day's allowance is
    spent the request is answered with a 429 and no provider is called. A failing counter admits the
    request instead (fail-open, in `check_daily_limit`).

    Two guards run before any context reaches the model: off-topic questions are declined
    without retrieval, and retrievals whose best score misses SIMILARITY_THRESHOLD are answered
    as "no information" without a generation call, so the model can never fill the gap itself.
    """
    question = request.question
    language = detect_language(question)
    summary = RequestSummary(language=language)

    decision = check_daily_limit(limiter)
    if decision is not None and not decision.allowed:
        response.status_code = 429
        response.headers["Retry-After"] = str(decision.retry_after_seconds)
        return _complete(summary, AnsweredBy.RATE_LIMIT, ChatResponse(answer=RATE_LIMIT_ANSWER[language]))

    with summary.stage("classifier"):
        in_scope = classify_scope(question, provider=generator)
    summary.in_scope = in_scope
    if not in_scope:
        return _complete(summary, AnsweredBy.SCOPE_GUARD, ChatResponse(answer=OFF_TOPIC_ANSWER[language]))

    with summary.stage("retrieval"):
        retrieval = retrieve(
            question,
            embedder=embedder,
            vector_store=vector_store,
            top_k=settings.similarity_top_k,
        )
    debug_context = _build_debug_context(retrieval, settings)
    relevant_chunks = [
        chunk for chunk in retrieval.chunks if chunk.score >= settings.similarity_threshold
    ]
    summary.record_retrieval(
        best_score=retrieval.best_score,
        chunks_retrieved=len(retrieval.chunks),
        chunks_over_threshold=len(relevant_chunks),
        similarity_threshold=settings.similarity_threshold,
    )

    if retrieval.best_score < settings.similarity_threshold:
        return _complete(
            summary,
            AnsweredBy.THRESHOLD_GUARD,
            ChatResponse(answer=NO_INFORMATION_ANSWER[language], debug_context=debug_context),
        )

    with summary.stage("generation"):
        answer = generate_answer(question, relevant_chunks, provider=generator)
    return _complete(
        summary, AnsweredBy.GENERATION, ChatResponse(answer=answer, debug_context=debug_context)
    )


def _complete(summary: RequestSummary, answered_by: AnsweredBy, response: ChatResponse) -> ChatResponse:
    """The single exit of a completed request: record which guard answered, emit the summary once.

    A provider failure raises before reaching here, so a failed request logs no summary (the error
    handlers log the failure itself). The daily limit's rejection (adb-010) returns through this too.
    """
    summary.answered_by = answered_by
    summary.emit()
    return response


def _build_debug_context(retrieval: RetrievalResult, settings: Settings) -> DebugContext | None:
    if not settings.include_debug_context:
        return None
    return DebugContext(
        similarity_threshold=settings.similarity_threshold,
        chunks_retrieved=[DebugChunk.from_retrieved(chunk) for chunk in retrieval.chunks],
    )
