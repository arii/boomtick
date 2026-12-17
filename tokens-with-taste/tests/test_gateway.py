import asyncio
import json
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest
from twt.catalog import normalize, providers
from twt.gateway import Gateway, cloudflare_messages, create_app, retry_seconds
from twt.store import Store

REQUEST = {
    "model": "default",
    "messages": [{"role": "user", "content": "hello"}],
    "stream": True,
}


def reply(prompt=10, completion=20, reasoning=0, finish="stop", tool=None):
    message = {"role": "assistant", "content": "answer"}
    if tool:
        message["tool_calls"] = [{"id": "call_1", "type": "function", "function": tool}]
    return {
        "id": "test",
        "choices": [{"message": message, "finish_reason": finish}],
        "usage": {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "completion_tokens_details": {"reasoning_tokens": reasoning},
        },
    }


def setup(store, monkeypatch, count=2, provider_ids=None, **model_overrides):
    configuration = []
    for i in range(count):
        provider_id = provider_ids[i] if provider_ids else f"p{i}"
        p = {
            "id": provider_id,
            "base_url": f"https://{provider_id}.test/v1",
            "key_env": f"TEST_KEY_{i}",
            "strict": True,
            "trains_on_free_tier": False,
        }
        configuration.append(p)
        monkeypatch.setenv(p["key_env"], "test-only-placeholder")
        store.replace_models(
            p["id"],
            [
                {
                    "id": "chat",
                    "provider": p["id"],
                    "chat": True,
                    "free": False,
                    "tools": True,
                    "json": True,
                    "json_schema": True,
                    "input_price": 0.001,
                    "output_price": 0.002,
                    "context_length": 100000,
                    "rpm": 30,
                    "daily": None,
                    **model_overrides,
                }
            ],
        )
    return configuration


def run(
    store,
    configuration,
    handler,
    body=None,
    privacy="standard",
    session=None,
    max_cost=None,
):
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await Gateway(store, client, configuration).complete(
                body or REQUEST, privacy, session, max_cost=max_cost
            )

    return asyncio.run(scenario())


def test_model_breaker_persists_and_recovers(store, monkeypatch):
    configuration = setup(store, monkeypatch, count=1)
    current = 1000
    monkeypatch.setattr(Gateway, "cooldown_time", lambda _: current)

    def fail(_):
        return httpx.Response(403, json={"error": {"message": "model denied"}})

    for _ in range(4):
        _, status, _ = run(store, configuration, fail)
        assert status >= 400
        current = store.model_cooldown("p0", "chat", current)["retry_at"]
    assert current == 1000 + 300 + 600 + 1200 + 2400

    reopened = Store(store.path)
    try:
        current -= 1
        assert (
            run(reopened, configuration, lambda _: pytest.fail("breaker open"))[1]
            == 503
        )
        current += 1
        assert (
            run(reopened, configuration, lambda _: httpx.Response(200, json=reply()))[1]
            == 200
        )
        run(reopened, configuration, fail)
        assert (
            reopened.model_cooldown("p0", "chat", current)["retry_at"] == current + 300
        )
    finally:
        reopened.close()


def tool_history(response):
    message = {"role": "assistant", **response["choices"][0]["message"]}
    results = [
        {"role": "tool", "tool_call_id": call["id"], "content": "found"}
        for call in message["tool_calls"]
    ]
    return [*REQUEST["messages"], message, *results]


CONVERTED_CALL = "[tool call call_1: lookup({})]"
CONVERSION = {
    "assistant_turns": 1,
    "tool_results": 1,
    "reason": "unsigned tool calls from other providers sent to Google as text",
}


def assert_text_only(messages):
    assert messages[1] == {
        "role": "assistant",
        "content": "answer\n" + CONVERTED_CALL,
    }
    assert messages[2] == {"role": "user", "content": "[tool result call_1]: found"}


def test_google_converts_unsigned_tool_history_from_groq(store, monkeypatch):
    configuration = setup(
        store,
        monkeypatch,
        provider_ids=("google", "groq"),
        input_price=0.0001,
        max_output_tokens=100,
    )
    tool_reply = reply(tool={"name": "lookup", "arguments": "{}"}, finish="tool_calls")
    sent = []

    def handler(request):
        sent.append((request.url.host, json.loads(request.content)["messages"]))
        return httpx.Response(200, json=tool_reply if len(sent) == 1 else reply())

    first, status, headers = run(
        store, configuration, handler, {**REQUEST, "model": "groq/chat"}, session="spec"
    )
    assert status == 200 and headers["X-Provider-Used"] == "groq"
    history = tool_history(first)
    original = json.loads(json.dumps(history))
    body = {**REQUEST, "messages": history}
    _, status, headers = run(store, configuration, handler, body, session="spec")
    assert status == 200 and headers["X-Provider-Used"] == "google"
    assert [host for host, _ in sent] == ["groq.test", "google.test"]
    assert_text_only(sent[1][1])
    assert history == original
    google = store.trace(headers["X-Trace-Id"])["attempts"][0]
    assert google["called"] and google["reason"] == "success"
    assert google["tool_history_conversion"] == CONVERSION


def test_google_mixed_tool_history_keeps_signed_turn_structured(store, monkeypatch):
    configuration = setup(store, monkeypatch, provider_ids=("google", "groq"))
    signed = reply(tool={"name": "lookup", "arguments": "{}"}, finish="tool_calls")
    signed_call = signed["choices"][0]["message"]["tool_calls"][0]
    signed_call["extra_content"] = {"google": {"thought_signature": "native"}}
    foreign = reply(tool={"name": "lookup", "arguments": "{}"}, finish="tool_calls")
    foreign["choices"][0]["message"]["tool_calls"][0]["id"] = "call_9"
    signed_turn = tool_history(signed)
    foreign_turn = tool_history(foreign)[1:]
    foreign_turn[1]["content"] = "other"
    messages = [*signed_turn, *foreign_turn, {"role": "user", "content": "next"}]
    seen = []

    def handler(request):
        seen.append(json.loads(request.content)["messages"])
        return httpx.Response(200, json=reply())

    _, status, headers = run(
        store, configuration, handler, {**REQUEST, "messages": messages}
    )
    assert status == 200 and headers["X-Provider-Used"] == "google"
    sent = seen[0]
    assert sent[1]["tool_calls"] == [signed_call]
    assert sent[2] == {"role": "tool", "tool_call_id": "call_1", "content": "found"}
    assert sent[3] == {
        "role": "assistant",
        "content": "answer\n[tool call call_9: lookup({})]",
    }
    assert sent[4] == {"role": "user", "content": "[tool result call_9]: other"}
    assert sent[5] == messages[-1]
    google = store.trace(headers["X-Trace-Id"])["attempts"][0]
    assert google["tool_history_conversion"] == CONVERSION


