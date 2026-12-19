#!/usr/bin/env python3
"""Offline browser regression probe for Aurora's mobile navigation toggle.

The probe reproduces the E5 toast overlay with the pinned Aurora 1.4.0 CSS and
menu script, compares the unpatched and patched layouts, and exercises touch,
Playwright actionability, SVG/button hit testing, toast dismissal, and CDP
listener registration.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from playwright.sync_api import (
    Page,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)


HERE = Path(__file__).resolve().parent
WORKSPACE = HERE.parents[4]
E5_ROOT = HERE.parents[3]
COMMON_JS = (
    E5_ROOT
    / "openwrt/luci-app-t551m/htdocs/luci-static/resources/mu300/common.js"
)
AURORA_DIR = HERE / "fixtures/aurora-v1.4.0"
PATCH_CSS = HERE.parent / "root/www/luci-static/aurora/patches/admin.css"
OVERLAY_MENU = HERE.parent / "root/www/luci-static/resources/menu-aurora.js"
OVERLAY_ROUTER = HERE.parent / "root/www/luci-static/resources/router-aurora.js"
DEFAULT_CHROME = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")

EXPECTED_FIXTURES = {
    "main.css": "e05e9834fd1c61e4760b02340c14555cb111a08b577722ffb3a6034cdeca6850",
    "menu-aurora.js": "dfaea56baf3161a801d640c44e38e3f250ab5c6b3f37c2f077cbb6249f54b1f4",
    "header.ut": "05546e10118b6a0d99c2ee0fe307dc4df19b98b00a005644f98772c9ff98e863",
    "footer.ut": "05f4a1be8f5ac7ff6bfb63c353116c6296228bfc4bcfc47895c88e154250e6a4",
    "router-aurora.js": "d4500d31a150ea5a7eff9dd9e5a62262942a5debf4b82fbf62ff83ce4d0dd964",
}

PAGE_HTML = """<!doctype html>
<html lang="zh-CN" data-darkmode="__DARKMODE__">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0, user-scalable=no">
  <link id="aurora-main" rel="stylesheet" data-luci-shell
    href="http://nx302j.test/luci-static/aurora/main.css">
  __PATCH_LINK__
</head>
<body data-nav-type="mega-menu" data-page="admin-home"
  data-asset-version="1.4.0" data-patches="admin.css">
  <header>
    <div class="header-content">
      <div class="navigation-controls">
        <button class="navigation-toggle" id="navigation-toggle" type="button"
          title="导航" aria-label="导航"
          aria-controls="mobile-menu-overlay" aria-expanded="false">
          <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="2"
            stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <line class="navigation-toggle-line navigation-toggle-line-top"
              x1="2.5" y1="5" x2="17.5" y2="5"></line>
            <line class="navigation-toggle-line navigation-toggle-line-middle"
              x1="2.5" y1="10" x2="17.5" y2="10"></line>
            <line class="navigation-toggle-line navigation-toggle-line-bottom"
              x1="2.5" y1="15" x2="17.5" y2="15"></line>
          </svg>
        </button>
      </div>
      <a class="brand" href="/">NX302J</a>
      <ul class="nav" id="topmenu" style="display:none"></ul>
      <button class="cmdk-trigger" id="cmdk-trigger" type="button" aria-label="导航"></button>
      <div id="indicators" class="pull-right"></div>
    </div>
    <div class="desktop-menu-container">
      <div class="desktop-menu-sheet"><div class="desktop-menu-canvas"></div></div>
      <div class="desktop-menu-board" aria-hidden="true"></div>
    </div>
  </header>
  <div class="desktop-menu-overlay"></div>
  <div class="mobile-menu-overlay" id="mobile-menu-overlay">
    <nav class="mobile-nav" aria-label="导航">
      <div class="mobile-nav-body">
        <div class="mobile-nav-label">导航</div>
        <ul class="mobile-nav-list" id="mobile-nav-list"></ul>
      </div>
      <div class="mobile-nav-footer">
        <div class="mobile-nav-footer-action" id="mobile-nav-footer-action"></div>
      </div>
    </nav>
  </div>
  <main id="maincontent"><div id="view"><div class="mud"><h2>状态看板</h2></div></div></main>
