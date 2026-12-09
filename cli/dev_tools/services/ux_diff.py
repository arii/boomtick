"""Compare explicitly served revisions using isolated Chromium contexts."""

from base64 import b64encode
import json
from pathlib import Path
import re
from uuid import uuid4
from urllib.parse import urlsplit

from dev_tools.services.ux_capture import validate_base_url, validate_route

DEFAULT_VIEWPORTS = "1440x900,390x844"
TIMEOUT = 15000
GATED_SEO_FIELDS = {"title", "h1", "robots"}

SNAPSHOT = """() => {
    const text = (value) => value.trim().replace(/\\s+/g, " ");
    const content = (name) => Array.from(document.querySelectorAll("meta[name]"))
        .filter(el => el.name.toLowerCase() === name).map(el => text(el.content));
    const types = new Set();
    const invalidJsonLd = [];
    function collect(value) {
        if (!value || typeof value !== "object") return;
        for (const [key, child] of Object.entries(value)) {
            if (key === "@type") {
                for (const type of [].concat(child)) {
                    if (typeof type === "string") types.add(type);
                }
            } else collect(child);
        }
    }
    for (const script of document.querySelectorAll('script[type="application/ld+json"]')) {
        try { collect(JSON.parse(script.textContent)); }
        catch (error) { invalidJsonLd.push(error.message); }
    }
    const headings = [...document.querySelectorAll("h1")].map(el => text(el.textContent));
    return {
        scroll_width: document.documentElement.scrollWidth,
        inner_width: window.innerWidth,
        broken_images: [...document.images].filter(img => img.naturalWidth === 0)
            .map(img => img.currentSrc || img.src || img.getAttribute("srcset") || "<no source>"),
        seo: {
            title: text(document.title),
            description: content("description"),
            h1: { count: headings.length, text: headings },
            robots: content("robots"),
            canonical: [...document.querySelectorAll('link[rel~="canonical"]')]
                .map(el => el.getAttribute("href")),
            json_ld_types: [...types].sort(),
            invalid_json_ld: invalidJsonLd,
        },
    };
}"""


def _viewports(value):
    result = []
    for token in value.split(","):
        match = re.fullmatch(r"([1-9][0-9]{0,3})x([1-9][0-9]{0,3})", token.strip())
        if not match or any(int(part) > 4096 for part in match.groups()):
            raise ValueError("Viewports must be WIDTHxHEIGHT with dimensions 1–4096")
        size = dict(zip(("width", "height"), map(int, match.groups())))
        if size not in result:
            result.append(size)
    return result


def _capture(browser, url, viewport, screenshot, playwright_error):
    result = {
        "url": url,
        "final_url": None,
        "http_status": None,
        "capture_error": None,
        "screenshot": None,
        "console_errors": [],
        "page_errors": [],
    }
    context = browser.new_context(viewport=viewport)
    try:
        page = context.new_page()
        page.on(
            "console",
            lambda event: (
                result["console_errors"].append(
                    {"text": event.text, "url": event.location.get("url", "")}
                )
                if event.type == "error"
                else None
            ),
        )
        page.on("pageerror", lambda error: result["page_errors"].append(str(error)))
        response = page.goto(url, wait_until="load", timeout=TIMEOUT)
        result["final_url"] = page.url
        if response is None:
            raise ValueError("Navigation returned no HTTP response")
        result["http_status"] = response.status
        page.evaluate("""async () => {
            for (const image of document.images) image.loading = "eager";
            await new Promise(resolve => requestAnimationFrame(resolve));
        }""")
        page.wait_for_function(
            "Array.from(document.images).every(img => img.complete)", timeout=TIMEOUT
        )
        page.evaluate("window.scrollTo({top: 0, left: 0, behavior: 'instant'})")
        page.screenshot(path=str(screenshot), animations="disabled", timeout=TIMEOUT)
        result.update(page.evaluate(SNAPSHOT))
        result["screenshot"] = screenshot.name
    except (playwright_error, ValueError) as exc:
        result["capture_error"] = str(exc)
    finally:
        context.close()
    return result


def _side_by_side(browser, base, head, output, viewport):
    page = browser.new_page(viewport={**viewport, "width": viewport["width"] * 2})
    try:
        images = [b64encode(path.read_bytes()).decode("ascii") for path in (base, head)]
        page.set_content(
            '<body style="margin:0;display:flex">'
            + "".join(
                f'<img src="data:image/png;base64,{png}" alt="{side}">'
                for side, png in zip(("before", "after"), images)
            )
            + "</body>"
        )
        page.screenshot(path=str(output), timeout=TIMEOUT)
    finally:
        page.close()


def _new_values(before, after, left, right):
    def normalize(value, snapshot):
        url = urlsplit(snapshot["final_url"])
        origin = f"{url.scheme}://{url.netloc}"
        return value.replace(origin, "<origin>")

    baseline = {normalize(value, before) for value in left}
    return list(
        dict.fromkeys(
            value for value in right if normalize(value, after) not in baseline
        )
    )