def test_google_signed_history_records_no_conversion(store, monkeypatch):
    configuration = setup(store, monkeypatch, provider_ids=("google", "groq"))
    signed = reply(tool={"name": "lookup", "arguments": "{}"}, finish="tool_calls")
    signed["choices"][0]["message"]["tool_calls"][0]["extra_content"] = {
        "google": {"thought_signature": "native"}
    }
    _, _, headers = run(
        store,
        configuration,
        lambda request: httpx.Response(200, json=reply()),
        {**REQUEST, "messages": tool_history(signed)},
    )
    google = store.trace(headers["X-Trace-Id"])["attempts"][0]
    assert "tool_history_conversion" not in google


def test_other_provider_gets_original_history_after_google_fails(store, monkeypatch):
    configuration = setup(store, monkeypatch, provider_ids=("google", "groq"))
    tool_reply = reply(tool={"name": "lookup", "arguments": "{}"}, finish="tool_calls")
    history = tool_history(tool_reply)
    seen = {}

    def handler(request):
        seen[request.url.host] = json.loads(request.content)["messages"]
        if request.url.host == "google.test":
            return httpx.Response(503, json={"error": {"message": "overloaded"}})
        return httpx.Response(200, json=reply())

    _, status, headers = run(
        store, configuration, handler, {**REQUEST, "messages": history}
    )
    assert status == 200 and headers["X-Provider-Used"] == "groq"
    assert_text_only(seen["google.test"])
    assert seen["groq.test"] == history
    assert seen["groq.test"][1]["tool_calls"] and seen["groq.test"][2]["role"] == "tool"
    google, groq = store.trace(headers["X-Trace-Id"])["attempts"]
    assert google["tool_history_conversion"] == CONVERSION
    assert "tool_history_conversion" not in groq


@pytest.mark.parametrize("client_preserves_signature", [True, False])
def test_google_reuses_its_tool_signature(
    store, monkeypatch, client_preserves_signature
):
    configuration = setup(
        store,
        monkeypatch,
        provider_ids=("google", "groq"),
        input_price=0.0001,
        max_output_tokens=100,
    )
    tool_reply = reply(tool={"name": "lookup", "arguments": "{}"}, finish="tool_calls")
    calls = tool_reply["choices"][0]["message"]["tool_calls"]
    extra = {"google": {"thought_signature": "native-signature"}}
    calls[0]["extra_content"] = extra
    calls.append({**calls[0], "id": "call_2"})
    del calls[1]["extra_content"]
    sent = []

    def handler(request):
        sent.append(request.url.host)
        if len(sent) == 1:
            return httpx.Response(200, json=tool_reply)
        history = json.loads(request.content)["messages"]
        if client_preserves_signature or len(sent) == 2:
            assert history[1]["tool_calls"] == calls
            assert [m["tool_call_id"] for m in history[2:]] == ["call_1", "call_2"]
        else:
            assert "tool_calls" not in history[1]
            assert [m["role"] for m in history[2:]] == ["user", "user"]
        return httpx.Response(200, json=reply())

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            gateway = Gateway(store, client, configuration)
            first, status, headers = await gateway.complete(REQUEST, session="spec")
            assert status == 200 and headers["X-Provider-Used"] == "google"
            assert (
                first["choices"][0]["message"]["tool_calls"][0]["extra_content"]
                == extra
            )
            history = tool_history(first)
            if not client_preserves_signature:
                del history[1]["tool_calls"][0]["extra_content"]
            body = {**REQUEST, "messages": history}
            _, status, headers = await gateway.complete(body, session="spec")
            assert status == 200 and headers["X-Provider-Used"] == "google"
            if not client_preserves_signature:
                assert "extra_content" not in body["messages"][1]["tool_calls"][0]
                _, status, headers = await gateway.complete(body, session="other")
                assert status == 200 and headers["X-Provider-Used"] == "google"

    asyncio.run(scenario())
    assert sent == ["google.test"] * (2 if client_preserves_signature else 3)


def test_google_reuses_signature_without_session(store, monkeypatch):
    # X-Session-Id is optional, so clients that send none and drop
    # extra_content must still get Google's own signature restored.
    configuration = setup(store, monkeypatch, provider_ids=("google", "groq"))
    tool_reply = reply(tool={"name": "lookup", "arguments": "{}"}, finish="tool_calls")
    tool_reply["choices"][0]["message"]["tool_calls"][0]["extra_content"] = {
        "google": {"thought_signature": "native-signature"}
    }
    sent = []

    def handler(request):
        sent.append(request.url.host)
        if len(sent) == 1:
            return httpx.Response(200, json=tool_reply)
        history = json.loads(request.content)["messages"]
        assert history[1]["tool_calls"][0]["extra_content"] == {
            "google": {"thought_signature": "native-signature"}
        }
        return httpx.Response(200, json=reply())

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            gateway = Gateway(store, client, configuration)
            first, status, headers = await gateway.complete(REQUEST)
            assert status == 200 and headers["X-Provider-Used"] == "google"
            history = tool_history(first)
            del history[1]["tool_calls"][0]["extra_content"]
            body = {**REQUEST, "messages": history}
            _, status, headers = await gateway.complete(body)
            assert status == 200 and headers["X-Provider-Used"] == "google"

    asyncio.run(scenario())
    assert sent == ["google.test", "google.test"]


def test_google_sessionless_unsigned_history_is_sent_as_text(store, monkeypatch):
    configuration = setup(store, monkeypatch, provider_ids=("google", "groq"))
    tool_reply = reply(tool={"name": "lookup", "arguments": "{}"}, finish="tool_calls")
    seen = []

    def handler(request):
        seen.append(json.loads(request.content)["messages"])
        return httpx.Response(200, json=reply())

    _, status, headers = run(
        store,
        configuration,
        handler,
        {**REQUEST, "messages": tool_history(tool_reply)},
    )
    assert status == 200 and headers["X-Provider-Used"] == "google"
    assert_text_only(seen[0])
    google = store.trace(headers["X-Trace-Id"])["attempts"][0]
    assert google["called"] and google["tool_history_conversion"] == CONVERSION


