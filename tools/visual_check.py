"""look_at_page: screenshot a local page/file and describe it with the
local vision model. Needs playwright for the screenshot."""
import base64, json, os, urllib.request

@tool(name="look_at_page", description="Screenshot a web page or local HTML file and describe what it looks like (layout, broken elements) using the local vision model. Use after building a web app to check it visually.",
      params={"url": {"type": "string", "description": "URL or local .html file path"},
              "question": {"type": "string", "description": "What to check (default: layout problems)"}},
      required=["url"])
def tool_look(args):
    url = str(args["url"])
    if os.path.isfile(url):
        url = "file:///" + os.path.abspath(url).replace("\\", "/")
    shot = os.path.join(os.getcwd(), ".ohp", "last-screenshot.png")
    os.makedirs(os.path.dirname(shot), exist_ok=True)
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return ("Error: playwright not installed. Run: pip install playwright && "
                "playwright install chromium")
    try:
        with sync_playwright() as pw:
            b = pw.chromium.launch()
            page = b.new_page(viewport={"width": 1280, "height": 800})
            page.goto(url, timeout=30000)
            page.wait_for_timeout(800)
            page.screenshot(path=shot)
            b.close()
    except Exception as e:
        return f"Error taking screenshot: {e}"
    model = os.environ.get("AGENT_MODEL") or os.environ.get("OHP_MODEL") or ""
    host = os.environ.get("AGENT_OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
    if not model:
        try:
            with urllib.request.urlopen(host + "/api/ps", timeout=5) as r:
                models = json.loads(r.read()).get("models", [])
            model = models[0]["name"] if models else ""
        except Exception:
            pass
    if not model:
        return f"Screenshot saved to {shot}. No loaded model found to describe it; attach it with 'attach {shot}'."
    q = args.get("question") or ("Describe this page layout. List anything broken, "
                                 "overlapping, cut off, or unstyled. Be specific.")
    payload = {"model": model, "stream": False,
               "messages": [{"role": "user", "content": q,
                             "images": [base64.b64encode(open(shot, "rb").read()).decode()]}]}
    req = urllib.request.Request(host + "/api/chat", data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            ans = json.loads(r.read())["message"]["content"]
    except Exception as e:
        return f"Screenshot saved to {shot}, but vision model failed: {e}"
    return f"Screenshot: {shot}\nVision check ({model}):\n{ans}"[:6000]
