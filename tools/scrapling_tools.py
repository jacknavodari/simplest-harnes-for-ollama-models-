def _apply_fingerprint_patch():
    """Scrapling hardcodes Chrome v149 but browserforge's bundled fingerprint
    data only goes up to ~142, which crashes the stealth import. Discover the
    highest version that actually generates headers instead of hardcoding one,
    so the patch survives future browserforge/datapoints updates."""
    try:
        import scrapling.engines.toolbelt.fingerprints as _fp

        found = None
        for _v in range(149, 119, -1):
            _fp.chrome_version = _v
            _fp.chromium_version = _v
            try:
                _fp.generate_headers(browser_mode="chrome")
                found = _v
                break
            except Exception:
                continue
        if found:
            _fp.chrome_version = found
            _fp.chromium_version = found
    except Exception:
        pass


# Lazy: importing scrapling (and the fingerprint probe) at plugin load
# slowed every harness start, even for chats that never scrape.
_IMPORT_ERROR = None
Fetcher = DynamicFetcher = StealthyFetcher = None
_TRIED_IMPORT = False


def _ensure_import():
    global _IMPORT_ERROR, Fetcher, DynamicFetcher, StealthyFetcher, _TRIED_IMPORT
    if _TRIED_IMPORT:
        return _IMPORT_ERROR is None
    _TRIED_IMPORT = True
    _apply_fingerprint_patch()
    try:
        from scrapling.fetchers import Fetcher as _F, DynamicFetcher as _D, StealthyFetcher as _S
        Fetcher, DynamicFetcher, StealthyFetcher = _F, _D, _S
        return True
    except Exception as e:
        _IMPORT_ERROR = f"{e}"
        return False


_LANDING_HINTS = (
    "click here to enter",
    "this website is for sale",
    "are you a robot",
    "please verify you are human",
    "access denied",
    "captcha",
    "checking your browser",
    "cf-chl",
)


def _is_landing(page):
    title = str(page.css("title::text").get() or "").lower()
    text = str(page.get_all_text(strip=True))
    joined = title + " " + text
    return any(h in joined for h in _LANDING_HINTS) or len(page.css("a")) <= 2


def _landing_report(url):
    return (
        f"[{url}] The site answered with a challenge/landing/captcha page instead of real content "
        "(anti-bot interstitial, parked domain, or bot check). "
        "Retrying is unlikely to help. If you are searching torrents, use torrent_search instead; "
        "for other content try scrapling_stealth with solve_cloudflare=True, or a different source."
    )


def _cap(text, max_chars):
    text = str(text)
    if len(text) > max_chars:
        return text[:max_chars] + f"\n...(truncated at {max_chars:,} chars, full was {len(text):,} chars)"
    return text


def _maybe_landing(page, url, css_selector):
    try:
        if _is_landing(page):
            return _landing_report(url)
    except Exception:
        pass
    return None


def _extract(page, url, css_selector, output, max_chars):
    status = getattr(page, "status", "?")
    if css_selector:
        try:
            els = page.css(css_selector)
        except Exception as e:
            return f"Error running CSS selector '{css_selector}': {e}"
        n = len(els)
        if n == 0:
            return f"[status {status}] CSS selector '{css_selector}' matched nothing on {url}"
        parts = [el.get_all_text(strip=True) for el in els[:50]]
        note = f"[status {status}] {n} match(es) for '{css_selector}' on {url}"
        if n > 50:
            note += " (showing first 50)"
        return note + "\n\n" + _cap("\n\n---\n\n".join(parts), max_chars)
    if output == "markdown":
        try:
            from markdownify import markdownify as _md

            raw = getattr(page, "body", b"")
            if isinstance(raw, str):
                raw = raw.encode("utf-8", "replace")
            enc = getattr(page, "encoding", None) or "utf-8"
            body = _md(
                raw.decode(enc, errors="replace"),
                heading_style="ATX",
                strip=["script", "style", "nav", "header", "footer", "iframe", "form"],
            )
        except Exception:
            body = page.get_all_text(strip=True)
    else:
        body = page.get_all_text(strip=True)
    return f"[status {status}] {url}\n\n" + _cap(body, max_chars)


def _fail():
    return (
        f"Scrapling is not available: {_IMPORT_ERROR}. "
        "Install it with: python -m pip install \"scrapling[all]>=0.4.12\" and run: scrapling install"
    )