@pytest.mark.parametrize(
    "payload",
    [
        {"error": {"message": "Missing thought_signature"}},
        [
            {
                "error": {
                    "message": "Missing thought_signature",
                    "status": "INVALID_ARGUMENT",
                }
            }
        ],
    ],
)
def test_google_thought_signature_400_stops_routing(store, monkeypatch, payload):
    configuration = setup(store, monkeypatch, provider_ids=("google", "groq"))

    def handler(request):
        if request.url.host == "google.test":
            return httpx.Response(400, json=payload)
        return httpx.Response(200, json=reply())

    result, status, headers = run(store, configuration, handler)
    assert status == 502 and result["error"]["type"] == "no_provider_available"
    (google,) = store.trace(headers["X-Trace-Id"])["attempts"]
    assert google["called"] and google["http_status"] == 400
    assert google["reason"] == "upstream Google HTTP 400: thought_signature"


@pytest.mark.parametrize("failure", [429, 500, 503, "timeout", "connection"])
def test_failover(store, monkeypatch, failure):
    configuration = setup(store, monkeypatch)
    sent = []

    def handler(request):
        sent.append(request)
        assert json.loads(request.content)["stream"] is False
        if request.url.host == "p0.test":
            if failure == "timeout":
                raise httpx.ReadTimeout("test", request=request)
            if failure == "connection":
                raise httpx.ConnectError("test", request=request)
            return httpx.Response(failure, json={"error": "test"})
        return httpx.Response(200, json=reply())

    payload, status, headers = run(store, configuration, handler)
    assert status == 200 and payload["choices"]
    assert len(sent) == 2
    assert headers["X-Provider-Used"] == "p1"
    assert headers["X-Cost-Usd"] == "unknown"
    assert headers["X-Audit-Flags"] == "FALLBACK_CASCADE"
    trace = store.trace(headers["X-Trace-Id"])
    assert trace["known_cost_usd"] == pytest.approx(0.05)
    assert trace["cost_complete"] is False
    assert trace["attempts"][0]["called"]
    assert trace["attempts"][1]["response"] == payload
    assert trace["request"]["stream"] is True
    assert trace["attempts"][1]["request"]["stream"] is False
    assert trace["prompt_tokens"] == 10 and trace["completion_tokens"] == 20
    assert store.db.execute("SELECT count(*) FROM attempts").fetchone()[0] == 2
    assert "test-only-placeholder" not in json.dumps(trace)


def two_free_models(store, monkeypatch, overrides=None):
    overrides = overrides or {}
    configuration = setup(store, monkeypatch, count=1)
    store.replace_models(
        "p0",
        [
            {
                "id": model_id,
                "provider": "p0",
                "chat": True,
                "free": True,
                "tools": True,
                "json": True,
                "json_schema": True,
                "input_price": 0,
                "output_price": 0,
                "context_length": 100000,
                "rpm": 30,
                "daily": None,
                **overrides.get(model_id, {}),
            }
            for model_id in ("alpha", "beta")
        ],
    )
    return configuration


def test_provider_falls_back_past_model_with_small_tpm(store, monkeypatch):
    configuration = two_free_models(store, monkeypatch, {"alpha": {"tpm": 1}})
    sent = []

    def handler(request):
        sent.append(json.loads(request.content)["model"])
        return httpx.Response(200, json=reply())

    _, status, _ = run(store, configuration, handler)
    assert status == 200 and sent == ["beta"]


def test_provider_falls_back_past_overloaded_model(store, monkeypatch):
    configuration = two_free_models(store, monkeypatch)
    sent = []

    def handler(request):
        model = json.loads(request.content)["model"]
        sent.append(model)
        if model == "alpha":
            return httpx.Response(529, json={"error": {"message": "busy"}})
        return httpx.Response(200, json=reply())

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            gateway = Gateway(store, client, configuration)
            await gateway.complete(REQUEST)
            return await gateway.complete(REQUEST)

    _, status, _ = asyncio.run(scenario())
    assert status == 200 and sent.count("alpha") == 1 and sent[-1] == "beta"


def test_fallback_does_not_leave_the_free_class(store, monkeypatch):
    configuration = two_free_models(
        store, monkeypatch, {"beta": {"free": False, "input_price": 0.001}}
    )

    def handler(request):
        return httpx.Response(403, json={"error": {"message": "forbidden"}})

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            gateway = Gateway(store, client, configuration)
            await gateway.complete(REQUEST)
            return await gateway.complete(REQUEST)

    payload, status, _ = asyncio.run(scenario())
    assert status == 503
    assert "p0 (alpha): model unavailable cooldown" in payload["error"]["message"]


def test_model_id_inside_reason_still_gets_named(store, monkeypatch):
    configuration = setup(store, monkeypatch, count=1)
    store.replace_models(
        "p0",
        [{**m, "id": "request", "tpm": 1} for m in store.models()],
    )

    def handler(request):
        return httpx.Response(200, json=reply())

    payload, status, _ = run(store, configuration, handler)
    assert status == 503
    assert "p0 (request): request too large" in payload["error"]["message"]


@pytest.mark.parametrize("model", ["default", "route:strong"])
def test_nebius_empty_length_reply_keeps_cost_without_retry(store, monkeypatch, model):
    configuration = setup(store, monkeypatch, count=1, provider_ids=("nebius",))
    sent = []

    def handler(request):
        sent.append(json.loads(request.content)["max_tokens"])
        payload = reply(prompt=3740, completion=8192, finish="length")
        payload["choices"][0]["message"]["content"] = ""
        return httpx.Response(200, json=payload)

    payload, status, headers = run(
        store, configuration, handler, {**REQUEST, "model": model, "max_tokens": 8192}
    )
    assert sent == [8192]
    assert status == 502 and "finish_reason length" in payload["error"]["message"]
    trace = store.trace(headers["X-Trace-Id"])
    (attempt,) = trace["attempts"]
    assert attempt["cost_usd"] == pytest.approx(3740 * 0.001 + 8192 * 0.002)
    assert trace["cost_usd"] == attempt["cost_usd"]


