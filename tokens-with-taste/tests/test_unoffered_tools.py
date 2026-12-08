import json

import httpx
from test_gateway import REQUEST, reply, run, setup

TOOLS = [
    {
        "type": "function",
        "function": {"name": "read_file", "parameters": {"type": "object"}},
    }
]
BODY = {**REQUEST, "tools": TOOLS}
BAD = {"name": "search_repo", "arguments": "{}"}
GOOD = {"name": "read_file", "arguments": "{}"}
REASON = "upstream HTTP 200: model called a tool not in request.tools"
# setup() prices: 0.001 in, 0.002 out; reply() reports 10 in, 20 out.
COST = 10 * 0.001 + 20 * 0.002


def calls_to(host_tools):
    seen = []

    def handler(request):
        model = json.loads(request.content)["model"]
        seen.append((request.url.host, model))
        return httpx.Response(
            200, json=reply(tool=host_tools[(request.url.host, model)])
        )

    return handler, seen


def test_valid_tool_name_passes_on_the_first_model(store, monkeypatch):
    config = setup(store, monkeypatch)
    handler, seen = calls_to({("p0.test", "chat"): GOOD})
    _, status, headers = run(store, config, handler, BODY)
    assert status == 200 and seen == [("p0.test", "chat")]
    assert store.trace(headers["X-Trace-Id"])["attempts"][0]["reason"] == "success"


def test_unoffered_tool_opens_model_breaker(store, monkeypatch):
    config = setup(store, monkeypatch)
    handler, seen = calls_to({("p0.test", "chat"): BAD, ("p1.test", "chat"): GOOD})
    _, status, headers = run(store, config, handler, BODY)
    assert status == 200
    assert store.trace(headers["X-Trace-Id"])["attempts"][0]["reason"] == REASON
    assert store.model_cooldown("p0", "chat")["reason"] == "unoffered tool cooldown"
    assert run(store, config, handler, BODY)[1] == 200
    assert seen == [("p0.test", "chat"), ("p1.test", "chat"), ("p1.test", "chat")]


def test_requests_without_tools_are_not_checked(store, monkeypatch):
    config = setup(store, monkeypatch)
    handler, seen = calls_to({("p0.test", "chat"): GOOD})
    _, status, headers = run(store, config, handler, REQUEST)
    assert status == 200 and seen == [("p0.test", "chat")]
    assert store.trace(headers["X-Trace-Id"])["attempts"][0]["reason"] == "success"