</body>
</html>
"""

SCENARIOS = {
    "clean": None,
    "short_toast": ("toast", "已保存", "success", 3500),
    "long_toast": (
        "toast",
        "设置已保存；当前模组未就绪或射频已关闭，已跳过重连",
        "info",
        3500,
    ),
    "long_error": (
        "toast",
        "设置已接受，但重连失败：operation_busy，另一项网络设置仍在执行，请稍后重试",
        "error",
        6000,
    ),
    "busy_toast": ("toast", "正在保存短信转发设置…", "busy", 0),
    "sms_notify": (
        "notify",
        "新短信 · 10086",
        "您的流量套餐即将到期，请及时续费并核对当前套餐余量。",
        "success",
        6000,
    ),
}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_fixtures() -> dict[str, str]:
    actual = {name: sha256(AURORA_DIR / name) for name in EXPECTED_FIXTURES}
    mismatches = [
        f"{name}: expected {EXPECTED_FIXTURES[name]}, found {digest}"
        for name, digest in actual.items()
        if digest != EXPECTED_FIXTURES[name]
    ]
    if mismatches:
        raise SystemExit("Fixture mismatch:\n" + "\n".join(mismatches))
    for name, path in (
        ("menu-aurora.js", OVERLAY_MENU),
        ("router-aurora.js", OVERLAY_ROUTER),
    ):
        digest = sha256(path)
        if digest != EXPECTED_FIXTURES[name]:
            raise SystemExit(
                f"Overlay mismatch for {path}: "
                f"expected {EXPECTED_FIXTURES[name]}, found {digest}"
            )
        actual[f"overlay:{name}"] = digest
    actual["common.js"] = sha256(COMMON_JS)
    actual["admin.css"] = sha256(PATCH_CSS)
    return actual


def page_html(dark: bool, patched: bool) -> str:
    patch_link = ""
    if patched:
        patch_link = (
            '<link id="aurora-admin-patch" rel="stylesheet" '
            'data-luci-patch="admin" '
            'href="http://nx302j.test/luci-static/aurora/patches/admin.css?v=1.4.0">'
        )
    return (
        PAGE_HTML.replace("__DARKMODE__", "true" if dark else "false")
        .replace("__PATCH_LINK__", patch_link)
    )


def open_page(
    browser,
    width: int,
    *,
    theme: str,
    motion: str,
    patched: bool,
    serve_modules: bool = True,
) -> tuple[Page, list[str]]:
    page = browser.new_page(
        viewport={"width": width, "height": 800},
        has_touch=True,
        is_mobile=True,
        device_scale_factor=2.75,
        reduced_motion=motion,
    )
    page_errors: list[str] = []
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    html = page_html(dark=(theme == "dark"), patched=patched)
    common = COMMON_JS.read_text(encoding="utf-8")
    menu = OVERLAY_MENU.read_text(encoding="utf-8")
    router = OVERLAY_ROUTER.read_text(encoding="utf-8")
    main_css = (AURORA_DIR / "main.css").read_text(encoding="utf-8")
    patch_css = PATCH_CSS.read_text(encoding="utf-8")

    def route_request(route) -> None:
        url = route.request.url
        path = urlsplit(url).path
        if path.endswith("/luci-static/aurora/main.css"):
            route.fulfill(body=main_css, content_type="text/css; charset=utf-8")
        elif path.endswith("/luci-static/aurora/patches/admin.css"):
            route.fulfill(body=patch_css, content_type="text/css; charset=utf-8")
        elif path.endswith("/luci-static/resources/menu-aurora.js"):
            if serve_modules:
                route.fulfill(
                    body=menu,
                    content_type="application/javascript; charset=utf-8",
                )
            else:
                route.fulfill(status=404, body="")
        elif path.endswith("/luci-static/resources/router-aurora.js"):
            if serve_modules:
                route.fulfill(
                    body=router,
                    content_type="application/javascript; charset=utf-8",
                )
            else:
                route.fulfill(status=404, body="")
        elif path.endswith((".woff2", "favicon.ico")):
            route.fulfill(status=204, body="")
        elif path == "/cgi-bin/luci/admin/home":
            route.fulfill(body=html, content_type="text/html; charset=utf-8")
        else:
            route.fulfill(status=404, body="")

    page.route("http://nx302j.test/**", route_request)
    page.goto("http://nx302j.test/cgi-bin/luci/admin/home")
    page.evaluate(
        """common => {
          window.rpc = { declare: () => function() { return Promise.resolve({}); } };
          const valueClass = { extend: value => value };
          const constructibleClass = {
            extend: value => {
              function Base() {
                if (typeof this.__init__ === 'function') {
                  this.__init__.apply(this, arguments);
                }
              }
              Object.assign(Base.prototype, value);
              return Base;
            }
          };
          const moduleLoads = {};
          const moduleStates = {};
          window.__moduleLoadStates = moduleStates;
          window.__auroraMenuError = null;
          window.L = {
            env: { lang: 'zh-CN', dispatchpath: ['admin', 'home'] },
            url: (...parts) => '/cgi-bin/luci/' + parts.join('/'),
            require: name => {
              if (moduleLoads[name]) return moduleLoads[name];
              const url = '/luci-static/resources/' + name.replace(/\\./g, '/') + '.js';
              moduleLoads[name] = fetch(url).then(response => {
                if (!response.ok) {
                  const error = new Error(
                    `HTTP error ${response.status} while loading class file "${url}"`
                  );
                  error.status = response.status;
                  throw error;
                }
                return response.text();
              }).then(source => {
                if (name === 'menu-aurora') {
                  const Menu = new Function('baseclass', 'ui', 'L', '_', 'E', source)(
                    constructibleClass, ui, L, _, E
                  );
                  window.menu = new Menu();
                  moduleStates[name] = 'loaded';
                  return window.menu;
                }
                moduleStates[name] = 'fetched';
                return { source };
              });
              return moduleLoads[name];
            }
          };
          window._ = value => value;
          window.E = () => document.createElement('div');
          window.ui = { menu: { load: () => new Promise(() => {}) }, changes: {} };
          window.M = new Function('rpc', 'baseclass', 'L', common)(
            rpc, valueClass, L
          );
          M.injectCss();
          return L.require('menu-aurora').then(() => {
            if (window.navigation) return L.require('router-aurora');
          }).catch(error => {
            window.__auroraMenuError = error instanceof Error ? error.message : String(error);
          });
        }""",
        common,
    )
    return page, page_errors


def show_scenario(page: Page, name: str) -> None:
    scenario = SCENARIOS[name]
    if scenario is None:
        return
    if scenario[0] == "toast":
        _, text, kind, timeout = scenario
        page.evaluate(
            """([text, kind, timeout]) => {
              M.toast(text, {type: kind, timeout});
            }""",
            [text, kind, timeout],
        )
    else:
        _, title, message, kind, timeout = scenario
        page.evaluate(
            """([title, message, kind, timeout]) => {
              M.notify(title, message, {type: kind, timeout});
            }""",
            [title, message, kind, timeout],
        )
    # Wait for the entry animation to settle before measuring opacity/geometry.
    page.wait_for_function(
        """() => {
          const toast = document.querySelector('.mud-toast');
          return !toast || Number.parseFloat(getComputedStyle(toast).opacity) >= 0.99;
        }""",
        timeout=2000,
    )


def navigation_state(page: Page) -> dict[str, Any]:
    return page.evaluate(
        """() => {
          const button = document.querySelector('#navigation-toggle');
          return {
            ariaExpanded: button.getAttribute('aria-expanded'),
            overlayOpen: document.querySelector('#mobile-menu-overlay')
              .classList.contains('mobile-menu-open'),
            bodyOpen: document.body.classList.contains('mobile-navigation-open'),
            toastCount: document.querySelectorAll('.mud-toast').length
          };
        }"""
    )


def measure(page: Page) -> dict[str, Any]:
    return page.evaluate(
        """() => {
          const button = document.querySelector('#navigation-toggle');
          const header = button.closest('header');
          const toast = document.querySelector('.mud-toast');
          const wrap = document.querySelector('.mud-toasts');
          const br = button.getBoundingClientRect();
          const cx = br.left + br.width / 2;
          const cy = br.top + br.height / 2;
          const describe = node => node ? {
            tag: node.tagName?.toLowerCase() || null,
            id: node.id || '',
            cls: typeof node.className === 'string' ? node.className : ''
          } : null;
          const hit = document.elementFromPoint(cx, cy);
          const stack = document.elementsFromPoint(cx, cy).map(describe).slice(0, 8);
          const box = node => {
            if (!node) return null;
            const r = node.getBoundingClientRect();
            return {x:r.x, y:r.y, width:r.width, height:r.height,
                    left:r.left, top:r.top, right:r.right, bottom:r.bottom};
          };
          const style = node => node ? {
            pointerEvents: getComputedStyle(node).pointerEvents,
            zIndex: getComputedStyle(node).zIndex,
            position: getComputedStyle(node).position,
            top: getComputedStyle(node).top,
            left: getComputedStyle(node).left,
            display: getComputedStyle(node).display,
            visibility: getComputedStyle(node).visibility,
            opacity: getComputedStyle(node).opacity
          } : null;
          return {
            viewport: {width: innerWidth, height: innerHeight},
            buttonBox: box(button),
            buttonPoint: {x: cx, y: cy},
            headerBox: box(header),
            toastBox: box(toast),
            wrapperBox: box(wrap),
            hit: describe(hit),
            hitInsideButton: button.contains(hit),
            hitInsideToast: toast ? toast.contains(hit) : false,
            stack,
            buttonStyle: style(button),
            headerStyle: style(header),
            wrapperStyle: style(wrap),
            toastStyle: style(toast),
            stylesOrder: [
              ...document.querySelectorAll('head link[rel="stylesheet"], head style')
            ].map(node => node.id || node.tagName.toLowerCase()),
            ariaExpanded: button.getAttribute('aria-expanded'),
            overlayOpen: document.querySelector('#mobile-menu-overlay')
              .classList.contains('mobile-menu-open'),
            bodyOpen: document.body.classList.contains('mobile-navigation-open'),
            bodyOverflow: document.body.style.overflow,
            toastCount: document.querySelectorAll('.mud-toast').length
          };
        }"""
    )


def listener_count(page: Page) -> list[dict[str, Any]]:
    client = page.context.new_cdp_session(page)
    try:
        client.send("DOM.enable")
        document = client.send("DOM.getDocument")
        node = client.send(
            "DOM.querySelector",
            {"nodeId": document["root"]["nodeId"], "selector": "#navigation-toggle"},
        )
        remote = client.send("DOM.resolveNode", {"nodeId": node["nodeId"]})
        listeners = client.send(
            "DOMDebugger.getEventListeners",
            {"objectId": remote["object"]["objectId"]},
        )["listeners"]
    finally:
        client.detach()
    return [
        {
            "type": item["type"],
            "useCapture": item["useCapture"],
            "passive": item["passive"],
            "lineNumber": item.get("lineNumber"),
        }
        for item in listeners
    ]


def probe_touch(
    browser,
    width: int,
    name: str,
    *,
    theme: str,
    motion: str,
    patched: bool,
) -> dict[str, Any]:
    page, errors = open_page(
        browser, width, theme=theme, motion=motion, patched=patched
    )
    try:
        show_scenario(page, name)
        before = measure(page)
        listeners_before = listener_count(page)
        point = before["buttonPoint"]
        page.touchscreen.tap(point["x"], point["y"])
        page.wait_for_timeout(80)
        after_tap = navigation_state(page)
        listeners_after = listener_count(page)

        after_close = None
        after_toast_tap = None
        if after_tap["overlayOpen"]:
            if name == "sms_notify" and before["toastBox"]:
                toast = before["toastBox"]
                page.touchscreen.tap(
                    toast["left"] + toast["width"] / 2,
                    toast["top"] + toast["height"] / 2,
                )
                page.wait_for_timeout(40)
                after_toast_tap = navigation_state(page)
            page.touchscreen.tap(point["x"], point["y"])
            page.wait_for_timeout(80)
            after_close = navigation_state(page)
        return {
            "before": before,
            "afterTap": after_tap,
            "afterClose": after_close,
            "afterToastTap": after_toast_tap,
            "listenersBefore": listeners_before,
            "listenersAfter": listeners_after,
            "pageErrors": errors,
        }
    finally:
        page.close()


def probe_playwright_click(
    browser,
    width: int,
    name: str,
    *,
    theme: str,
    motion: str,
    patched: bool,
) -> dict[str, Any]:
    page, errors = open_page(
        browser, width, theme=theme, motion=motion, patched=patched
    )
    try:
        show_scenario(page, name)
        result: dict[str, Any] = {}
        try:
            page.locator("#navigation-toggle").click(timeout=400)
            result["actionability"] = "clicked"
        except PlaywrightTimeoutError as error:
            result["actionability"] = "timeout"
            result["timeout"] = str(error).splitlines()[0]
        result["after"] = navigation_state(page)
        result["pageErrors"] = errors
        return result
    finally:
        page.close()


def probe_missing_modules(browser) -> dict[str, Any]:
    """Model the historical NX302J 0.6 payload where both JS modules returned 404."""
    page, errors = open_page(
        browser,
        360,
        theme="light",
        motion="no-preference",
        patched=True,
        serve_modules=False,
    )
    try:
        before = measure(page)
        listeners = listener_count(page)
        point = before["buttonPoint"]
        page.touchscreen.tap(point["x"], point["y"])
        page.wait_for_timeout(80)
        state = page.evaluate(
            """() => ({
              hasMenu: Boolean(window.menu),
              moduleError: window.__auroraMenuError,
              moduleStates: window.__moduleLoadStates || {}
            })"""
        )
        return {
            "before": before,
            "listeners": listeners,
            "afterTap": navigation_state(page),
            "state": state,
            "pageErrors": errors,
        }
    finally:
        page.close()


def verify_missing_modules(
    failures: list[str],
    result: dict[str, Any],
) -> None:
    label = "missing-modules/patched/light/no-preference/360"
    before = result["before"]
    if result["pageErrors"]:
        add_failure(failures, label, f"page errors: {result['pageErrors']}")
    if not before["hitInsideButton"]:
        add_failure(
            failures,
            label,
            f"button center was not reachable: hit={before['hit']}",
        )
    if result["listeners"]:
        add_failure(
            failures,
            label,
            f"missing module still registered listeners: {result['listeners']}",
        )
    state = result["state"]
    if state["hasMenu"]:
        add_failure(failures, label, "menu module instantiated despite HTTP 404")
    error = state.get("moduleError") or ""
    if "HTTP error 404" not in error:
        add_failure(
            failures,
            label,
            f"expected HTTP 404 module error, got {error!r}",
        )
    after = result["afterTap"]
    if (
        after["overlayOpen"]
        or after["bodyOpen"]
        or after["ariaExpanded"] != "false"
    ):
        add_failure(
            failures,
            label,
            f"button became active without menu-aurora: {after}",
        )


def add_failure(failures: list[str], label: str, message: str) -> None:
    failures.append(f"{label}: {message}")


def check_listeners(
    failures: list[str],
    label: str,
    result: dict[str, Any],
) -> None:
    listeners = result["listenersBefore"]
    clicks = [item for item in listeners if item["type"] == "click"]
    if len(clicks) != 1:
        add_failure(failures, label, f"expected one click listener, got {listeners}")
    elif clicks[0]["useCapture"]:
        add_failure(failures, label, f"click listener uses capture: {clicks[0]}")
    if result["listenersAfter"] != listeners:
        add_failure(
            failures,
            label,
            f"listener set changed: {listeners} -> {result['listenersAfter']}",
        )
    if result["pageErrors"]:
        add_failure(failures, label, f"page errors: {result['pageErrors']}")


def verify_patched(
    failures: list[str],
    label: str,
    width: int,
    name: str,
    touch: dict[str, Any],
    click: dict[str, Any],
) -> None:
    before = touch["before"]
    expected_toasts = 0 if name == "clean" else 1
    check_listeners(failures, label, touch)
    if before["toastCount"] != expected_toasts:
        add_failure(
            failures, label, f"toast count {before['toastCount']} != {expected_toasts}"
        )
    if not before["hitInsideButton"]:
        add_failure(
            failures,
            label,
            f"button center blocked by {before['hit']}; stack={before['stack']}",
        )
    if before["buttonStyle"]["pointerEvents"] != "auto":
        add_failure(
            failures,
            label,
            f"button pointer-events={before['buttonStyle']['pointerEvents']}",
        )
    if expected_toasts:
        wrapper = before["wrapperBox"]
        toast = before["toastBox"]
        header = before["headerBox"]
        if not wrapper or not toast or not header:
            add_failure(failures, label, "missing toast, wrapper, or header geometry")
        else:
            if wrapper["top"] < header["bottom"]:
                add_failure(
                    failures,
                    label,
                    f"toast top {wrapper['top']} overlaps header bottom {header['bottom']}",
                )
            if (
                wrapper["left"] < 0
                or wrapper["right"] > width
                or wrapper["top"] < 0
                or wrapper["bottom"] > 800
            ):
                add_failure(failures, label, f"toast outside viewport: {wrapper}")
        if before["wrapperStyle"]["pointerEvents"] != "none":
            add_failure(
                failures,
                label,
                "toast wrapper pointer-events="
                + before["wrapperStyle"]["pointerEvents"],
            )
        if before["toastStyle"]["pointerEvents"] != "auto":
            add_failure(
                failures,
                label,
                "toast pointer-events=" + before["toastStyle"]["pointerEvents"],
            )
        if before["toastStyle"]["visibility"] != "visible":
            add_failure(
                failures,
                label,
                "toast visibility=" + before["toastStyle"]["visibility"],
            )
        if before["toastStyle"]["display"] in ("none", ""):
            add_failure(
                failures,
                label,
                "toast display=" + before["toastStyle"]["display"],
            )
        if float(before["toastStyle"]["opacity"]) < 0.99:
            add_failure(
                failures,
                label,
                "toast opacity=" + before["toastStyle"]["opacity"],
            )
    if before["stylesOrder"][:2] != ["aurora-main", "aurora-admin-patch"]:
        add_failure(failures, label, f"unexpected style order {before['stylesOrder']}")
    if before["stylesOrder"][-1] != "mud-style":
        add_failure(
            failures,
            label,
            f"late E5 style is not last: {before['stylesOrder']}",
        )
    after = touch["afterTap"]
    if (
        after["ariaExpanded"] != "true"
        or not after["overlayOpen"]
        or not after["bodyOpen"]
    ):
        add_failure(failures, label, f"touch did not open navigation: {after}")
    if after["toastCount"] != expected_toasts:
        add_failure(
            failures,
            label,
            f"touch changed toast count: {before['toastCount']} -> {after['toastCount']}",
        )
    if name == "sms_notify":
        dismissed = touch["afterToastTap"]
        if dismissed is None or dismissed["toastCount"] != 0:
            add_failure(
                failures,
                label,
                f"SMS notification did not dismiss on tap: {dismissed}",
            )
    closed = touch["afterClose"]
    if closed is None or closed["overlayOpen"] or closed["ariaExpanded"] != "false":
        add_failure(failures, label, f"second touch did not close navigation: {closed}")
    if click["pageErrors"]:
        add_failure(failures, label, f"Playwright click page errors: {click['pageErrors']}")
    if click["actionability"] != "clicked":
        add_failure(
            failures,
            label,
            f"Playwright click {click['actionability']}: {click.get('timeout', '')}",
        )
    clicked = click["after"]
    if (
        clicked["ariaExpanded"] != "true"
        or not clicked["overlayOpen"]
        or not clicked["bodyOpen"]
    ):
        add_failure(failures, label, f"Playwright click state mismatch: {clicked}")


def verify_baseline(
    failures: list[str],
    label: str,
    name: str,
    touch: dict[str, Any],
    click: dict[str, Any],
) -> bool:
    before = touch["before"]
    check_listeners(failures, label, touch)
    blocked = bool(before["hitInsideToast"]) and not before["hitInsideButton"]
    after = touch["afterTap"]
    if before["hitInsideButton"]:
        if not after["overlayOpen"]:
            add_failure(failures, label, f"unblocked touch did not open: {after}")
    elif after["overlayOpen"]:
        add_failure(failures, label, f"blocked touch unexpectedly opened: {after}")
    if blocked:
        if click["actionability"] != "timeout":
            add_failure(
                failures,
                label,
                f"blocked Playwright click was {click['actionability']}",
            )
        if click["after"]["overlayOpen"]:
            add_failure(failures, label, "blocked Playwright click opened menu")
    elif click["actionability"] != "clicked":
        add_failure(failures, label, f"unblocked click {click['actionability']}")
    if name == "sms_notify" and blocked and after["toastCount"] != 0:
        add_failure(
            failures,
            label,
            f"tap did not dismiss the covering SMS notification: {after}",
        )
    return blocked


def probe_spa_navigation(browser, width: int = 390) -> dict[str, Any]:
    """Exercise Aurora's real router patch listener across SPA transitions."""
    page, errors = open_page(
        browser,
        width,
        theme="light",
        motion="no-preference",
        patched=True,
    )
    try:
        router_source = OVERLAY_ROUTER.read_text(encoding="utf-8")
        setup = page.evaluate(
            """source => {
              window.L.env = {
                ...window.L.env,
                base_url: '/luci-static/resources',
                resource: '/luci-static/resources',
                media: '/luci-static/aurora',
                scriptname: '/cgi-bin/luci',
                request: ['admin', 'home'],
                dispatchpath: ['admin', 'home'],
                pathinfo: '/admin/home'
              };
              window.L.Request = { addInterceptor() {} };
              window.L.view = function() {};
              window.L.dom = { content() {} };
              window.L.uci = { load() {}, unload() {}, state: {} };
              window.L.require = () => Promise.resolve();
              window.rpc.addInterceptor = () => {};
              window.ui.hideModal = () => {};
              window.ui.hideIndicator = () => {};
              const E2 = (tag, attrs) => {
                const element = document.createElement(tag);
                for (const [key, value] of Object.entries(attrs || {})) {
                  if (key === 'disabled') element.disabled = Boolean(value);
                  else element.setAttribute(key, String(value));
                }
                return element;
              };
              const baseclass = {
                extend(definition) {
                  function Base() {
                    if (typeof definition.__init__ === 'function') {
                      definition.__init__.apply(this, arguments);
                    }
                  }
                  Object.assign(Base.prototype, definition);
                  return Base;
                }
              };
              const poll = {
                queue: [],
                start() {},
                stop() {},
                active() { return false; }
              };
              const Router = new Function('baseclass', 'ui', 'poll', 'rpc', 'E', source)(
                baseclass, window.ui, poll, window.rpc, E2
              );
              let routerPoisonedByMudStyle = null;
              if (
                typeof window.navigation === 'object' &&
                window.navigation !== null &&
                typeof window.navigation.addEventListener === 'function' &&
                typeof window.NavigateEvent === 'function' &&
                'intercept' in window.NavigateEvent.prototype
              ) {
                routerPoisonedByMudStyle = Boolean(new Router().poisoned());
              }
              return {
                hasInitialLink: Boolean(
                  document.querySelector('link[data-luci-patch="admin"]')
                ),
                hasMudStyle: Boolean(document.getElementById('mud-style')),
                routerPoisonedByMudStyle
              };
            }""",
            router_source,
        )

        first_nav = page.evaluate(
            """() => {
              const fire = (type, request) => document.dispatchEvent(
                new CustomEvent(type, { detail: { request } })
              );
              fire('luci-navigate', ['admin', 'network']);
              fire('luci-navigated', ['admin', 'network']);
              const link = document.querySelector('link[data-luci-patch="admin"]');
              return link ? {
                disabled: link.disabled,
                href: link.getAttribute('href'),
                loaded: Boolean(link.sheet)
              } : null;
            }"""
        )

        show_scenario(page, "sms_notify")
        sms_measure = measure(page)
        sms_listeners = listener_count(page)
        page.locator("#navigation-toggle").click(timeout=1000)
        sms_click = navigation_state(page)
        toast = sms_measure["toastBox"]
        if toast:
            page.touchscreen.tap(
                toast["left"] + toast["width"] / 2,
                toast["top"] + toast["height"] / 2,
            )
            page.wait_for_timeout(80)
        sms_dismissed = navigation_state(page)
        page.evaluate("window.menu?.closeMobileNavigation?.()")

        page.evaluate(
            """() => {
              document.querySelector('link[data-luci-patch="admin"]')?.remove();
              document.dispatchEvent(new CustomEvent('luci-navigate', {
                detail: { request: ['admin', 'home'] }
              }));
            }"""
        )
        page.wait_for_function(
            """() => {
              const link = document.querySelector('link[data-luci-patch="admin"]');
              return Boolean(link && !link.disabled && link.sheet);
            }""",
            timeout=2000,
        )
        page.evaluate(
            """() => document.dispatchEvent(new CustomEvent('luci-navigated', {
              detail: { request: ['admin', 'home'] }
            }))"""
        )
        recreated_link = page.evaluate(
            """() => {
              const link = document.querySelector('link[data-luci-patch="admin"]');
              return link ? {
                disabled: link.disabled,
                href: link.getAttribute('href'),
                loaded: Boolean(link.sheet)
              } : null;
            }"""
        )

        show_scenario(page, "long_toast")
        toast_measure = measure(page)
        toast_listeners = listener_count(page)
        page.locator("#navigation-toggle").click(timeout=1000)
        toast_click = navigation_state(page)
        return {
            "setup": setup,
            "firstNavigation": first_nav,
            "sms": {
                "measure": sms_measure,
                "listeners": sms_listeners,
                "click": sms_click,
                "afterToastTap": sms_dismissed,
            },
            "recreatedLink": recreated_link,
            "longToast": {
                "measure": toast_measure,
                "listeners": toast_listeners,
                "click": toast_click,
            },
            "pageErrors": errors,
        }
    finally:
        page.close()