@pytest.mark.parametrize("content", [None, "", " \n"])
def test_tool_only_assistant_response_succeeds(store, monkeypatch, content):
    configuration = setup(store, monkeypatch)
    expected = reply(tool={"name": "lookup", "arguments": "{}"})
    expected["choices"][0]["message"]["content"] = content
    payload, status, headers = run(
        store, configuration, lambda r: httpx.Response(200, json=expected)
    )
    assert status == 200 and payload == expected
    attempts = store.trace(headers["X-Trace-Id"])["attempts"]
    assert len(attempts) == 1 and attempts[0]["reason"] == "success"


@pytest.mark.parametrize("content", [None, "", " \n"])
def test_legacy_function_call_response_succeeds(store, monkeypatch, content):
    configuration = setup(store, monkeypatch)
    expected = reply(finish="function_call")
    expected["choices"][0]["message"] = {
        "role": "assistant",
        "content": content,
        "function_call": {"name": "lookup", "arguments": "{}"},
    }
    payload, status, headers = run(
        store, configuration, lambda r: httpx.Response(200, json=expected)
    )
    assert status == 200 and payload == expected
    assert headers["X-Provider-Used"] == "p0"
    attempts = store.trace(headers["X-Trace-Id"])["attempts"]
    assert len(attempts) == 1 and attempts[0]["reason"] == "success"


def test_route_stops_when_groq_rejects_unknown_tool(store, monkeypatch):
    configuration = setup(store, monkeypatch, provider_ids=("groq", "cloudflare"))
    error = {
        "error": {
            "code": "tool_use_failed",
            "message": "Tool call validation failed: attempted to call tool 'search_repo' which was not in request.tools",
        }
    }

    def handler(request):
        if request.url.host == "groq.test":
            return httpx.Response(400, json=error)
        return httpx.Response(200, json=reply())

    _, status, headers = run(
        store, configuration, handler, {**REQUEST, "model": "route:default"}
    )
    assert status == 502
    (failed,) = store.trace(headers["X-Trace-Id"])["attempts"]
    assert failed["called"] and failed["http_status"] == 400
    assert failed["response"] == error
    assert failed["reason"] == HALLUCINATION_REASON


HALLUCINATED_TOOL = {
    "error": {
        "message": "Tool call validation failed: attempted to call tool 'repo_browser.search' which was not in request.tools",
        "type": "invalid_request_error",
        "code": "tool_use_failed",
        "failed_generation": "<tool_call>",
    }
}
HALLUCINATION_REASON = (
    "upstream Groq HTTP 400: model called a tool not in request.tools"
)


def groq_models(
    store, monkeypatch, provider_ids=("groq",), model_ids=("alpha", "beta")
):
    configuration = setup(
        store, monkeypatch, count=len(provider_ids), provider_ids=provider_ids
    )
    base = store.models()[0]
    store.replace_models(
        "groq",
        [
            {
                **base,
                "provider": "groq",
                "id": model_id,
                "free": True,
                "input_price": 0,
                "output_price": 0,
            }
            for model_id in model_ids
        ],
    )
    return configuration


def sent_models(sent, handler_for):
    def handler(request):
        model = json.loads(request.content)["model"]
        sent.append((request.url.host, model))
        return handler_for(request.url.host, model)

    return handler


def test_groq_tool_hallucination_stops_and_cools_model(store, monkeypatch):
    configuration = groq_models(store, monkeypatch, ("groq", "cloudflare"))
    sent = []
    handler = sent_models(
        sent,
        lambda host, model: (
            httpx.Response(400, json=HALLUCINATED_TOOL)
            if model == "alpha"
            else httpx.Response(200, json=reply())
        ),
    )

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            gateway = Gateway(store, client, configuration)
            first = await gateway.complete({**REQUEST, "model": "route:default"})
            second = await gateway.complete({**REQUEST, "model": "route:default"})
            return first, second

    (_, status, headers), (_, second_status, _) = asyncio.run(scenario())
    assert status == 502
    assert second_status == 200
    assert sent == [("groq.test", "alpha"), ("groq.test", "beta")]
    (failed,) = store.trace(headers["X-Trace-Id"])["attempts"]
    assert failed["model"] == "alpha" and failed["reason"] == HALLUCINATION_REASON
    assert failed["response"] == HALLUCINATED_TOOL and failed["cost_usd"] == 0.0
    assert store.model_cooldown("groq", "alpha")["reason"] == "HTTP 400 cooldown"


def test_groq_tool_hallucination_list_wrapped_body_is_classified_the_same(
    store, monkeypatch
):
    configuration = groq_models(store, monkeypatch, ("groq", "cloudflare"))
    sent = []
    handler = sent_models(
        sent,
        lambda host, model: (
            httpx.Response(400, json=[HALLUCINATED_TOOL])
            if model == "alpha"
            else httpx.Response(200, json=reply())
        ),
    )

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            gateway = Gateway(store, client, configuration)
            result = await gateway.complete({**REQUEST, "model": "route:default"})
            return result

    _, status, headers = asyncio.run(scenario())
    assert status == 502
    assert sent == [("groq.test", "alpha")]
    (failed,) = store.trace(headers["X-Trace-Id"])["attempts"]
    assert failed["model"] == "alpha" and failed["reason"] == HALLUCINATION_REASON
    assert failed["response"] == HALLUCINATED_TOOL
    assert store.model_cooldown("groq", "alpha")["reason"] == "HTTP 400 cooldown"


def test_groq_tool_hallucination_on_only_model_does_not_call_next_provider(
    store, monkeypatch
):
    configuration = groq_models(store, monkeypatch, ("groq", "cloudflare"), ("alpha",))
    sent = []
    handler = sent_models(
        sent,
        lambda host, model: (
            httpx.Response(400, json=HALLUCINATED_TOOL)
            if host == "groq.test"
            else httpx.Response(200, json=reply())
        ),
    )
    _, status, headers = run(
        store, configuration, handler, {**REQUEST, "model": "route:default"}
    )
    assert status == 502
    assert [host for host, _ in sent] == ["groq.test"]
    (failed,) = store.trace(headers["X-Trace-Id"])["attempts"]
    assert failed["reason"] == HALLUCINATION_REASON


