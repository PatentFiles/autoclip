"""Phase 5: REAL browser, mobile, accessibility smoke of live and compiled UI.

This tests the public, unauthenticated application; it DOES NOT spoof sessions
or mock live API providers. Database-backed creator workflows are separately
covered by isolated PostgreSQL integration tests.
"""

from __future__ import annotations

import argparse
import functools
import json
import re
import threading
import time
from datetime import UTC, datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        return


def inspect_a11y(page, script: Path):
    if not script.is_file():
        return {"status": "not_available", "reason": "axe-core not installed"}
    try:
        page.add_script_tag(path=str(script))
        result = page.evaluate(
            """async () => {
              const r = await axe.run(document, {
                runOnly: {type: 'tag', values:
                  ['wcag2a','wcag2aa','wcag21a','wcag21aa']}
              });
              return {
                checks: r.passes.length,
                violations: r.violations.map(v => ({
                  id:v.id,impact:v.impact,description:v.description,
                  affectedNodes:v.nodes.length,
                  targets:v.nodes.slice(0,2).map(n => n.target)
                }))
              };
            }"""
        )
        return {"status": "checked", **result}
    except Exception as exc:
        return {"status": "error", "reason": str(exc)[:220]}


def scan_page(page):
    return page.evaluate(
        """() => {
          const focusables = document.querySelectorAll(
            'button:not([disabled]), a[href], input:not([disabled]),select:not([disabled])'
          );
          const overflow = Math.max(
            document.documentElement.scrollWidth,
            document.body?.scrollWidth || 0
          ) - window.innerWidth;
          return {
            heading: document.querySelector('h1')?.innerText || null,
            overflow: Math.max(0,overflow),
            unlabeledButtons: [...document.querySelectorAll('button')]
              .filter(b => !b.getAttribute('aria-label')
                  && !b.textContent?.trim() && !b.getAttribute('title')).length,
            focusableCount: focusables.length,
            viewport:window.innerWidth,
            contentWidth:document.documentElement.scrollWidth
          };
        }"""
    )


