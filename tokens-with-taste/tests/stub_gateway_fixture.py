"""Serve the real TwT gateway against one stub provider, for cross-process tests.

Used by mcp/src/mcp/twt.integration.test.ts (#1635). This is the production
gateway app (twt.gateway.create_app) with a single loopback stub provider and
one seeded paid model, so the Node side exercises real routing, quote and
cost-ceiling enforcement over HTTP without any provider credential:

    python3 stub_gateway_fixture.py --port P --db PATH --provider-url URL

The stub provider key is a placeholder in an env var the gateway reads; no
real credential is involved and the provider is loopback-only.
"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ.setdefault("TWT_STUB_KEY", "test-only-placeholder")

import uvicorn
from twt.gateway import create_app
from twt.store import Store


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--provider-url", required=True)
    args = parser.parse_args()

    store = Store(str(args.db))
    store.replace_models(
        "stub",
        [
            {
                "id": "chat",
                "provider": "stub",
                "chat": True,
                "free": False,
                "tools": True,
                "json": True,
                "json_schema": True,
                "input_price": 0.0001,
                "output_price": 0.0002,
                "context_length": 100000,
                "rpm": 30,
                "daily": None,
            }
        ],
    )
    configuration = [
        {
            "id": "stub",
            "base_url": args.provider_url,
            "key_env": "TWT_STUB_KEY",
            "strict": True,
            "trains_on_free_tier": False,
        }
    ]
    uvicorn.run(
        create_app(store=store, configuration=configuration),
        host="127.0.0.1",
        port=args.port,
    )


if __name__ == "__main__":
    main()
