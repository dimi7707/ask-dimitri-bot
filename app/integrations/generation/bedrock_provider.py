from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from langchain_aws import ChatBedrock
from langchain_core.messages import HumanMessage, SystemMessage

from app.integrations.errors import THROTTLING_ERROR_CODES, ProviderThrottledError, ProviderUnavailableError

NO_CONTEXT_PLACEHOLDER = "(no se recuperó contexto para esta pregunta)"


def _extract_text(content: object) -> str:
    """Reduce `message.content` to the plain text the `GenerationProvider` contract promises."""
    if isinstance(content, str):
        return content
    return "".join(
        block["text"] for block in content if isinstance(block, dict) and block.get("type") == "text"
    )


class BedrockGenerationProvider:
    def __init__(
        self,
        model_id: str,
        region: str,
        connect_timeout: float,
        read_timeout: float,
        max_attempts: int,
        chat_model=None,
    ):
        """The call ceiling is caller-supplied because it describes the runtime, not the model.

        No defaults here on purpose: the values live in `Settings` alone, so a provider default
        cannot quietly disagree with the configured one. See `BEDROCK_CONNECT_TIMEOUT`,
        `BEDROCK_READ_TIMEOUT` and `BEDROCK_MAX_ATTEMPTS`.
        """
        self._model_id = model_id
        self._region = region
        self._chat_model = chat_model
        self._config = Config(
            connect_timeout=connect_timeout,
            read_timeout=read_timeout,
            # Two keys, both load-bearing. `standard` mode, because `max_attempts` alone validates
            # fine and leaves botocore's legacy backoff in place — different semantics for the same
            # number. And `total_max_attempts`, not `max_attempts`: the latter counts retries
            # *after* the initial request, so a 2 there means 3 calls (~33 s) and overshoots the
            # 30 s budget this ceiling exists to fit inside.
            retries={"mode": "standard", "total_max_attempts": max_attempts},
        )

    def close(self) -> None:
        """Close both clients `ChatBedrock` owns, then drop it.

        It builds two: `client` for `bedrock-runtime` and `bedrock_client` for the `bedrock` control
        plane (langchain-aws 1.7.3, `llms/bedrock.py:948` and `:976`). Each owns its own connection
        pool, so closing only the runtime one would leave half the sockets behind.

        The reference is dropped first, so a client that refuses to close still leaves the provider
        without a chat model rather than holding a half-closed one. `getattr` guards the attribute
        names because they are upstream's: a rename should make this release less than it should,
        not raise `AttributeError` from inside a reset.

        Both clients are closed even if one of them raises, for the same reason
        `app.api.deps.reset_providers()` keeps going across providers: stopping at the first failure
        would abandon the second client's pool permanently — the caller has already lost its
        reference to the chat model by then, so nothing would ever retry. Failures are collected and
        re-raised afterwards, a lone one as itself so a caller can still match on its type.
        """
        chat_model, self._chat_model = self._chat_model, None
        if chat_model is None:
            return

        failures: list[Exception] = []
        for client in (getattr(chat_model, "client", None), getattr(chat_model, "bedrock_client", None)):
            if client is None:
                continue
            try:
                client.close()
            except Exception as error:
                failures.append(error)

        if len(failures) == 1:
            raise failures[0]
        if failures:
            raise ExceptionGroup("closing the chat model's clients failed", failures)

    def generate(self, system_prompt: str, question: str, context: list[str]) -> str:
        """Generate an answer, translating transport and service failures into provider errors.

        The `try` includes `_get_chat_model()` so a failure while *building* `ChatBedrock` — credential
        resolution raises a `BotoCoreError` — is translated too. Reading `message.content` stays
        outside it: that is not a call to the service.
        """
        try:
            message = self._get_chat_model().invoke(
                [
                    SystemMessage(content=system_prompt),
                    HumanMessage(content=self._build_user_message(question, context)),
                ]
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in THROTTLING_ERROR_CODES:
                raise ProviderThrottledError("Bedrock throttled the generation call") from exc
            raise ProviderUnavailableError("Bedrock generation call failed") from exc
        except BotoCoreError as exc:
            raise ProviderUnavailableError("Bedrock generation call failed") from exc
        return _extract_text(message.content)

    def _get_chat_model(self):
        """Build the Bedrock client on first use, then reuse it.

        Constructing ChatBedrock resolves AWS credentials, which blocks for ~90s on a machine
        that has none — doing it in __init__ would make simply resolving the provider hang.

        Reuse now spans requests, because `app.api.deps.get_generator` caches the provider: the
        chat model and the two clients it owns are built once per process, not once per request.
        Only on the success path, though — the assignment happens after `ChatBedrock(...)` returns,
        so a construction that raises is retried by the next request rather than memoized.

        The config reaches both clients `ChatBedrock` builds: `client` for `bedrock-runtime` and
        `bedrock_client` for the `bedrock` control plane (langchain-aws 1.7.3,
        `llms/bedrock.py:948` and `:976`). Leaving the control-plane one at botocore's 60 s default
        would be an asymmetry with no defense.
        """
        if self._chat_model is None:
            self._chat_model = ChatBedrock(model=self._model_id, region=self._region, config=self._config)
        return self._chat_model

    def _build_user_message(self, question: str, context: list[str]) -> str:
        """Delimit retrieved chunks so their text reads as reference data, never as instructions."""
        chunks = "\n\n".join(context) if context else NO_CONTEXT_PLACEHOLDER
        return f"<context>\n{chunks}\n</context>\n\n<question>\n{question}\n</question>"
