"""The one language-model call, made by the real SDK against a local stub server.

Nothing here reaches the internet. What is proven is the request that would be
sent, and that every way an answer can be missing or unfinished is an error a
person can act on and never an empty result.
"""
from __future__ import annotations

import json

import pytest

from app.config import Settings, get_settings
from app.llm import LLMUnavailable, LLMUnusableAnswer, get_client
from app.llm.rule_extraction import answer_schema, extract_candidates
from app.specification import read_specification
from tests.spec_models import message, requirement

SENTENCE = "Ducts shall be kept not less than 600 mm from cable trays."


@pytest.mark.parametrize("model", ["claude-sonnet-5", "another-model-id"])
def test_the_request_carries_the_model_the_schema_and_the_document(model_api, monkeypatch, model):
    monkeypatch.setenv("MEPJ_LLM_MODEL", model)
    get_settings.cache_clear()
    item = requirement(SENTENCE, "ventilation", "electrical_lv", 600, clause="4.2")
    model_api.body = message(json.dumps({"requirements": [item]}))

    spec = read_specification("spec.txt", f"4.2 {SENTENCE}".encode(), max_chars=1000)
    found = extract_candidates(spec, get_client())

    assert [(c["min_gap_mm"], c["source"]["clause"]) for c in found.candidates] == [(600.0, "4.2")]
    (request,) = model_api.requests
    assert request["path"] == "/v1/messages"
    body = request["body"]
    assert body["model"] == model
    assert body["max_tokens"] == 16000
    assert body["output_config"] == {"format": {"type": "json_schema", "schema": answer_schema()}}
    (user,) = body["messages"]
    assert user["role"] == "user" and SENTENCE in user["content"]
    assert SENTENCE not in body["system"], "the document must not be sent as instructions"


def test_every_object_in_the_schema_is_closed_and_complete():
    """What structured outputs require: no extra keys, and every key required."""

    def objects(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                yield node
            for value in node.values():
                yield from objects(value)

    found = list(objects(answer_schema()))
    assert len(found) == 2
    for node in found:
        assert node["additionalProperties"] is False
        assert set(node["required"]) == set(node["properties"])


def test_the_default_model_is_the_one_the_service_has_always_named():
    assert Settings.model_fields["llm_model"].default == "claude-sonnet-5"


@pytest.mark.parametrize(
    ("stop_reason", "says"),
    [
        ("max_tokens", "cut off"),
        ("refusal", "declined"),
        ("schema_enforcement_failed", "required form"),
        ("pause_turn", "pause_turn"),
    ],
)
def test_an_answer_that_did_not_finish_is_an_error_not_an_empty_list(model_api, stop_reason, says):
    model_api.body = message(json.dumps({"requirements": []}), stop_reason=stop_reason)
    with pytest.raises(LLMUnusableAnswer, match=says):
        get_client().complete_json("s", "p", answer_schema())


@pytest.mark.parametrize(("text", "says"), [('{"requirements": [', "valid JSON"), (None, "empty")])
def test_a_finished_answer_that_holds_no_json_is_an_error(model_api, text, says):
    model_api.body = message(text)
    with pytest.raises(LLMUnusableAnswer, match=says):
        get_client().complete_json("s", "p", answer_schema())


@pytest.mark.parametrize(
    ("status", "kind", "says"),
    [
        (401, "authentication_error", "did not accept the key in ANTHROPIC_API_KEY"),
        (403, "permission_error", "may not use the model"),
        (404, "not_found_error", "check MEPJ_LLM_MODEL"),
        (429, "rate_limit_error", "rate or spend limit"),
        (400, "invalid_request_error", "an error: 400 the server said this"),
        (529, "overloaded_error", "an error: 529 the server said this"),
    ],
)
def test_each_failure_of_the_api_says_what_to_do_about_it(model_api, status, kind, says):
    model_api.fails_with(status, kind, "the server said this")
    with pytest.raises(LLMUnavailable) as caught:
        get_client().complete_json("s", "p", answer_schema())
    assert says in str(caught.value)
    assert "not-a-real-key" not in str(caught.value)


def test_a_proxy_answering_in_place_of_the_api_is_not_taken_for_an_answer(model_api):
    model_api.body, model_api.content_type = b"<html>sign in</html>", "text/html"
    with pytest.raises(LLMUnavailable, match="ANTHROPIC_BASE_URL"):
        get_client().complete_json("s", "p", answer_schema())


def test_an_unreachable_api_is_reported_as_unreachable(model_api, monkeypatch):
    client = get_client()
    client._client = client._client.with_options(base_url="http://127.0.0.1:9", max_retries=0)
    with pytest.raises(LLMUnavailable, match="could not be reached"):
        client.complete_json("s", "p", answer_schema())


def test_an_api_that_never_answers_is_reported_as_a_timeout(model_api):
    model_api.delay_s = 1.0
    client = get_client()
    client._client = client._client.with_options(timeout=0.1, max_retries=0)
    with pytest.raises(LLMUnavailable, match="did not answer in time"):
        client.complete_json("s", "p", answer_schema())


@pytest.mark.parametrize("key", ["", "   "])
def test_without_a_key_there_is_no_client_and_the_message_names_the_setting(settings, monkeypatch, key):
    monkeypatch.setenv("ANTHROPIC_API_KEY", key)
    get_settings.cache_clear()
    with pytest.raises(LLMUnavailable, match="set ANTHROPIC_API_KEY"):
        get_client()


def test_the_key_is_read_from_the_env_file_and_is_never_printed(settings, tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("ANTHROPIC_API_KEY=from-the-file\n", encoding="utf-8")
    loaded = Settings()
    assert loaded.anthropic_api_key.get_secret_value() == "from-the-file"
    assert "from-the-file" not in repr(loaded)
