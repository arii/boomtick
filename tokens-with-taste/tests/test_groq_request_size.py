"""Groq 413s: skip requests over the model TPM limit and never retry a size Groq rejected."""

import asyncio

import httpx
from test_gateway import REQUEST, reply, setup
from twt.gateway import Gateway, estimate_request_tokens


def groq_first(store, monkeypatch, tpm=8000):
    configuration = setup(store, monkeypatch, provider_ids=("groq", "other"))
    models = store.models()
    for m in models:
        if m["provider"] == "groq":
            m["tpm"] = tpm
    store.replace_models("groq", [m for m in models if m["provider"] == "groq"])
    return configuration


def big(chars):
    return {**REQUEST, "messages": [{"role": "user", "content": "x" * chars}]}


def run_all(store, configuration, handler, bodies):
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            gateway = Gateway(store, client, configuration)
            return [await gateway.complete(body) for body in bodies]

    return asyncio.run(scenario())


def test_oversized_request_skips_groq_without_sending(store, monkeypatch):
    configuration = groq_first(store, monkeypatch)
    hosts = []

    def handler(request):
        hosts.append(request.url.host)
        return httpx.Response(200, json=reply())

    [(_, status, headers)] = run_all(store, configuration, handler, [big(40000)])
    assert status == 200 and headers["X-Provider-Used"] == "other"
    assert hosts == ["other.test"]
    groq = store.trace(headers["X-Trace-Id"])["attempts"][0]
    assert groq["called"] is False
    assert (
        groq["reason"].startswith("request too large") and "8000 TPM" in groq["reason"]
    )


def test_request_within_limit_still_goes_to_groq(store, monkeypatch):
    configuration = groq_first(store, monkeypatch)
    hosts = []

    def handler(request):
        hosts.append(request.url.host)
        return httpx.Response(200, json=reply())

    [(_, status, _)] = run_all(store, configuration, handler, [big(4000)])
    assert status == 200 and hosts == ["groq.test"]


def test_max_tokens_counts_toward_size():
    assert estimate_request_tokens({**big(400), "max_tokens": 500}) > 500


TPM_413 = (
    "Request too large for model `openai/gpt-oss-120b` in organization `org_x` "
    "service tier `on_demand` on tokens per minute (TPM): Limit 8000, Requested 8734, "
    "please reduce your message size and try again."
)
TPM_429 = (
    "Rate limit reached for model `openai/gpt-oss-120b` in organization `org_x` "
    "service tier `on_demand` on tokens per minute (TPM): Limit 8000, Used 5845, "
    "Requested 6776. Please try again in 34.6575s."
)


def groq_error(status, message):
    return httpx.Response(status, json={"error": {"message": message}})
