import os

_IMPORT_ERROR = None
try:
    from playwright.sync_api import sync_playwright
except Exception as _e:
    _IMPORT_ERROR = f"{_e}"
    sync_playwright = None

_P = None
_BROWSER = None
_PAGE = None
_PAGE_URL = None


def _cap(text, max_chars=12000):
    text = str(text)
    if len(text) > max_chars:
        return text[:max_chars] + f"\n...(truncated at {max_chars:,} chars, full was {len(text):,} chars)"
    return text


def _need_playwright():
    if _IMPORT_ERROR:
        return f"Error: playwright not available: {_IMPORT_ERROR}"
    return None


def _ensure_page(timeout_ms):
    global _P, _BROWSER, _PAGE
    err = _need_playwright()
    if err:
        return None, err
    try:
        if _P is None:
            _P = sync_playwright().start()
        if _BROWSER is None:
            _BROWSER = _P.chromium.launch(
                headless=True, args=["--disable-blink-features=AutomationControlled"]
            )
        if _PAGE is None:
            _PAGE = _BROWSER.new_page()
        _PAGE.set_default_timeout(timeout_ms)
        return _PAGE, None
    except Exception as e:
        return None, f"Error starting browser: {e}"


def _cleanup(close_browser=False):
    global _P, _BROWSER, _PAGE, _PAGE_URL
    try:
        if _PAGE is not None:
            _PAGE.close()
    except Exception:
        pass
    _PAGE = None
    _PAGE_URL = None
    if close_browser:
        try:
            if _BROWSER is not None:
                _BROWSER.close()
        except Exception:
            pass
        _BROWSER = None
        try:
            if _P is not None:
                _P.stop()
        except Exception:
            pass
        _P = None


def _timeout_ms(args):
    try:
        return max(5, min(int(args.get("timeout_seconds") or 30), 120)) * 1000
    except (TypeError, ValueError):
        return 30000


def _body_text(page):
    try:
        txt = page.locator("body").inner_text(timeout=5000)
        return "\n".join(line.strip() for line in txt.splitlines() if line.strip())
    except Exception:
        return "(could not read body text)"


@tool(
    name="browser_goto",
    description="Open a URL in the headless browser and return the visible page text. Keeps the page open so subsequent browser_* calls act on the same page.",
    params={
        "url": {"type": "string", "description": "Full URL to open."},
        "wait_ms": {"type": "integer", "description": "Milliseconds to wait after load for JS/content (default 1500)."},
        "timeout_seconds": {"type": "integer", "description": "Navigation timeout (default 30)."},
    },
    required=["url"],
)
def tool_browser_goto(args):
    url = (args.get("url") or "").strip()
    if not url:
        return "Error: url is required."
    import re as _re
    if url.lower().startswith(("file:", "javascript:", "data:")):
        return "Error: only http(s) URLs are allowed in the browser tool."
    if not _re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", url):
        url = "https://" + url
    page, err = _ensure_page(_timeout_ms(args))
    if err:
        return err
    try:
        resp = page.goto(url, wait_until="domcontentloaded")
        status = getattr(resp, "status", None) if resp else None
    except Exception as e:
        return f"Error navigating to {url}: {e}"
    try:
        wait_ms = int(args.get("wait_ms") or 1500)
        page.wait_for_timeout(max(0, wait_ms))
    except Exception:
        pass
    global _PAGE_URL
    _PAGE_URL = url
    title = ""
    try:
        title = page.title()
    except Exception:
        pass
    return f"[status {status}] {url} | title: {title}\n\n" + _cap(_body_text(page))


@tool(
    name="browser_extract",
    description="Extract text from a CSS selector on the currently open page (the last browser_goto/browser_click target).",
    params={
        "selector": {"type": "string", "description": "CSS selector to extract."},
        "limit": {"type": "integer", "description": "Max matches to return (default 50)."},
    },
    required=["selector"],
)
def tool_browser_extract(args):
    global _PAGE
    if _PAGE is None:
        return "Error: no page open yet; call browser_goto first."
    selector = (args.get("selector") or "").strip()
    if not selector:
        return "Error: selector is required."
    try:
        loc = _PAGE.locator(selector)
        n = loc.count()
        if n == 0:
            return f"Selector '{selector}' matched nothing (current page: {_PAGE_URL})."
        limit = int(args.get("limit") or 50)
        parts = []
        for i in range(min(n, max(1, limit))):
            try:
                parts.append(loc.nth(i).inner_text())
            except Exception:
                parts.append("(element has no text)")
        note = f"{n} match(es) for '{selector}'"
        if n > limit:
            note += f" (showing first {limit})"
        return note + "\n\n" + _cap("\n\n---\n\n".join(parts))
    except Exception as e:
        return f"Error extracting '{selector}': {e}"


