#!/usr/bin/env python3
"""Read-only HTTP probe for the Aurora navigation-toggle resource contract."""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
from pathlib import Path
import sys
from typing import Any


HERE = Path(__file__).resolve().parent
AURORA_ROOT = HERE.parent
FIXTURES = HERE / "fixtures" / "aurora-v1.4.0"
PATCH = AURORA_ROOT / "root/www/luci-static/aurora/patches/admin.css"

EXPECTED_RESOURCES: tuple[dict[str, Any], ...] = (
    {
        "path": "/luci-static/resources/menu-aurora.js",
        "role": "navigation-toggle listener and mobile overlay state",
        "sha256": "dfaea56baf3161a801d640c44e38e3f250ab5c6b3f37c2f077cbb6249f54b1f4",
        "bytes": 22665,
        "content_type": "text/javascript",
    },
    {
        "path": "/luci-static/resources/router-aurora.js",
        "role": "conditional SPA router and patch reload",
        "sha256": "d4500d31a150ea5a7eff9dd9e5a62262942a5debf4b82fbf62ff83ce4d0dd964",
        "bytes": 15771,
        "content_type": "text/javascript",
    },
    {
        "path": "/luci-static/aurora/main.css",
        "role": "logged-in shell geometry",
        "sha256": "e05e9834fd1c61e4760b02340c14555cb111a08b577722ffb3a6034cdeca6850",
        "bytes": 185262,
        "content_type": "text/css",
    },
    {
        "path": "/luci-static/aurora/patches/admin.css",
        "role": "admin-prefix toast offset above navigation-toggle",
        "sha256": "2e6840fd222ca2196970be7accf653b43b8323e7d182618745508cc567d00ee1",
        "bytes": 484,
        "content_type": "text/css",
    },
)

LOGIN_STATE_CONTRACT = {
    "page_request": "/cgi-bin/luci/admin/home",
    "button": "#navigation-toggle",
    "always_loaded": (
        "/luci-static/aurora/main.css",
        "/luci-static/aurora/patches/admin.css",
        "/luci-static/resources/menu-aurora.js",
    ),
    "conditional": (
        {
            "path": "/luci-static/resources/router-aurora.js",
            "condition": "window.navigation and NavigateEvent.intercept",
        },
    ),
    "patch_prefixes": ("admin", "admin-home"),
    "click_binding": "menu-aurora.js initNavigationControls() adds one bubble click listener",
    "toast_rule": "body .mud-toasts top: calc(3.5rem + 1rem)",
}


def classify_response(
    expected: dict[str, Any],
    status: int,
    content_type: str | None,
    data: bytes,
) -> dict[str, Any]:
    actual_type = (content_type or "").split(";", 1)[0].strip().lower()
    actual_sha = hashlib.sha256(data).hexdigest()
    record = {
        "path": expected["path"],
        "role": expected["role"],
        "http_status": status,
        "content_type": content_type,
        "bytes": len(data),
        "sha256": actual_sha,
        "expected_sha256": expected["sha256"],
        "ok": (
            status == 200
            and actual_type == expected["content_type"]
            and len(data) == expected["bytes"]
            and actual_sha == expected["sha256"]
        ),
    }
    return record


def _get(
    host: str,
    port: int,
    path: str,
    interface: str | None,
    timeout: float,
) -> tuple[int, str | None, bytes, dict[str, str]]:
    source_address = (interface, 0) if interface else None
    connection = http.client.HTTPConnection(
        host,
        port,
        timeout=timeout,
        source_address=source_address,
    )
    try:
        connection.request(
            "GET",
            path,
            headers={
                "Connection": "close",
                "Accept-Encoding": "identity",
            },
        )
        response = connection.getresponse()
        body = response.read()
        headers = {key.lower(): value for key, value in response.getheaders()}
        return response.status, response.getheader("Content-Type"), body, headers
    finally:
        connection.close()


def probe(
    host: str,
    *,
    port: int = 80,
    interface: str | None = None,
    timeout: float = 6.0,
    boundary_path: str = "/cgi-bin/luci/",
) -> dict[str, Any]:
    records = []
    for expected in EXPECTED_RESOURCES:
        status, content_type, data, _headers = _get(
            host, port, expected["path"], interface, timeout
        )
        records.append(classify_response(expected, status, content_type, data))

    boundary: dict[str, Any]
    try:
        status, content_type, data, headers = _get(
            host, port, boundary_path, interface, timeout
        )
        boundary = {
            "path": boundary_path,
            "http_status": status,
            "content_type": content_type,
            "bytes": len(data),
            "login_required": headers.get("x-luci-login-required"),
            "location": headers.get("location"),
            "authenticated_page_captured": False,
        }
    except OSError as error:
        boundary = {"path": boundary_path, "error": str(error)}

    return {
        "method": "read-only HTTP GET",
        "host": host,
        "port": port,
        "source_interface": interface,
        "resources": records,
        "all_resources_ok": all(record["ok"] for record in records),
        "login_state_contract": LOGIN_STATE_CONTRACT,
        "unauthenticated_boundary": boundary,
        "limitations": [
            "No credentials or session cookies are read, created, or transmitted.",
            "Authenticated DOM and click behavior remain a logged-in browser acceptance item.",
            "Static modules and templates are verified separately from login-state interaction.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", help="device host or IPv4 address")
    parser.add_argument("--port", type=int, default=80)
    parser.add_argument(
        "--interface",
        default=None,
        help="local source address, e.g. the USB NCM address",
    )
    parser.add_argument("--timeout", type=float, default=6.0)
    parser.add_argument(
        "--boundary-path",
        default="/cgi-bin/luci/",
        help="unauthenticated LuCI endpoint to record without login",
    )
    args = parser.parse_args(argv)
    try:
        result = probe(
            args.host,
            port=args.port,
            interface=args.interface,
            timeout=args.timeout,
            boundary_path=args.boundary_path,
        )
    except OSError as error:
        sys.stderr.write(f"http probe failed: {error}\n")
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["all_resources_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