@tool(
    name="scrapling_get",
    description="Fetch a web page over HTTP and return its clean text or markdown. Best for simple sites, blogs, news, docs and JSON/API endpoints. Impersonates a real Chrome browser (TLS fingerprint + real headers) to slip past basic bot filters. For pages that load content via JavaScript use scrapling_fetch instead; for Cloudflare/anti-bot protected sites use scrapling_stealth. Optional css_selector extracts only the matching elements (e.g. 'article h2::text', '.price') instead of the whole page, which saves tokens.",
    params={
        "url": {"type": "string", "description": "Full URL to fetch"},
        "css_selector": {"type": "string", "description": "Optional CSS selector; returns the text of every matching element instead of the whole page"},
        "output": {"type": "string", "description": "Result format: 'text' (clean page text, default) or 'markdown' (rendered markdown)"},
        "max_chars": {"type": "integer", "description": "Cap on result length (default 10000)"},
        "timeout": {"type": "integer", "description": "Timeout in seconds (default 30)"},
        "impersonate": {"type": "string", "description": "Browser TLS fingerprint to impersonate: 'chrome' (default), 'firefox', 'safari', 'edge', or a comma-separated list for a random pick"},
    },
    required=["url"],
)
def tool_scrapling_get(args):
    if not _ensure_import():
        return _fail()
    url = args["url"]
    timeout = args.get("timeout", 30)
    try:
        page = Fetcher.get(
            url,
            timeout=timeout,
            stealthy_headers=True,
            impersonate=args.get("impersonate", "chrome"),
            follow_redirects=True,
        )
    except Exception as e:
        return f"Error fetching {url}: {e}"
    landing = _maybe_landing(page, url, args.get("css_selector"))
    if landing:
        return landing
    return _extract(page, url, args.get("css_selector"), args.get("output", "text"), args.get("max_chars", 10000))


@tool(
    name="scrapling_fetch",
    description="Fetch a page with a real headless Chromium browser that runs JavaScript, then return its clean text or markdown. Use for modern web apps, single-page apps, or pages where content only appears after JS executes. If the site blocks or fingerprinted it, escalate to scrapling_stealth. wait_selector waits until a specific element appears before extracting (good for lazy-loaded content); network_idle waits for the page to finish loading (slower but catches late content). Optional css_selector extracts only the matching elements.",
    params={
        "url": {"type": "string", "description": "Full URL to fetch"},
        "css_selector": {"type": "string", "description": "Optional CSS selector; returns the text of every matching element instead of the whole page"},
        "output": {"type": "string", "description": "Result format: 'text' (default) or 'markdown'"},
        "max_chars": {"type": "integer", "description": "Cap on result length (default 10000)"},
        "wait_selector": {"type": "string", "description": "Wait for this CSS selector to exist before extracting (e.g. '.loaded', '#content')"},
        "network_idle": {"type": "boolean", "description": "Wait for the network to go idle before extracting (default false)"},
        "timeout_ms": {"type": "integer", "description": "Timeout in milliseconds (default 45000)"},
    },
    required=["url"],
)
def tool_scrapling_fetch(args):
    if not _ensure_import():
        return _fail()
    url = args["url"]
    kwargs = {"headless": True, "timeout": args.get("timeout_ms", 45000)}
    if args.get("wait_selector"):
        kwargs["wait_selector"] = args["wait_selector"]
    if args.get("network_idle"):
        kwargs["network_idle"] = True
    try:
        page = DynamicFetcher.fetch(url, **kwargs)
    except Exception as e:
        return f"Error fetching {url}: {e}"
    landing = _maybe_landing(page, url, args.get("css_selector"))
    if landing:
        return landing
    return _extract(page, url, args.get("css_selector"), args.get("output", "text"), args.get("max_chars", 10000))


@tool(
    name="scrapling_stealth",
    description="Fetch a page with a stealth-hardened headless browser that bypasses anti-bot systems (Cloudflare challenges, Turnstile, bot checks) and runs JavaScript, then return its clean text or markdown. This is the heavy weapon: slower than scrapling_get/scrapling_fetch, so use it only when those fail or when you know the site is protected. Optional css_selector extracts only the matching elements. solve_cloudflare attempts to pass Cloudflare challenge pages.",
    params={
        "url": {"type": "string", "description": "Full URL to fetch"},
        "css_selector": {"type": "string", "description": "Optional CSS selector; returns the text of every matching element instead of the whole page"},
        "output": {"type": "string", "description": "Result format: 'text' (default) or 'markdown'"},
        "max_chars": {"type": "integer", "description": "Cap on result length (default 10000)"},
        "solve_cloudflare": {"type": "boolean", "description": "Attempt to solve Cloudflare challenges (default false)"},
        "wait_selector": {"type": "string", "description": "Wait for this CSS selector to exist before extracting"},
        "timeout_ms": {"type": "integer", "description": "Timeout in milliseconds (default 60000)"},
    },
    required=["url"],
)
def tool_scrapling_stealth(args):
    if not _ensure_import():
        return _fail()
    url = args["url"]
    kwargs = {"headless": True, "timeout": args.get("timeout_ms", 60000)}
    if args.get("solve_cloudflare"):
        kwargs["solve_cloudflare"] = True
    if args.get("wait_selector"):
        kwargs["wait_selector"] = args["wait_selector"]
    try:
        page = StealthyFetcher.fetch(url, **kwargs)
    except Exception as e:
        return f"Error fetching {url}: {e}"
    landing = _maybe_landing(page, url, args.get("css_selector"))
    if landing:
        return landing
    return _extract(page, url, args.get("css_selector"), args.get("output", "text"), args.get("max_chars", 10000))