def verify_spa_navigation(
    failures: list[str],
    result: dict[str, Any],
) -> None:
    label = "spa/router"
    if result["pageErrors"]:
        add_failure(failures, label, f"page errors: {result['pageErrors']}")
    setup = result["setup"]
    if not setup["hasInitialLink"]:
        add_failure(failures, label, "initial admin.css patch link missing")
    if not setup["hasMudStyle"]:
        add_failure(failures, label, "#mud-style was not injected by common.js")
    if setup["routerPoisonedByMudStyle"] is not True:
        add_failure(
            failures,
            label,
            "current Aurora 1.4.0 router was expected to detect global #mud-style "
            f"as third-party style and use MPA fallback: {setup}",
        )

    first = result["firstNavigation"]
    if not first or first["disabled"]:
        add_failure(failures, label, f"admin.css disabled after SPA navigation: {first}")
    elif not first["loaded"]:
        add_failure(failures, label, "admin.css stylesheet did not load before SPA check")

    for section_name, expect_toast_tap in (("sms", True), ("longToast", False)):
        section = result[section_name]
        before = section["measure"]
        header = before["headerBox"]
        wrapper = before["wrapperBox"]
        if not before["hitInsideButton"]:
            add_failure(
                failures,
                label,
                f"{section_name} button center blocked after SPA: hit={before['hit']}",
            )
        if not header or not wrapper or wrapper["top"] < header["bottom"]:
            add_failure(
                failures,
                label,
                f"{section_name} toast overlaps header after SPA: "
                f"header={header}, wrapper={wrapper}",
            )
        elif abs(wrapper["top"] - (header["bottom"] + 16)) > 0.5:
            add_failure(
                failures,
                label,
                f"{section_name} toast is not 16px below header: {wrapper['top']}",
            )
        if before["toastStyle"] and before["toastStyle"]["pointerEvents"] != "auto":
            add_failure(
                failures,
                label,
                f"{section_name} toast pointer-events="
                + before["toastStyle"]["pointerEvents"],
            )
        clicks = [item for item in section["listeners"] if item["type"] == "click"]
        if len(clicks) != 1 or clicks[0]["useCapture"]:
            add_failure(
                failures,
                label,
                f"{section_name} unexpected click listeners: {section['listeners']}",
            )
        clicked = section["click"]
        if (
            clicked["ariaExpanded"] != "true"
            or not clicked["overlayOpen"]
            or not clicked["bodyOpen"]
        ):
            add_failure(
                failures,
                label,
                f"{section_name} click did not open navigation after SPA: {clicked}",
            )
        if expect_toast_tap:
            dismissed = section["afterToastTap"]
            if dismissed["toastCount"] != 0:
                add_failure(
                    failures,
                    label,
                    f"SMS notification did not dismiss after SPA: {dismissed}",
                )

    recreated = result["recreatedLink"]
    if not recreated or recreated["disabled"] or not recreated["loaded"]:
        add_failure(
            failures,
            label,
            f"router did not recreate/load admin.css after removal: {recreated}",
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", type=Path, default=DEFAULT_CHROME)
    parser.add_argument("--widths", type=int, nargs="+", default=[360, 390, 412])
    parser.add_argument("--cases", nargs="+", choices=list(SCENARIOS), default=list(SCENARIOS))
    parser.add_argument("--themes", nargs="+", choices=["light", "dark"], default=["light", "dark"])
    parser.add_argument("--motions", nargs="+", choices=["no-preference", "reduce"], default=["no-preference", "reduce"])
    parser.add_argument("--modes", nargs="+", choices=["baseline", "patched"], default=["baseline", "patched"])
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    hashes = verify_fixtures()
    print("fixtures", json.dumps(hashes, ensure_ascii=False))

    failures: list[str] = []
    blocked_baseline: list[str] = []
    checks = 0
    patched_checks = 0

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=str(args.chrome),
            headless=True,
        )
        missing_modules = probe_missing_modules(browser)
        verify_missing_modules(failures, missing_modules)
        spa_navigation = probe_spa_navigation(browser)
        verify_spa_navigation(failures, spa_navigation)
        for mode in args.modes:
            for theme in args.themes:
                for motion in args.motions:
                    for width in args.widths:
                        for name in args.cases:
                            label = f"{mode}/{theme}/{motion}/{width}/{name}"
                            touch = probe_touch(
                                browser,
                                width,
                                name,
                                theme=theme,
                                motion=motion,
                                patched=(mode == "patched"),
                            )
                            click = probe_playwright_click(
                                browser,
                                width,
                                name,
                                theme=theme,
                                motion=motion,
                                patched=(mode == "patched"),
                            )
                            checks += 1
                            if mode == "patched":
                                patched_checks += 1
                                verify_patched(
                                    failures, label, width, name, touch, click
                                )
                            else:
                                blocked = verify_baseline(
                                    failures, label, name, touch, click
                                )
                                if blocked:
                                    blocked_baseline.append(
                                        f"{theme}/{motion}/{width}/{name}"
                                    )
                            if args.verbose:
                                print(
                                    json.dumps(
                                        {
                                            "label": label,
                                            "hit": touch["before"]["hit"],
                                            "hitInsideButton": touch["before"]["hitInsideButton"],
                                            "hitInsideToast": touch["before"]["hitInsideToast"],
                                            "buttonBox": touch["before"]["buttonBox"],
                                            "headerBox": touch["before"]["headerBox"],
                                            "wrapperBox": touch["before"]["wrapperBox"],
                                            "toastBox": touch["before"]["toastBox"],
                                            "wrapperTop": touch["before"]["wrapperStyle"]["top"]
                                            if touch["before"]["wrapperStyle"] else None,
                                            "listeners": touch["listenersBefore"],
                                            "afterTap": touch["afterTap"],
                                            "afterToastTap": touch["afterToastTap"],
                                            "afterClose": touch["afterClose"],
                                            "playwrightClick": click,
                                        },
                                        ensure_ascii=False,
                                    )
                                )
        browser.close()

    if (
        "baseline" in args.modes
        and any(name not in ("clean", "short_toast") for name in args.cases)
        and not blocked_baseline
    ):
        failures.append("baseline: expected at least one toast-covered button hit")

    summary = {
        "status": "ok" if not failures else "failed",
        "checks": checks,
        "patchedChecks": patched_checks,
        "baselineBlockedCount": len(blocked_baseline),
        "baselineBlockedSamples": blocked_baseline[:12],
        "missingModuleProbe": {
            "pageErrors": missing_modules["pageErrors"],
            "buttonPoint": missing_modules["before"]["buttonPoint"],
            "hit": missing_modules["before"]["hit"],
            "listeners": missing_modules["listeners"],
            "afterTap": missing_modules["afterTap"],
            "state": missing_modules["state"],
        },
        "spaNavigationProbe": {
            "pageErrors": spa_navigation["pageErrors"],
            "setup": spa_navigation["setup"],
            "firstNavigation": spa_navigation["firstNavigation"],
            "recreatedLink": spa_navigation["recreatedLink"],
            "smsToastTop": (
                spa_navigation["sms"]["measure"]["wrapperBox"]["top"]
                if spa_navigation["sms"]["measure"]["wrapperBox"]
                else None
            ),
            "longToastTop": (
                spa_navigation["longToast"]["measure"]["wrapperBox"]["top"]
                if spa_navigation["longToast"]["measure"]["wrapperBox"]
                else None
            ),
            "smsClick": spa_navigation["sms"]["click"],
            "longToastClick": spa_navigation["longToast"]["click"],
        },
        "matrix": {
            "modes": args.modes,
            "themes": args.themes,
            "motions": args.motions,
            "widths": args.widths,
            "cases": args.cases,
        },
        "failures": failures,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