@tool(
    name="browser_click",
    description="Click an element by CSS selector on the currently open page. Optionally give selector_text to click the element containing that text.",
    params={
        "selector": {"type": "string", "description": "CSS selector to click."},
        "text": {"type": "string", "description": "Optional text the element must contain (uses has_text)."},
        "wait_ms": {"type": "integer", "description": "Milliseconds to wait after clicking (default 1000)."},
    },
    required=["selector"],
)
def tool_browser_click(args):
    global _PAGE
    if _PAGE is None:
        return "Error: no page open yet; call browser_goto first."
    selector = (args.get("selector") or "").strip()
    text = args.get("text")
    if not selector:
        return "Error: selector is required."
    try:
        loc = _PAGE.locator(selector)
        if text:
            loc = loc.filter(has_text=str(text))
        if loc.count() == 0:
            return f"Selector '{selector}' (text='{text}') matched nothing."
        loc.first.click()
    except Exception as e:
        return f"Error clicking '{selector}': {e}"
    try:
        wait_ms = int(args.get("wait_ms") or 1000)
        _PAGE.wait_for_timeout(max(0, wait_ms))
    except Exception:
        pass
    global _PAGE_URL
    _PAGE_URL = _PAGE.url
    return "Clicked " + selector + f". Now at: {_PAGE.url}\n\n" + _cap(_body_text(_PAGE))


@tool(
    name="browser_fill",
    description="Type a value into an input/textarea by CSS selector on the currently open page.",
    params={
        "selector": {"type": "string", "description": "CSS selector of the input."},
        "value": {"type": "string", "description": "Text to type."},
        "press_enter": {"type": "boolean", "description": "Press Enter after typing (default true)."},
    },
    required=["selector", "value"],
)
def tool_browser_fill(args):
    global _PAGE
    if _PAGE is None:
        return "Error: no page open yet; call browser_goto first."
    selector = (args.get("selector") or "").strip()
    value = args.get("value") or ""
    if not selector:
        return "Error: selector is required."
    try:
        _PAGE.locator(selector).fill(value)
        if args.get("press_enter") is not False:
            _PAGE.keyboard.press("Enter")
            _PAGE.wait_for_timeout(2000)
    except Exception as e:
        return f"Error filling '{selector}': {e}"
    global _PAGE_URL
    _PAGE_URL = _PAGE.url
    return "Filled " + selector + f". Now at: {_PAGE.url}\n\n" + _cap(_body_text(_PAGE))


@tool(
    name="browser_screenshot",
    description="Save a screenshot of the currently open page (or a CSS selector inside it) to a PNG file.",
    params={
        "path": {"type": "string", "description": "Destination .png path."},
        "selector": {"type": "string", "description": "Optional CSS selector; screenshot just that element."},
        "full_page": {"type": "boolean", "description": "Capture the full scrollable page (default false)."},
    },
    required=["path"],
)
def tool_browser_screenshot(args):
    global _PAGE
    if _PAGE is None:
        return "Error: no page open yet; call browser_goto first."
    path = (args.get("path") or "").strip()
    if not path:
        return "Error: path is required."
    if not path.lower().endswith(".png"):
        path += ".png"
    try:
        if os.path.dirname(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
        if args.get("selector"):
            _PAGE.locator(args["selector"]).screenshot(path=path)
        else:
            _PAGE.screenshot(path=path, full_page=bool(args.get("full_page")))
        return f"Screenshot saved to {path}."
    except Exception as e:
        return f"Error taking screenshot: {e}"


@tool(
    name="browser_close",
    description="Close the headless browser and free resources. Call this when a browsing session is finished.",
    params={},
    required=[],
)
def tool_browser_close(args):
    _cleanup(close_browser=True)
    return "Browser closed."
