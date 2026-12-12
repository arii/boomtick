from collections import defaultdict

ROUTES = ("route:coding", "route:strong", "route:fast", "route:default")


def window_report(store, since, until, limit):
    receipts, rejections = [], []
    spend = defaultdict(lambda: {"settled_cost_usd": 0.0, "unsettled_attempts": 0})
    for trace in store.window_traces(since, until):
        for attempt in trace["attempts"]:
            if not attempt["called"]:
                continue
            provider = spend[attempt["provider"]]
            cost = attempt["cost_usd"]
            if cost is None:
                provider["unsettled_attempts"] += 1
            else:
                provider["settled_cost_usd"] += cost

        status = trace["http_status"]
        rejected = (
            status == 402
            or status == 503
            and not any(a["called"] for a in trace["attempts"])
        )
        if len(receipts) < limit or rejected and len(rejections) < limit:
            receipt = receipt_for_trace(trace)
            del receipt["session_id"]
            receipt.update(timestamp=trace["timestamp"], route=trace["route"])
            if len(receipts) < limit:
                receipts.append(receipt)
            if rejected and len(rejections) < limit:
                rejections.append(receipt)

    routes = {}
    for route in ROUTES:
        trace = store.latest_route_trace(route)
        if trace is None:
            routes[route] = None
        else:
            routes[route] = {
                key: trace[key]
                for key in ("trace_id", "timestamp", "http_status", "provider", "model")
            }
    return {
        "since": since,
        "until": until,
        "receipts": receipts,
        "rejections": rejections,
        "spend_by_provider": [
            {"provider": provider, **spend[provider]} for provider in sorted(spend)
        ],
        "routes": routes,
    }


def receipt_for_trace(trace):
    receipt = {
        key: trace.get(key)
        for key in (
            "trace_id",
            "session_id",
            "provider",
            "model",
            "cost_usd",
            "cost_complete",
            "prompt_tokens",
            "completion_tokens",
            "http_status",
            "cost_upper_bound_usd",
            "cost_basis",
            "billing_status",
            "overloaded_attempts",
            "routing_decision",
            "task_success",
        )
    }
    # Receipt tokens cover every dispatched attempt, not just the
    # successful reply. Keep response-level trace usage unchanged for
    # response quality flags, but reconcile receipts with the report.
    attempts = [a for a in trace["attempts"] if a["called"]]
    receipt["upstream_attempts"] = len(attempts)
    if trace["http_status"] == 402 or (not attempts and trace["http_status"] == 503):
        error = trace["response"]["error"]
        receipt["error_type"] = error["type"]
        receipt["reason"] = error["message"]
    receipt["usage_complete"] = bool(attempts) and all(
        a.get(field) is not None
        for a in attempts
        for field in ("prompt_tokens", "completion_tokens")
    )
    for field in ("prompt_tokens", "completion_tokens"):
        known = sum(a.get(field) or 0 for a in attempts)
        receipt["known_" + field] = known
        receipt[field] = (
            known
            if attempts and all(a.get(field) is not None for a in attempts)
            else None
        )
    return receipt
