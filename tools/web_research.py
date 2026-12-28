"""web_research - keyless, free, forever: real sources instead of guesses.

Searches the web for a precise technical question (DuckDuckGo HTML POST),
ranks developer-authoritative domains first, then digests the top readable
pages (Jina reader first, plain fetch fallback) so the agent gets actual
content - StackOverflow answers, docs, tutorials - not just links.

No API keys. No accounts. Stdlib only.
"""

import html as _html
import re
import sys
import time
import urllib.parse
import urllib.request

# NOTE: `tool` is injected into this module's globals by agent.py's plugin
# loader before execution - there is no importable tool.py module.

_DEADLINE_S = 90  # whole tool, not per request
_MAX_OUT = 9000

_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                     "AppleWebKit/537.36"}

_GOOD_DOMAINS = ("stackoverflow.com", "github.com", "docs.", "readthedocs",
                 "developer.mozilla", "geeksforgeeks", "digitalocean",
                 "realpython", "learn.microsoft", "developer.android")


def _is_private(url: str) -> bool:
    """Never digest localhost/LAN pages a search result points at."""
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    if host in ("localhost",) or host.endswith(".local"):
        return True
    parts = host.split(".")
    if len(parts) == 4 and all(x.isdigit() for x in parts):
        a, b = int(parts[0]), int(parts[1])
        return a in (10, 127) or (a == 172 and 16 <= b <= 31) \
            or (a == 192 and b == 168) or a == 169
    return False


def _read_capped(resp, limit=2_000_000) -> str:
    return resp.read(limit).decode("utf-8", errors="replace")


def _strip_tags(s: str) -> str:
    return _html.unescape(re.sub(r"<[^>]+>", "", s)).strip()


def _bing_query(question: str) -> str:
    """Distill a verbose question into a sharp query: quoted exception /
    error tokens beat full sentences."""
    m = re.search(r"\b[A-Za-z_]+(?:Exception|Error)\b", question)
    low = question.lower()
    if m:
        parts = ['"' + m.group(0) + '"']
        for kw in ("how to fix", "cause"):
            if kw in low:
                parts.append('"' + kw + '"')
        return " ".join(parts)
    for pat in (r'"([^"]{6,120})"', r"(?:error[:\s])(.{6,120})"):
        mm = re.search(pat, question, re.I)
        if mm:
            return '"' + mm.group(1).strip() + '"'
    return question.strip()[:150]


def _search(question: str):
    body = urllib.parse.urlencode({"q": _bing_query(question)}).encode()
    req = urllib.request.Request(
        "https://html.duckduckgo.com/html/",
        data=body,
        headers=_UA)
    with urllib.request.urlopen(req, timeout=20) as resp:
        html_text = _read_capped(resp)

    raw = re.findall(
        r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
        html_text, re.S)
    results = []
    seen = set()
    for url, title in raw[:12]:
        url = _html.unescape(url)
        # DDG wraps results: //duckduckgo.com/l/?uddg=<encoded real URL>
        if "uddg=" in url:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            url = (qs.get("uddg") or [""])[0]
        if url.startswith("//"):
            url = "https:" + url
        if not url.startswith("http") or "duckduckgo.com" in url or url in seen:
            continue
        if _is_private(url):
            continue
        seen.add(url)
        results.append((_strip_tags(title), url))
    if not results:
        raise RuntimeError("no search results parsed")

    def score(entry):
        u = entry[1].lower()
        return sum(1 for g in _GOOD_DOMAINS if g in u)

    results.sort(key=score, reverse=True)
    return results


def _digest_page(url: str) -> str:
    """Best-effort readable text of one page. Jina reader first (clean
    markdown), plain fetch as fallback. Returns '' when unreadable."""
    try:
        jreq = urllib.request.Request(
            "https://r.jina.ai/" + url,
            headers={"User-Agent": "Mozilla/5.0",
                     "X-Return-Format": "text"})
        with urllib.request.urlopen(jreq, timeout=25) as jr:
            page = _read_capped(jr)
        head = page.lstrip()[:80]
        if "Just a moment" not in head and len(page) > 300 \
                and not head.startswith("undefined"):
            return page
    except Exception:
        pass
    try:
        dreq = urllib.request.Request(url, headers=_UA)
        with urllib.request.urlopen(dreq, timeout=20) as dr:
            raw_html = _read_capped(dr)
        m = re.search(r"<body.*?</body>", raw_html, re.S | re.I)
        chunk = m.group(0) if m else raw_html
        chunk = re.sub(r"<(script|style).*?</\1>", " ", chunk, flags=re.S | re.I)
        text = re.sub(r"<[^>]+>", "\n", chunk)
        text = _html.unescape(text)
        text = re.sub(r"[ \t]{2,}", " ", text)
        text = re.sub(r"\n\s*\n+", "\n", text).strip()
        return text
    except Exception:
        return ""


@tool(
    name="web_research",
    description=(
        "Free keyless web research: searches the web for a precise "
        "technical question and returns ranked developer-authoritative "
        "sources PLUS digested page content (StackOverflow answers, docs, "
        "tutorials). Use when an error survives two of your fix attempts, "
        "when you lack library/API knowledge, or when the user asks to "
        "research. Include the EXACT error message in the question for "
        "best results. Then APPLY what you learned with your own tools."
    ),
    params={
        "question": {"type": "string",
                     "description": "Precise technical question including the exact error text, e.g. '\"NullPointerException\" how to fix java'"},
        "max_pages": {"type": "integer",
                      "description": "Optional: how many top pages to digest fully (default 2, max 4)"},
    },
    required=["question"],
)
def tool_web_research(args):
    question = str(args.get("question", "")).strip()
    if not question:
        return "Error: provide a 'question'."
    try:
        max_pages = max(1, min(4, int(args.get("max_pages", 2))))
    except (TypeError, ValueError):
        max_pages = 2

    t0 = time.time()
    try:
        results = _search(question)
    except Exception as e:
        return f"Error: search failed ({e}). Try rephrasing with the exact error text."

    lines = [f"[web research] {len(results)} sources for: {_bing_query(question)}"]
    for n, (title, url) in enumerate(results[:6], 1):
        lines.append(f"{n}. {title}\n   {url}")

    digested = 0
    for title, url in results:
        if digested >= max_pages or time.time() - t0 > _DEADLINE_S:
            break
        text = _digest_page(url)
        if not text or len(text) < 150:
            continue
        if len(text) > 2800:
            cut = text.find("\n", 2600)
            text = text[:cut if cut > 0 else 2800] + "\n...[page truncated]"
        lines.append(f"\n--- {title} ---\n{text}")
        digested += 1

    dt = int(time.time() - t0)
    header = f"[web research done in {dt}s, {digested} pages digested]"
    out = "\n".join(lines)
    if len(out) > _MAX_OUT:
        cut = out.rfind("\n--- ", 0, _MAX_OUT)
        out = out[:cut if cut > 0 else _MAX_OUT] + "\n...[output truncated]"
    return header + "\n" + out


if __name__ == "__main__":
    q = " ".join(sys.argv[1:]) or "java.lang.NullPointerException how to fix"
    print(tool_web_research({"question": q}))