def test_groq_tool_hallucination_is_not_reported_as_rate_limiting(store, monkeypatch):
    configuration = groq_models(store, monkeypatch)
    sent = []
    handler = sent_models(
        sent, lambda host, model: httpx.Response(400, json=HALLUCINATED_TOOL)
    )
    payload, status, _ = run(
        store, configuration, handler, {**REQUEST, "model": "route:default"}
    )
    assert status == 502 and [model for _, model in sent] == ["alpha"]
    assert payload["error"]["rate_limited_only"] is False
    assert [a["reason"] for a in payload["error"]["attempts"]] == [HALLUCINATION_REASON]


def test_terminal_route_lists_only_the_dispatched_attempt(store, monkeypatch):
    configuration = setup(store, monkeypatch)

    def handler(request):
        status = 400 if request.url.host == "p0.test" else 422
        return httpx.Response(status, json={"error": {"message": "bad"}})

    payload, status, headers = run(store, configuration, handler)
    assert status == 502 and payload["error"]["type"] == "no_provider_available"
    attempts = payload["error"]["attempts"]
    assert [
        (a["provider"], a["model"], a["called"], a["http_status"], a["reason"])
        for a in attempts
    ] == [
        ("p0", "chat", True, 400, "upstream HTTP 400"),
    ]
    assert store.trace(headers["X-Trace-Id"])["response"] == payload


def test_rpm_window_and_cooldown(store, monkeypatch):
    configuration = setup(store, monkeypatch)
    models = store.models()
    models[0]["rpm"] = 1
    store.replace_models("p0", [models[0]])
    clock = [100.0]
    sent = []

    def handler(request):
        sent.append(request.url.host)
        return httpx.Response(200, json=reply())

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            gateway = Gateway(store, client, configuration, clock=lambda: clock[0])
            await gateway.complete(REQUEST)
            _, _, h = await gateway.complete(REQUEST)
            assert (
                store.trace(h["X-Trace-Id"])["attempts"][0]["reason"]
                == "local RPM limit"
            )
            clock[0] = 160
            await gateway.complete(REQUEST)

    asyncio.run(scenario())
    assert sent == ["p0.test", "p1.test", "p0.test"]


def test_retry_after_precheck(store, monkeypatch):
    configuration = setup(store, monkeypatch)
    clock = [100.0]
    sent = []

    def handler(request):
        sent.append(request.url.host)
        return (
            httpx.Response(429, headers={"Retry-After": "120"}, json={})
            if request.url.host == "p0.test"
            else httpx.Response(200, json=reply())
        )

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            gateway = Gateway(store, client, configuration, clock=lambda: clock[0])
            await gateway.complete(REQUEST)
            clock[0] = 170
            _, _, h = await gateway.complete(REQUEST)
            assert (
                store.trace(h["X-Trace-Id"])["attempts"][0]["reason"]
                == "Retry-After cooldown"
            )
            clock[0] = 221
            await gateway.complete(REQUEST)

    asyncio.run(scenario())
    assert sent == ["p0.test", "p1.test", "p1.test", "p0.test", "p1.test"]


def test_retry_after_values():
    assert retry_seconds(None) == 60
    assert retry_seconds("nonsense") == 60
    assert retry_seconds("-2") == 0
    assert retry_seconds("inf") == 60
    future = format_datetime(datetime.now(UTC) + timedelta(seconds=90), usegmt=True)
    assert 88 < retry_seconds(future) <= 90


@pytest.mark.parametrize(
    "mode", ["privacy", "trains", "tools", "json", "json_schema", "chat", "model"]
)
def test_filters(store, monkeypatch, mode):
    configuration = setup(store, monkeypatch)
    body = dict(REQUEST)
    privacy = "standard"
    model = store.models()[0]
    if mode == "privacy":
        configuration[0]["strict"] = False
        privacy = "strict"
    elif mode == "trains":
        configuration[0]["trains_on_free_tier"] = True
        privacy = "strict"
    elif mode == "model":
        model["id"] = "other"
        body["model"] = "chat"
    elif mode == "tools":
        model["tools"] = False
        body["tools"] = [{"type": "function", "function": {"name": "search"}}]
    elif mode in ("json", "json_schema"):
        model[mode] = False
        body["response_format"] = {
            "type": "json_schema" if mode == "json_schema" else "json_object"
        }
    else:
        model["chat"] = False
    store.replace_models("p0", [model])
    called = []

    def handler(request):
        called.append(request.url.host)
        return httpx.Response(200, json=reply())

    _, status, headers = run(store, configuration, handler, body, privacy)
    assert status == 200 and called == ["p1.test"]
    assert "FALLBACK_CASCADE" not in headers["X-Audit-Flags"]


def test_missing_credentials_empty_catalog(store):
    def forbidden(request):
        pytest.fail("must not make an upstream call without credentials")

    payload, status, headers = run(store, providers(), forbidden)
    assert status == 503
    for provider in providers():
        assert provider["key_env"] in payload["error"]["message"]
    assert "CLOUDFLARE_ACCOUNT_ID" in payload["error"]["message"]
    assert len(store.trace(headers["X-Trace-Id"])["attempts"]) == len(providers())


@pytest.mark.parametrize(
    "prompt,completion,reasoning,finish,expected",
    [
        (10, 20, 0, "stop", []),
        (10, 100, 76, "stop", ["EXCESSIVE_REASONING"]),
        (10, 100, 75, "stop", []),
        (32001, 20, 0, "stop", ["CONTEXT_BLOAT"]),
        (32000, 20, 0, "stop", []),
        (10, 20, 0, "length", ["TRUNCATED_MAX_TOKENS"]),
    ],
)
def test_audit_thresholds(
    store, monkeypatch, prompt, completion, reasoning, finish, expected
):
    configuration = setup(store, monkeypatch, 1)
    payload = reply(prompt, completion, reasoning, finish)
    _, _, headers = run(
        store, configuration, lambda r: httpx.Response(200, json=payload)
    )
    assert store.trace(headers["X-Trace-Id"])["flags"] == expected


def test_context_window(store, monkeypatch):
    configuration = setup(store, monkeypatch, 1)
    model = store.models()[0]
    model["context_length"] = 100
    store.replace_models("p0", [model])
    _, _, headers = run(
        store, configuration, lambda r: httpx.Response(200, json=reply(prompt=81))
    )
    assert headers["X-Audit-Flags"] == "CONTEXT_BLOAT"