def run(
    root: Path,
    axepath: Path,
    output: Path,
    *,
    local_only: bool = False,
    selected_browsers: tuple[str, ...] = ("edge", "chromium", "firefox", "webkit"),
    require_signin: bool = False,
):
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(root)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    local = f"http://127.0.0.1:{server.server_port}"
    hosts = {"compiled": local}
    if not local_only:
        hosts["bolt-live"] = "https://autoclip.bolt.host"
    viewports = [
        ("small-mobile", 320, 740),
        ("mobile", 390, 844),
        ("large-mobile", 430, 932),
        ("tablet", 768, 1024),
        ("desktop", 1440, 900),
    ]
    results = {
        "date": datetime.now(UTC).isoformat(),
        "source": root.as_posix(),
        "tests": [],
        "totals": {},
    }
    screenshot_dir = output.parent / "phase5-browser-evidence"
    screenshot_dir.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as driver:
        for browser_name, browser_type in [
            ("edge", driver.chromium),
            ("chromium", driver.chromium),
            ("firefox", driver.firefox),
            ("webkit", driver.webkit),
        ]:
            if browser_name not in selected_browsers:
                continue
            try:
                browser = (
                    browser_type.launch(channel="msedge", headless=True)
                    if browser_name == "edge"
                    else browser_type.launch(headless=True)
                )
            except Exception as exc:
                results["tests"].append(
                    {
                        "browser": browser_name,
                        "surface": "browser-availability",
                        "passed": False,
                        "error": str(exc)[:500],
                    }
                )
                print("BROWSER_UNAVAILABLE", browser_name, type(exc).__name__, flush=True)
                continue
            try:
                for host, baseurl in hosts.items():
                    for viewport_name, width, height in viewports:
                        record = {
                            "browser": browser_name,
                            "surface": host,
                            "viewport": viewport_name,
                            "width": width,
                        }
                        context = browser.new_context(
                            viewport={"width": width, "height": height},
                            device_scale_factor=1,
                            locale="en-US",
                            color_scheme="light",
                        )
                        page = context.new_page()
                        browser_errors = []
                        resource_errors = []
                        page.on(
                            "pageerror",
                            lambda e, errors=browser_errors: errors.append(str(e)[:300]),
                        )
                        page.on(
                            "response",
                            lambda response, errors=resource_errors, base=baseurl: (
                                errors.append(
                                    f"HTTP {response.status} {response.url.split('?')[0][-95:]}"
                                )
                                if response.status >= 400 and (response.url.startswith(base))
                                else None
                            ),
                        )
                        try:
                            started = time.perf_counter()
                            response = page.goto(
                                baseurl, wait_until="domcontentloaded", timeout=28000
                            )
                            page.locator("h1").first.wait_for(timeout=14000)
                            record["load_ms"] = round((time.perf_counter() - started) * 1000, 1)
                            record["http"] = response.status if response else None
                            record["title"] = page.title()
                            record["sign_in"] = (
                                page.get_by_role(
                                    "heading", name=re.compile(r"Sign in|Connect Supabase")
                                ).count()
                                > 0
                            )
                            sign = scan_page(page)
                            record["login"] = sign
                            record["login_a11y"] = (
                                inspect_a11y(page, axepath)
                                if width in (390, 1440)
                                else {"status": "not_run"}
                            )
                            email = page.locator("input[type=email]").first
                            if email.count():
                                email.fill("not-an-email")
                                record["invalid_email_rejected"] = email.evaluate(
                                    "(node) => !node.checkValidity()"
                                )
                            else:
                                record["invalid_email_rejected"] = None
                            button = page.get_by_role(
                                "button", name=re.compile(r"Explore website", re.I)
                            )
                            record["tour_available"] = button.count() > 0
                            if button.count():
                                button.first.click()
                                page.locator("h1").first.wait_for(timeout=6000)
                                record["tour"] = scan_page(page)
                                record["tour_a11y"] = (
                                    inspect_a11y(page, axepath)
                                    if width in (390, 1440)
                                    else {"status": "not_run"}
                                )
                                nav = []
                                for name in ("Plan & credits", "My jobs", "API keys", "Create"):
                                    link = page.get_by_role("link", name=name)
                                    if link.count():
                                        link.first.click()
                                        page.wait_for_timeout(70)
                                        layout = scan_page(page)
                                        nav.append({"name": name, **layout})
                                record["tour_nav"] = nav
                            else:
                                record["tour"] = None
                                record["tour_nav"] = []
                            # Opening a protected workspace route in a NEW
                            # anonymous tab must not reveal customer projects.
                            guarded = context.new_page()
                            try:
                                guarded.goto(
                                    baseurl + "/#/projects",
                                    wait_until="domcontentloaded",
                                    timeout=18000,
                                )
                                guarded.get_by_role(
                                    "heading", name=re.compile(r"Sign in|Connect Supabase")
                                ).first.wait_for(timeout=9000)
                                record["anonymous_project_guard"] = (
                                    guarded.get_by_role("heading", name="My projects").count() == 0
                                )
                            finally:
                                guarded.close()
                            record["javascript_errors"] = browser_errors[:8]
                            record["resource_errors"] = resource_errors[:8]
                            overflows = [
                                record["login"]["overflow"],
                                record.get("tour", {}).get("overflow", 0)
                                if record.get("tour")
                                else 0,
                                *[row["overflow"] for row in record["tour_nav"]],
                            ]
                            a11y_results = [record["login_a11y"], record.get("tour_a11y", {})]
                            checked = [v for v in a11y_results if v.get("status") != "not_run"]
                            a11y_errors = [
                                violation
                                for scan in checked
                                for violation in scan.get("violations", [])
                            ]
                            record["a11y_violations"] = len(a11y_errors)
                            record["passed"] = (
                                record["http"] == 200
                                and record["sign_in"]
                                and record["tour_available"]
                                and record["anonymous_project_guard"]
                                and (record["invalid_email_rejected"] is not False)
                                and (not require_signin or record["invalid_email_rejected"] is True)
                                and max(overflows) <= 2
                                and not browser_errors
                                and not resource_errors
                                and not a11y_errors
                                and all(scan.get("status") == "checked" for scan in checked)
                            )
                            record["max_overflow"] = max(overflows)
                            if width in (390, 1440) or not record["passed"]:
                                name = f"{browser_name}-{host}-{viewport_name}".replace("/", "_")
                                image = screenshot_dir / f"{name}.png"
                                page.screenshot(path=str(image), full_page=True)
                                record["screenshot"] = str(image)
                        except Exception as exc:
                            record["passed"] = False
                            record["error"] = str(exc)[:650]
                        finally:
                            page.close()
                            context.close()
                        results["tests"].append(record)
                        print(
                            "PASS" if record["passed"] else "FAIL",
                            browser_name,
                            host,
                            viewport_name,
                            "overflow=" + str(record.get("max_overflow", "?")),
                            "errors=" + str(len(record.get("javascript_errors", []))),
                            "axe=" + str(len(record.get("login_a11y", {}).get("violations", []))),
                            flush=True,
                        )
            finally:
                browser.close()

    server.shutdown()
    server.server_close()
    results["totals"] = {
        "cases": len(results["tests"]),
        "passed": sum(bool(x.get("passed")) for x in results["tests"]),
        "failed": sum(x.get("passed") is False for x in results["tests"]),
        "a11y_violations": sum(
            len(r.get(key, {}).get("violations", []))
            for r in results["tests"]
            for key in ("login_a11y", "tour_a11y")
        ),
    }
    output.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print("BROWSER_TOTALS", json.dumps(results["totals"]), flush=True)
    print("SAVED", output, flush=True)
    return 0 if results["totals"]["failed"] == 0 else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--axe", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--local-only", action="store_true")
    parser.add_argument(
        "--browsers",
        nargs="+",
        choices=("edge", "chromium", "firefox", "webkit"),
        default=["edge", "chromium", "firefox", "webkit"],
    )
    parser.add_argument("--require-sign-in-form", action="store_true")
    args = parser.parse_args()
    raise SystemExit(
        run(
            args.folder,
            args.axe,
            args.output,
            local_only=args.local_only,
            selected_browsers=tuple(args.browsers),
            require_signin=args.require_sign_in_form,
        )
    )