def _compare(before, after):
    issues = []
    for side, snapshot in (("base", before), ("head", after)):
        if snapshot["capture_error"]:
            issues.append(
                {
                    "kind": "capture_error",
                    "side": side,
                    "detail": snapshot["capture_error"],
                }
            )
    if issues:
        return issues, {}

    if after["http_status"] >= 400:
        issues.append(
            {
                "kind": "http_status",
                "base": before["http_status"],
                "head": after["http_status"],
            }
        )
    if (
        after["scroll_width"] > after["inner_width"]
        and before["scroll_width"] <= before["inner_width"]
    ):
        issues.append(
            {
                "kind": "horizontal_overflow",
                "scroll_width": after["scroll_width"],
                "inner_width": after["inner_width"],
            }
        )

    def values(snapshot, field):
        if field == "console_errors":
            return [f"{event['text']} ({event['url']})" for event in snapshot[field]]
        return snapshot[field]

    for field in ("broken_images", "console_errors", "page_errors"):
        for value in _new_values(
            before, after, values(before, field), values(after, field)
        ):
            issues.append({"kind": field, "detail": value})

    changes = {
        key: {"base": value, "head": after["seo"][key]}
        for key, value in before["seo"].items()
        if value != after["seo"][key]
    }
    for field in changes:
        if field in GATED_SEO_FIELDS:
            issues.append({"kind": "seo_change", "field": field, **changes[field]})
    return issues, changes


def _markdown(report):
    lines = ["# UX revision diff", "", f"Verdict: **{report['status']}**", ""]
    if report["browser_error"]:
        lines.extend(
            [
                "Browser failed:",
                "",
                "    " + report["browser_error"].replace("\n", "\n    "),
                "",
            ]
        )
    for pair in report["pairs"]:
        viewport = pair["viewport"]
        route = json.dumps(pair["route"]).replace("`", "&#96;")
        lines += [f"## {route} — {viewport['width']}×{viewport['height']}", ""]
        if pair["comparison_screenshot"]:
            lines += [
                f"![Before (left) and after (right)]({pair['comparison_screenshot']})",
                "",
            ]
        lines += [
            f"- HTTP: {pair['base']['http_status']} → {pair['head']['http_status']}",
            f"- Regressions or capture failures: {len(pair['regressions'])}",
            f"- Changed SEO/DOM fields: {', '.join(pair['seo_diff']) or 'none'}",
            "",
        ]
        for detail in (
            *pair["regressions"],
            *({"field": name, **change} for name, change in pair["seo_diff"].items()),
        ):
            lines.append("    " + json.dumps(detail, ensure_ascii=False))
        lines.append("")
    return "\n".join(lines)


def compare_revisions(base_url, head_url, routes, viewports, output_dir: Path):
    base_url, head_url = validate_base_url(base_url), validate_base_url(head_url)
    routes = list(
        dict.fromkeys(validate_route(route.strip()) for route in routes.split(","))
    )
    viewports = _viewports(viewports)
    run_dir = output_dir / uuid4().hex
    run_dir.mkdir(parents=True, exist_ok=False)
    report = {
        "base_url": base_url,
        "head_url": head_url,
        "browser_error": None,
        "pairs": [],
        "json_path": str(run_dir / "report.json"),
        "markdown_path": str(run_dir / "report.md"),
    }
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        report["browser_error"] = (
            "Install Python Playwright and run python -m playwright install chromium"
        )
    else:
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                try:
                    for route in routes:
                        for viewport in viewports:
                            stem = f"{len(report['pairs'])}-{viewport['width']}x{viewport['height']}"
                            before_path = run_dir / f"{stem}-before.png"
                            after_path = run_dir / f"{stem}-after.png"
                            before = _capture(
                                browser, base_url + route, viewport, before_path, Error
                            )
                            after = _capture(
                                browser, head_url + route, viewport, after_path, Error
                            )
                            comparison = None
                            if before["screenshot"] and after["screenshot"]:
                                comparison = run_dir / f"{stem}-comparison.png"
                                _side_by_side(
                                    browser,
                                    before_path,
                                    after_path,
                                    comparison,
                                    viewport,
                                )
                            issues, changes = _compare(before, after)
                            report["pairs"].append(
                                {
                                    "route": route,
                                    "viewport": viewport,
                                    "base": before,
                                    "head": after,
                                    "comparison_screenshot": comparison.name
                                    if comparison
                                    else None,
                                    "regressions": issues,
                                    "seo_diff": changes,
                                }
                            )
                finally:
                    browser.close()
        except Error as exc:
            report["browser_error"] = str(exc)
    failed = report["browser_error"] or any(
        pair["regressions"] for pair in report["pairs"]
    )
    report["status"] = "error" if failed else "success"
    Path(report["json_path"]).write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    Path(report["markdown_path"]).write_text(_markdown(report), encoding="utf-8")
    return report