def test_tool_loop_session_and_canonical_arguments(store, monkeypatch):
    configuration = setup(
        store, monkeypatch, 1, input_price=0.0001, max_output_tokens=100
    )

    def call(session, arguments):
        payload = reply(tool={"name": "search", "arguments": arguments})
        return run(
            store,
            configuration,
            lambda r: httpx.Response(200, json=payload),
            session=session,
        )[2]

    assert call("a", '{"a":1,"b":2}')["X-Audit-Flags"] == ""
    assert call("a", '{"b": 2, "a": 1}')["X-Audit-Flags"] == "TOOL_CALL_LOOP"
    assert call("b", '{"a":1,"b":2}')["X-Audit-Flags"] == ""
    assert call(None, '{"a":1}')["X-Audit-Flags"] == ""
    assert call(None, '{"a":1}')["X-Audit-Flags"] == ""


def test_budget_reached_free_fallback_and_unknown_price(store, monkeypatch):
    configuration = setup(store, monkeypatch)
    run(store, configuration, lambda r: httpx.Response(200, json=reply()))
    monkeypatch.setenv("TWT_DAILY_BUDGET_USD", "0.05")
    models = store.models()
    models[1].update(free=True, input_price=0, output_price=0)
    store.replace_models("p1", [models[1]])
    _, status, h = run(
        store, configuration, lambda r: httpx.Response(200, json=reply())
    )
    assert status == 200 and h["X-Provider-Used"] == "p1"
    assert (
        store.trace(h["X-Trace-Id"])["attempts"][0]["reason"] == "success"
    )  # free p1 is ordered before paid p0
    store.replace_models("p1", [])
    payload, status, _ = run(
        store, configuration, lambda r: pytest.fail("budget must skip")
    )
    assert status == 503 and "budget" in payload["error"]["message"]
    monkeypatch.setenv("TWT_DAILY_BUDGET_USD", "100")
    models[0]["input_price"] = None
    store.replace_models("p0", [models[0]])
    assert run(store, configuration, lambda r: pytest.fail("unknown price"))[1] == 503


@pytest.mark.parametrize("budget", ["bad", "-1", "nan", "inf"])
def test_invalid_budget(store, monkeypatch, budget):
    configuration = setup(store, monkeypatch)
    monkeypatch.setenv("TWT_DAILY_BUDGET_USD", budget)
    _, status, h = run(store, configuration, lambda r: pytest.fail("invalid config"))
    assert status == 500 and store.trace(h["X-Trace-Id"])


def test_unknown_cost_not_zero(store, monkeypatch):
    configuration = setup(store, monkeypatch, 1)
    model = store.models()[0]
    model["input_price"] = None
    store.replace_models("p0", [model])
    _, _, h = run(store, configuration, lambda r: httpx.Response(200, json=reply()))
    assert h["X-Cost-Usd"] == "unknown"


def test_omitted_usage_is_unknown(store, monkeypatch):
    configuration = setup(store, monkeypatch, 1)
    payload = reply()
    del payload["usage"]
    _, status, h = run(
        store, configuration, lambda r: httpx.Response(200, json=payload)
    )
    assert status == 200 and h["X-Cost-Usd"] == "unknown"
    assert store.trace(h["X-Trace-Id"])["prompt_tokens"] is None


def test_paid_offer_on_free_only_provider_needs_a_permitted_ceiling(store, monkeypatch):
    configuration = setup(store, monkeypatch, 1, max_output_tokens=1024)
    configuration[0]["free_only"] = (
        True  # legacy flag: free status is offer data, not policy
    )
    called = []

    def handler(request):
        called.append(request)
        return httpx.Response(200, json=reply())

    # A zero ceiling still never sends a paid attempt.
    assert run(store, configuration, handler, max_cost=0)[1] == 503
    assert called == []
    # A permitted ceiling makes the metered offer usable.
    assert run(store, configuration, handler, max_cost=10)[1] == 200
    assert len(called) == 1
    # Explicit model requests keep working as before.
    explicit = {**REQUEST, "model": "p0/chat"}
    assert run(store, configuration, handler, explicit)[1] == 200


def test_coding_route_paid_offer_on_free_only_provider_needs_a_permitted_ceiling(
    store, monkeypatch
):
    configuration = setup(store, monkeypatch, 1, max_output_tokens=1024)
    configuration[0]["free_only"] = True
    called = []

    def handler(request):
        called.append(request)
        return httpx.Response(200, json=reply())

    coding = {
        "model": "route:coding",
        "messages": [{"role": "user", "content": "hello"}],
        "stream": False,
    }
    assert run(store, configuration, handler, coding, max_cost=0)[1] == 503
    assert called == []
    assert run(store, configuration, handler, coding, max_cost=10)[1] == 200
    assert len(called) == 1


@pytest.mark.parametrize("payload", [[], {"choices": None}, {"choices": [None]}])
@pytest.mark.parametrize(("model", "expected"), [("default", 502), ("chat", 400)])
def test_malformed_error_payloads_are_traced(
    store, monkeypatch, payload, model, expected
):
    configuration = setup(store, monkeypatch, 1)
    _, status, h = run(
        store,
        configuration,
        lambda r: httpx.Response(400, json=payload),
        {**REQUEST, "model": model},
    )
    assert status == expected and store.trace(h["X-Trace-Id"])
    assert store.trace(h["X-Trace-Id"])["attempts"][0]["http_status"] == 400


def test_api_validation_and_models(store, monkeypatch):
    configuration = setup(store, monkeypatch, 1)

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, json=reply()))
        ) as upstream:
            app = create_app(store, upstream, configuration)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app), base_url="http://test"
            ) as api:
                listing = await api.get("/v1/models")
                assert listing.json()["data"][0]["id"] == "p0/chat"
                for body in [
                    [],
                    {},
                    {"messages": []},
                    {"messages": [1], "response_format": []},
                ]:
                    assert (
                        await api.post("/v1/chat/completions", json=body)
                    ).status_code == 400
                assert (
                    await api.post(
                        "/v1/chat/completions",
                        content="invalid",
                        headers={"Content-Type": "application/json"},
                    )
                ).status_code == 400
                assert (
                    await api.post(
                        "/v1/chat/completions",
                        json=REQUEST,
                        headers={"X-Privacy": "typo"},
                    )
                ).status_code == 400
                response = await api.post(
                    "/v1/chat/completions",
                    json=REQUEST,
                    headers={"X-Privacy": "strict"},
                )
                assert response.status_code == 200 and response.headers["X-Trace-Id"]

    asyncio.run(scenario())


