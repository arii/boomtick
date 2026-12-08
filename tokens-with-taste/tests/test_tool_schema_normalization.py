import copy
import json

import httpx
from test_gateway import REQUEST, reply, run, setup
from twt.gateway import normalize_tool_schemas


def _pr_search_tools():
    return [
        {
            "type": "function",
            "function": {
                "name": "github_pr",
                "description": "View or search pull requests.",
                "parameters": {
                    "$schema": "https://json-schema.org/draft/2020-12/schema",
                    "$defs": {
                        "GithubPrSearch": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "state": {
                                    "anyOf": [
                                        {
                                            "enum": ["open", "closed", "all"],
                                            "type": "string",
                                        },
                                        {"type": "null"},
                                    ],
                                    "default": "open",
                                    "description": "PR state filter.",
                                },
                                "labels": {
                                    "oneOf": [
                                        {"type": "array", "items": {"type": "string"}},
                                        {"type": "null"},
                                    ],
                                    "description": "Filter by labels.",
                                },
                            },
                        }
                    },
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "prNumber": {"type": "integer"},
                        "search": {
                            "$ref": "#/$defs/GithubPrSearch",
                            "description": "Search PRs.",
                        },
                    },
                },
            },
        }
    ]


def test_normalize_tool_schemas_inlines_refs_unwraps_nullables_and_preserves_input():
    original = _pr_search_tools()
    snapshot = copy.deepcopy(original)

    cleaned = normalize_tool_schemas(original, provider_id="openai")
    assert original == snapshot

    params = cleaned[0]["function"]["parameters"]
    assert "$defs" not in params
    assert "$schema" not in params
    assert params["additionalProperties"] is False

    search = params["properties"]["search"]
    assert "$ref" not in search
    assert search["type"] == "object"
    assert search["description"] == "Search PRs."
    assert search["properties"]["state"] == {
        "enum": ["open", "closed", "all"],
        "type": "string",
        "default": "open",
        "description": "PR state filter.",
    }
    assert search["properties"]["labels"] == {
        "type": "array",
        "items": {"type": "string"},
        "description": "Filter by labels.",
    }


def test_normalize_tool_schemas_strips_additional_properties_for_google_only():
    tools = _pr_search_tools()
    google_clean = normalize_tool_schemas(tools, provider_id="google")
    params = google_clean[0]["function"]["parameters"]
    assert "additionalProperties" not in params
    assert "additionalProperties" not in params["properties"]["search"]


def test_normalize_tool_schemas_handles_definitions_and_cycles():
    tools = [
        {
            "type": "function",
            "function": {
                "name": "tree",
                "parameters": {
                    "definitions": {
                        "Node": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "next": {"$ref": "#/definitions/Node"},
                            },
                        }
                    },
                    "type": "object",
                    "properties": {"root": {"$ref": "#/definitions/Node"}},
                },
            },
        }
    ]
    cleaned = normalize_tool_schemas(tools)
    root = cleaned[0]["function"]["parameters"]["properties"]["root"]
    assert "definitions" not in cleaned[0]["function"]["parameters"]
    assert root["properties"]["name"] == {"type": "string"}
    assert root["properties"]["next"] == {"type": "object"}


def test_gateway_dispatches_normalized_tool_schemas(store, monkeypatch):
    configuration = setup(store, monkeypatch, count=1)
    captured = {}

    def handler(request):
        captured["payload"] = json.loads(request.content)
        return httpx.Response(200, json=reply())

    body = {**REQUEST, "tools": _pr_search_tools()}
    assert run(store, configuration, handler, body=body)[1] == 200
    params = captured["payload"]["tools"][0]["function"]["parameters"]
    assert "$defs" not in params
    assert "$schema" not in params
    assert "$ref" not in params["properties"]["search"]
    assert "anyOf" not in params["properties"]["search"]["properties"]["state"]
