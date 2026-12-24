"""LLM client, behind a narrow interface.

The interface is deliberately one method. A rich client invites use, and the
whole design of this package is that a language model is used once, in one
well-understood place, and nowhere else.

When no key is configured the client raises. It does not degrade to a canned
answer: an unconfigured rule extractor that returned plausible clearances would
be the single most dangerous failure mode this service has, because the output
looks exactly like the real thing.

The two exceptions separate two different facts. ``LLMUnavailable`` means no
answer was given at all: not configured, refused, unreachable. Asking about
another part of the document would fail the same way. ``LLMUnusableAnswer`` means
the model answered and the answer cannot be used, which says something about the
text it was given and nothing about the next part.
"""
from __future__ import annotations

import json
from typing import Any, Protocol

import anthropic

from app.config import get_settings

#: Room for the model's reasoning and a full page of requirements, and still
#: inside what the SDK accepts without streaming.
MAX_TOKENS = 16000


class LLMUnavailable(RuntimeError):
    """No model is configured, or the call to it failed. The message says what to do."""


class LLMUnusableAnswer(RuntimeError):
    """The model answered, and the answer is cut off, refused or not what was asked for."""


class LLMClient(Protocol):
    model: str

    def complete_json(self, system: str, prompt: str, schema: dict[str, Any]) -> Any:
        """Return the model's answer to ``prompt`` as parsed JSON matching ``schema``."""


#: Why an answer that did not end by itself cannot be used, in a reader's words.
_STOPPED = {
    "max_tokens": "the answer was cut off at its length limit",
    "refusal": "the model declined to answer",
    "schema_enforcement_failed": "the model could not put its answer in the required form",
    "model_context_window_exceeded": "the text was too long for the model",
}


class AnthropicClient:
    def __init__(self, api_key: str, model: str):
        self._client = anthropic.Anthropic(api_key=api_key)
        self.model = model

    def complete_json(self, system: str, prompt: str, schema: dict[str, Any]) -> Any:
        try:
            response = self._client.messages.create(
                model=self.model,
                max_tokens=MAX_TOKENS,
                system=system,
                messages=[{"role": "user", "content": prompt}],
                output_config={"format": {"type": "json_schema", "schema": schema}},
            )
        except anthropic.AuthenticationError as exc:
            raise LLMUnavailable(
                "the model API did not accept the key in ANTHROPIC_API_KEY; check or replace it"
            ) from exc
        except anthropic.PermissionDeniedError as exc:
            raise LLMUnavailable(
                f"the key in ANTHROPIC_API_KEY may not use the model {self.model!r}: {exc.message}"
            ) from exc
        except anthropic.NotFoundError as exc:
            raise LLMUnavailable(
                f"the model API does not know the model {self.model!r}; check MEPJ_LLM_MODEL"
            ) from exc
        except anthropic.RateLimitError as exc:
            raise LLMUnavailable(
                "the model API is refusing requests because a rate or spend limit was reached; "
                "wait and try again, or raise the limit on the account"
            ) from exc
        except anthropic.APIStatusError as exc:
            raise LLMUnavailable(f"the model API answered with an error: {exc.message}") from exc
        except anthropic.APITimeoutError as exc:
            raise LLMUnavailable("the model API did not answer in time; try again") from exc
        except anthropic.APIConnectionError as exc:
            raise LLMUnavailable(
                "the model API could not be reached; check this server's network connection"
            ) from exc
        except anthropic.APIError as exc:
            raise LLMUnavailable(f"the call to the model API failed: {exc.message}") from exc
        return _answer(response)


def _answer(response: Any) -> Any:
    """The JSON in a finished answer. Anything unfinished is an error, never empty.

    A cut-off or refused answer can still hold a valid-looking beginning, so the
    stop reason is read first. The SDK hands back plain text when something other
    than the API replied, a proxy's error page for instance.
    """
    if not isinstance(response, anthropic.types.Message):
        raise LLMUnavailable(
            "something other than the model API answered; check ANTHROPIC_BASE_URL and any proxy"
        )
    if response.stop_reason != "end_turn":
        reason = str(response.stop_reason)
        raise LLMUnusableAnswer(_STOPPED.get(reason, f"the answer stopped early ({reason})"))
    texts = [block.text for block in response.content if block.type == "text"]
    if not texts:
        raise LLMUnusableAnswer("the answer was empty")
    try:
        return json.loads(texts[-1])
    except json.JSONDecodeError as exc:
        raise LLMUnusableAnswer("the answer was not valid JSON") from exc


def get_client() -> LLMClient:
    """The configured client. The key and the model id come from the settings."""
    settings = get_settings()
    key = settings.anthropic_api_key.get_secret_value().strip() if settings.anthropic_api_key else ""
    if not key:
        raise LLMUnavailable(
            "no language model is configured: set ANTHROPIC_API_KEY on the service and restart it. "
            "Only reading rules from a specification needs it; clash judgement never does."
        )
    return AnthropicClient(key, model=settings.llm_model)