def test_double_encoded_tool_arguments_unwrapped(store, monkeypatch):
    # Cloudflare Granite returns function.arguments as a JSON string that
    # decodes to another JSON string; the gateway must emit single encoding.
    configuration = setup(store, monkeypatch, count=1)

    def handler(request):
        arguments = json.dumps('{"pattern": "now header"}')
        return httpx.Response(
            200,
            json=reply(
                tool={"name": "grep_repo", "arguments": arguments},
                finish="tool_calls",
            ),
        )

    payload, status, _ = run(store, configuration, handler)
    assert status == 200
    arguments = payload["choices"][0]["message"]["tool_calls"][0]["function"][
        "arguments"
    ]
    assert json.loads(arguments) == {"pattern": "now header"}


def test_tool_arguments_passthrough_shapes(store, monkeypatch):
    configuration = setup(store, monkeypatch, count=1)
    cases = [
        ('{"a": 1}', {"a": 1}),  # already single-encoded
        ("plain text", "plain text"),  # not JSON: untouched
        ('"plain"', "plain"),  # intended string arg: untouched
        ({"a": 1}, {"a": 1}),  # dict shape: dumped to a string
    ]
    responses = []
    for raw, _ in cases:
        responses.append(
            httpx.Response(
                200,
                json=reply(
                    tool={"name": "lookup", "arguments": raw}, finish="tool_calls"
                ),
            )
        )
    calls = iter(responses)

    def handler(request):
        return next(calls)

    for raw, want in cases:
        payload, status, _ = run(store, configuration, handler)
        assert status == 200
        arguments = payload["choices"][0]["message"]["tool_calls"][0]["function"][
            "arguments"
        ]
        try:
            decoded = json.loads(arguments)
        except ValueError:
            decoded = arguments
        assert decoded == want


CONTENT_PARTS_REQUEST = {
    **REQUEST,
    "model": "route:default",
    "messages": [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "fix the bug"},
                {"type": "text", "text": "in gateway.py"},
            ],
        },
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "read", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": "file text"},
    ],
}


def test_cloudflare_gets_string_content_for_parts_and_null(store, monkeypatch):
    # Workers AI rejects array and null content with HTTP 400 (#1459).
    configuration = setup(store, monkeypatch, count=1, provider_ids=("cloudflare",))
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json=reply())

    _, status, headers = run(store, configuration, handler, CONTENT_PARTS_REQUEST)
    assert status == 200 and headers["X-Provider-Used"] == "cloudflare"
    messages = sent[0]["messages"]
    assert [m["content"] for m in messages] == [
        "fix the bug\nin gateway.py",
        "",
        "file text",
    ]
    assert (
        messages[1]["tool_calls"] == CONTENT_PARTS_REQUEST["messages"][1]["tool_calls"]
    )


def test_other_providers_keep_content_parts_and_null(store, monkeypatch):
    configuration = setup(store, monkeypatch, count=1, provider_ids=("groq",))
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json=reply())

    _, status, _ = run(store, configuration, handler, CONTENT_PARTS_REQUEST)
    assert status == 200
    assert sent[0]["messages"] == CONTENT_PARTS_REQUEST["messages"]


@pytest.mark.parametrize(
    ("content", "expected", "dropped"),
    [
        ("plain", "plain", 0),
        (None, "", 0),
        ([{"type": "text", "text": "a"}, {"type": "text", "text": "b"}], "a\nb", 0),
        ([{"type": "image_url", "image_url": {"url": "x"}}], "", 1),
        ([{"type": "text", "text": "a"}, {"type": "image_url", "text": "x"}], "a", 1),
        (["bare string part", {"type": "text", "text": "a"}], "a", 1),
        ([], "", 0),
        ({"type": "text", "text": "a"}, '{"type": "text", "text": "a"}', 0),
    ],
)
def test_cloudflare_messages_content_shapes(content, expected, dropped):
    messages, count = cloudflare_messages([{"role": "user", "content": content}])
    assert messages == [{"role": "user", "content": expected}]
    assert count == dropped


def test_cloudflare_messages_leaves_other_shapes_and_input_alone():
    original = [{"role": "assistant", "tool_calls": []}, "not a dict"]
    messages, count = cloudflare_messages(original)
    assert messages == [
        {"role": "assistant", "tool_calls": [], "content": ""},
        "not a dict",
    ]
    assert count == 0 and original == [
        {"role": "assistant", "tool_calls": []},
        "not a dict",
    ]
    assert cloudflare_messages(None) == (None, 0)


def test_cloudflare_dropped_parts_are_recorded_and_fallback_gets_the_original(
    store, monkeypatch
):
    configuration = setup(store, monkeypatch, provider_ids=("cloudflare", "groq"))
    request = {
        **CONTENT_PARTS_REQUEST,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "describe"},
                    {"type": "image_url", "image_url": {"url": "https://x.test/a.png"}},
                ],
            }
        ],
    }
    sent = {}

    def handler(request_):
        sent[request_.url.host] = json.loads(request_.content)
        if request_.url.host == "cloudflare.test":
            return httpx.Response(503, json={"error": {"message": "busy"}})
        return httpx.Response(200, json=reply())

    _, status, headers = run(store, configuration, handler, request)
    assert status == 200 and headers["X-Provider-Used"] == "groq"
    assert sent["cloudflare.test"]["messages"] == [
        {"role": "user", "content": "describe"}
    ]
    assert sent["groq.test"]["messages"] == request["messages"]
    first = store.trace(headers["X-Trace-Id"])["attempts"][0]
    assert first["content_conversion"]["dropped_parts"] == 1


@pytest.mark.parametrize(
    "disabled, expected",
    [
        ("", "groq"),
        ("groq,nvidia,openrouter,sambanova,cloudflare", "nebius"),
        ("groq,nvidia,openrouter,sambanova,cloudflare,google", "nebius"),
    ],
)
def test_factory_route_ranks_by_attempt_data_not_provider_order(
    store, monkeypatch, disabled, expected
):
    pool = [
        "nebius",
        "google",
        "groq",
        "nvidia",
        "openrouter",
        "sambanova",
        "cloudflare",
    ]
    config = setup(
        store,
        monkeypatch,
        count=len(pool),
        provider_ids=pool,
        max_output_tokens=128,
        input_price=0.000001,
        output_price=0.000002,
    )
    for provider in pool[2:]:
        model = next(model for model in store.models() if model["provider"] == provider)
        store.replace_models(
            provider, [{**model, "free": True, "input_price": 0, "output_price": 0}]
        )
    monkeypatch.setenv("TWT_DISABLED_PROVIDERS", disabled)
    called = []

    def complete(req):
        called.append(req.url.host)
        return httpx.Response(200, json=reply())

    _, status, headers = run(
        store,
        config,
        complete,
        {
            **REQUEST,
            "model": "route:coding",
            "routing_decision": "factory:review",
            "max_tokens": 32,
        },
        session="factory-route",
    )
    assert status == 200
    assert headers["X-Provider-Used"] == expected
    assert called == [expected + ".test"]


def test_factory_winner_changes_with_price_data(store, monkeypatch):
    pool = ["nebius", "google"]
    config = setup(
        store,
        monkeypatch,
        count=len(pool),
        provider_ids=pool,
        max_output_tokens=128,
        input_price=0.000001,
        output_price=0.000002,
    )
    body = {
        **REQUEST,
        "model": "route:coding",
        "routing_decision": "factory:review",
        "max_tokens": 32,
    }
    handler = lambda req: httpx.Response(200, json=reply())
    # Equal prices: the deterministic model-id tiebreak picks p0 (nebius).
    assert (
        run(store, config, handler, body, session="factory-price")[2]["X-Provider-Used"]
        == "nebius"
    )
    # Raise nebius prices: the winner follows the data, not enumeration order.
    model = next(m for m in store.models() if m["provider"] == "nebius")
    store.replace_models(
        "nebius", [{**model, "input_price": 0.001, "output_price": 0.002}]
    )
    assert (
        run(store, config, handler, body, session="factory-price-2")[2][
            "X-Provider-Used"
        ]
        == "google"
    )


@pytest.mark.parametrize("google_tools", [True, False])
def test_factory_route_with_live_google_catalog_shape(store, monkeypatch, google_tools):
    config = setup(
        store,
        monkeypatch,
        provider_ids=["nebius", "google"],
        input_price=0.000001,
        output_price=0.000002,
    )
    google = next(p for p in providers() if p["id"] == "google")
    row = normalize(
        google,
        {"id": "models/test-catalog-row"},
        {
            f"{google['map_prefix']}/test-catalog-row": {
                "mode": "chat",
                "supports_function_calling": google_tools,
                "max_input_tokens": 100000,
            }
        },
        {},
    )
    store.replace_models("google", [row])
    assert (row["free"], row["input_price"], row["output_price"]) == (True, 0, 0)
    dispatches = []

    def complete(req):
        dispatches.append((req.url.host, json.loads(req.content)["model"]))
        return httpx.Response(200, json=reply())

    _, status, headers = run(
        store,
        config,
        complete,
        {
            **REQUEST,
            "model": "route:coding",
            "routing_decision": "factory:review",
            "max_tokens": 32,
        },
        session="factory-catalog",
    )
    assert status == 200
    expected = ("google", row["id"]) if google_tools else ("nebius", "chat")
    assert headers["X-Provider-Used"] == expected[0]
    assert dispatches == [(f"{expected[0]}.test", expected[1])]


def test_factory_receipt_outcomes_rank_only_the_matching_task(store, monkeypatch):
    config = setup(
        store,
        monkeypatch,
        provider_ids=["groq", "nvidia"],
        free=True,
        input_price=0,
        output_price=0,
        max_output_tokens=128,
    )

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=reply()))
        ) as upstream:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(create_app(store, upstream, config)),
                base_url="http://test",
            ) as api:
                headers = {"X-Session-Id": "factory-rank", "X-Max-Cost-Usd": "0"}
                payload = {
                    **REQUEST,
                    "model": "route:coding",
                    "stream": False,
                    "max_tokens": 32,
                }

                async def call(task):
                    response = await api.post(
                        "/v1/chat/completions",
                        headers=headers,
                        json={**payload, "routing_decision": task},
                    )
                    assert response.status_code == 200, response.text
                    return response.headers["X-Provider-Used"], response.headers[
                        "X-Trace-Id"
                    ]

                provider, trace = await call("factory:issue_brief")
                assert provider == "groq"
                outcome = await api.post(
                    "/v1/receipts/task-outcome",
                    headers=headers,
                    json={"trace_id": trace, "success": False},
                )
                assert outcome.status_code == 200, outcome.text
                receipt = await api.post("/v1/receipts", json={"trace_ids": [trace]})
                assert receipt.json()["receipts"][0]["task_success"] is False
                assert (await call("factory:issue_brief"))[0] == "nvidia"
                assert (await call("factory:review"))[0] == "groq"

    asyncio.run(scenario())


def test_daily_cap_reserves_across_gateway_instances(store, monkeypatch):
    monkeypatch.setenv("TWT_DAILY_BUDGET_USD", "5.00")
    config = setup(store, monkeypatch, count=1, input_price=0, output_price=1)
    calls = []

    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()

        async def respond(req):
            tokens = json.loads(req.content)["max_tokens"]
            calls.append(tokens)
            if tokens == 3:
                entered.set()
                await release.wait()
            return httpx.Response(200, json=reply(completion=tokens))

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(respond)
        ) as upstream:
            first = Gateway(store, upstream, config)
            payload = {**REQUEST, "max_tokens": 2}
            settled = await first.complete(payload, "standard", None)
            assert settled[1] == 200 and store.spend_today() == 2
            pending = asyncio.create_task(
                first.complete({**payload, "max_tokens": 3}, "standard", None)
            )
            try:
                await asyncio.wait_for(entered.wait(), 2)
                reopened = Store(store.path)
                other = Gateway(reopened, upstream, config)
                denied = await other.complete(
                    {**payload, "max_tokens": 1}, "standard", None
                )
                assert (
                    denied[1] == 503 and "daily budget" in denied[0]["error"]["message"]
                )
                assert reopened.spend_today() == 2
            finally:
                release.set()
                accepted = await pending
            assert accepted[1] == 200
            assert reopened.spend_today() == 5
            denied = await other.complete(
                {**payload, "max_tokens": 1}, "standard", None
            )
            assert denied[1] == 503 and "daily budget" in denied[0]["error"]["message"]

    asyncio.run(scenario())
    assert calls == [2, 3]
