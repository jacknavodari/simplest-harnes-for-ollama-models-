"""GitHub plugin for OHP: read and write repositories via the GitHub REST API.

Read tools work without a token on public repositories. Write tools (and
private repositories / code search) need a token in the GITHUB_TOKEN (or
GH_TOKEN) environment variable -- use a fine-grained token limited to the
repositories you want OHP to touch, with Contents, Issues and Pull requests
read/write. Never put the token in this file or in the repository.

Every write tool is gated: without confirm=true it does nothing and returns
a preview. The model must only pass confirm=true after the user has
explicitly approved that exact action.
"""

import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.github.com"
DEFAULT_OWNER = os.environ.get("GITHUB_OWNER", "jacknavodari")
MAX_CHARS = 12000

_REPO_RE = re.compile(r"^[\w.-]+/[\w.-]+$")
_CONFIRM = {
    "type": "boolean",
    "description": (
        "Must be true to actually perform the write. Only set true after "
        "the user explicitly approved this exact action; otherwise omit it "
        "to get a preview."
    ),
}
_REPO_PARAM = {
    "type": "string",
    "description": "Repository as 'owner/name', or just 'name' for the default owner",
}


def _token():
    return os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""


def _repo(args):
    repo = str((args or {}).get("repo") or "").strip().strip("/")
    if repo and "/" not in repo:
        repo = f"{DEFAULT_OWNER}/{repo}"
    return repo if _REPO_RE.match(repo) else ""


def _limit(args, default=20):
    try:
        return max(1, min(50, int((args or {}).get("limit") or default)))
    except (TypeError, ValueError):
        return default


def _api(method, path, body=None, write=False):
    """Call the GitHub API. Returns (data, error_string)."""
    if write and not _token():
        return None, (
            "Error: GitHub write needs a token. Create a fine-grained token "
            "on GitHub (Settings > Developer settings) limited to your "
            "repositories with Contents/Issues/Pull requests read-write, "
            "then set it as the GITHUB_TOKEN environment variable and "
            "restart OHP. Do not paste the token in chat."
        )
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "OHP-agent",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if _token():
        headers["Authorization"] = f"Bearer {_token()}"
    data = json.dumps(body).encode() if body is not None else None
    if data:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(API + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return (json.loads(raw) if raw.strip() else {}), None
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            msg = json.loads(raw).get("message", raw[:200])
        except Exception:
            msg = raw[:200]
        hint = ""
        if e.code == 401:
            hint = " (token missing, expired or wrong -- check GITHUB_TOKEN)"
        elif e.code == 403 and "rate limit" in msg.lower():
            hint = " (rate limited -- a GITHUB_TOKEN raises the limit)"
        elif e.code == 404:
            hint = " (not found, or private without a token that can see it)"
        return None, f"Error: GitHub API {e.code}: {msg}{hint}"
    except Exception as e:
        return None, f"Error: GitHub request failed: {e}"


def _gate(args, preview):
    """Return a preview string if the write was not confirmed, else None."""
    if (args or {}).get("confirm") is True:
        return None
    return (
        "NOT DONE -- confirmation needed.\n"
        f"{preview}\n"
        "Show this to the user. Only if they explicitly approve, call again "
        "with confirm=true."
    )


def _clip(text):
    text = str(text or "")
    if len(text) > MAX_CHARS:
        return text[:MAX_CHARS] + f"\n... (truncated at {MAX_CHARS} characters)"
    return text


# --- Read tools -----------------------------------------------------------

@tool(
    name="github_repos",
    description="List GitHub repositories for an owner (default: the configured owner), most recently updated first, with language and description.",
    params={
        "owner": {"type": "string", "description": "GitHub user/org; omit for the default owner"},
        "limit": {"type": "integer", "description": "How many repos (1-50, default 20)"},
    },
)
def tool_github_repos(args):
    owner = str((args or {}).get("owner") or DEFAULT_OWNER).strip()
    data, err = _api(
        "GET",
        f"/users/{urllib.parse.quote(owner)}/repos"
        f"?sort=updated&per_page={_limit(args)}",
    )
    if err:
        return err
    if not data:
        return f"No repositories found for {owner}."
    lines = [f"Repositories for {owner} (recently updated first):"]
    for r in data:
        desc = (r.get("description") or "").strip()
        lines.append(
            f"- {r['full_name']} [{r.get('language') or '?'}] "
            f"updated {str(r.get('updated_at', ''))[:10]}"
            + (f" -- {desc}" if desc else "")
        )
    return _clip("\n".join(lines))


@tool(
    name="github_commits",
    description="List recent commits in a GitHub repository (optionally on a branch).",
    params={
        "repo": _REPO_PARAM,
        "branch": {"type": "string", "description": "Branch name; omit for the default branch"},
        "limit": {"type": "integer", "description": "How many commits (1-50, default 10)"},
    },
    required=["repo"],
)
def tool_github_commits(args):
    repo = _repo(args)
    if not repo:
        return "Error: repo must be 'owner/name' or 'name'."
    path = f"/repos/{repo}/commits?per_page={_limit(args, 10)}"
    if args.get("branch"):
        path += f"&sha={urllib.parse.quote(str(args['branch']))}"
    data, err = _api("GET", path)
    if err:
        return err
    lines = [f"Recent commits in {repo}:"]
    for c in data:
        msg = c["commit"]["message"].splitlines()[0]
        date = str(c["commit"]["author"].get("date", ""))[:10]
        lines.append(f"- {c['sha'][:7]} {date} {msg}")
    return _clip("\n".join(lines))


@tool(
    name="github_issues",
    description="List issues in a GitHub repository (pull requests are not included).",
    params={
        "repo": _REPO_PARAM,
        "state": {"type": "string", "description": "open (default), closed or all"},
        "limit": {"type": "integer", "description": "How many issues (1-50, default 20)"},
    },
    required=["repo"],
)
def tool_github_issues(args):
    repo = _repo(args)
    if not repo:
        return "Error: repo must be 'owner/name' or 'name'."
    state = str(args.get("state") or "open").lower()
    if state not in ("open", "closed", "all"):
        state = "open"
    data, err = _api(
        "GET", f"/repos/{repo}/issues?state={state}&per_page={_limit(args)}"
    )
    if err:
        return err
    issues = [i for i in data if "pull_request" not in i]
    if not issues:
        return f"No {state} issues in {repo}."
    lines = [f"{state.capitalize()} issues in {repo}:"]
    for i in issues:
        labels = ", ".join(l["name"] for l in i.get("labels", []))
        lines.append(
            f"- #{i['number']} {i['title']}"
            + (f" [{labels}]" if labels else "")
            + f" ({i['html_url']})"
        )
    return _clip("\n".join(lines))


@tool(
    name="github_pull_requests",
    description="List pull requests in a GitHub repository.",
    params={
        "repo": _REPO_PARAM,
        "state": {"type": "string", "description": "open (default), closed or all"},
        "limit": {"type": "integer", "description": "How many PRs (1-50, default 20)"},
    },
    required=["repo"],
)
def tool_github_pull_requests(args):
    repo = _repo(args)
    if not repo:
        return "Error: repo must be 'owner/name' or 'name'."
    state = str(args.get("state") or "open").lower()
    if state not in ("open", "closed", "all"):
        state = "open"
    data, err = _api(
        "GET", f"/repos/{repo}/pulls?state={state}&per_page={_limit(args)}"
    )
    if err:
        return err
    if not data:
        return f"No {state} pull requests in {repo}."
    lines = [f"{state.capitalize()} pull requests in {repo}:"]
    for pr in data:
        lines.append(
            f"- #{pr['number']} {pr['title']} "
            f"({pr['head']['ref']} -> {pr['base']['ref']}) {pr['html_url']}"
        )
    return _clip("\n".join(lines))


@tool(
    name="github_read_file",
    description="Read a file from a GitHub repository without cloning it.",
    params={
        "repo": _REPO_PARAM,
        "path": {"type": "string", "description": "Path inside the repo, e.g. README.md or tools/github.py"},
        "ref": {"type": "string", "description": "Branch, tag or commit SHA; omit for the default branch"},
    },
    required=["repo", "path"],
)
def tool_github_read_file(args):
    repo = _repo(args)
    if not repo:
        return "Error: repo must be 'owner/name' or 'name'."
    path = urllib.parse.quote(str(args.get("path") or "").strip("/"))
    url = f"/repos/{repo}/contents/{path}"
    if args.get("ref"):
        url += f"?ref={urllib.parse.quote(str(args['ref']))}"
    data, err = _api("GET", url)
    if err:
        return err
    if isinstance(data, list):
        names = "\n".join(
            f"- {item['name']}{'/' if item['type'] == 'dir' else ''}" for item in data
        )
        return _clip(f"Directory {args.get('path')} in {repo}:\n{names}")
    if data.get("encoding") != "base64" or "content" not in data:
        return f"Error: {args.get('path')} is not a readable text file (size {data.get('size')})."
    text = base64.b64decode(data["content"]).decode("utf-8", errors="replace")
    return _clip(text)


@tool(
    name="github_search_code",
    description="Search code on GitHub. Optionally limit to one repository. Needs GITHUB_TOKEN.",
    params={
        "query": {"type": "string", "description": "Code search query, e.g. 'def chat' or 'TODO language:python'"},
        "repo": _REPO_PARAM,
        "limit": {"type": "integer", "description": "How many results (1-50, default 10)"},
    },
    required=["query"],
)
def tool_github_search_code(args):
    q = str(args.get("query") or "").strip()
    if not q:
        return "Error: provide a search query."
    if args.get("repo"):
        repo = _repo(args)
        if not repo:
            return "Error: repo must be 'owner/name' or 'name'."
        q += f" repo:{repo}"
    data, err = _api(
        "GET",
        f"/search/code?q={urllib.parse.quote(q)}&per_page={_limit(args, 10)}",
    )
    if err:
        return err
    items = data.get("items", [])
    if not items:
        return f"No code results for: {q}"
    lines = [f"Code results for '{q}' ({data.get('total_count', len(items))} total):"]
    for item in items:
        lines.append(
            f"- {item['repository']['full_name']}: {item['path']} ({item['html_url']})"
        )
    return _clip("\n".join(lines))


# --- Write tools (all confirmation-gated, all need GITHUB_TOKEN) ----------

@tool(
    name="github_create_issue",
    description="WRITE: create a GitHub issue. Without confirm=true, returns a preview and does nothing.",
    params={
        "repo": _REPO_PARAM,
        "title": {"type": "string", "description": "Issue title"},
        "body": {"type": "string", "description": "Issue body (Markdown)"},
        "labels": {"type": "array", "items": {"type": "string"}, "description": "Optional labels"},
        "confirm": _CONFIRM,
    },
    required=["repo", "title"],
)
def tool_github_create_issue(args):
    repo = _repo(args)
    if not repo:
        return "Error: repo must be 'owner/name' or 'name'."
    title = str(args.get("title") or "").strip()
    if not title:
        return "Error: provide an issue title."
    preview = _gate(args, f"Create issue in {repo}: {title}")
    if preview:
        return preview
    labels = args.get("labels") or []
    if isinstance(labels, str):
        labels = [l.strip() for l in labels.split(",") if l.strip()]
    data, err = _api(
        "POST", f"/repos/{repo}/issues",
        {"title": title, "body": str(args.get("body") or ""), "labels": labels},
        write=True,
    )
    if err:
        return err
    return f"Created issue #{data['number']}: {data['html_url']}"


@tool(
    name="github_comment",
    description="WRITE: comment on a GitHub issue or pull request. Without confirm=true, returns a preview and does nothing.",
    params={
        "repo": _REPO_PARAM,
        "number": {"type": "integer", "description": "Issue or PR number"},
        "body": {"type": "string", "description": "Comment text (Markdown)"},
        "confirm": _CONFIRM,
    },
    required=["repo", "number", "body"],
)
def tool_github_comment(args):
    repo = _repo(args)
    if not repo:
        return "Error: repo must be 'owner/name' or 'name'."
    body = str(args.get("body") or "").strip()
    if not body:
        return "Error: provide the comment body."
    preview = _gate(args, f"Comment on {repo}#{args.get('number')}: {body[:200]}")
    if preview:
        return preview
    data, err = _api(
        "POST", f"/repos/{repo}/issues/{int(args['number'])}/comments",
        {"body": body}, write=True,
    )
    if err:
        return err
    return f"Comment posted: {data['html_url']}"


@tool(
    name="github_update_issue",
    description="WRITE: close or reopen a GitHub issue. Without confirm=true, returns a preview and does nothing.",
    params={
        "repo": _REPO_PARAM,
        "number": {"type": "integer", "description": "Issue number"},
        "state": {"type": "string", "description": "closed or open"},
        "confirm": _CONFIRM,
    },
    required=["repo", "number", "state"],
)
def tool_github_update_issue(args):
    repo = _repo(args)
    if not repo:
        return "Error: repo must be 'owner/name' or 'name'."
    state = str(args.get("state") or "").lower()
    if state not in ("open", "closed"):
        return "Error: state must be 'open' or 'closed'."
    preview = _gate(args, f"Set {repo}#{args.get('number')} to {state}")
    if preview:
        return preview
    data, err = _api(
        "PATCH", f"/repos/{repo}/issues/{int(args['number'])}",
        {"state": state}, write=True,
    )
    if err:
        return err
    return f"Issue #{data['number']} is now {data['state']}: {data['html_url']}"


@tool(
    name="github_create_branch",
    description="WRITE: create a branch in a GitHub repository. Without confirm=true, returns a preview and does nothing.",
    params={
        "repo": _REPO_PARAM,
        "branch": {"type": "string", "description": "New branch name"},
        "from_branch": {"type": "string", "description": "Branch to start from; omit for the default branch"},
        "confirm": _CONFIRM,
    },
    required=["repo", "branch"],
)
def tool_github_create_branch(args):
    repo = _repo(args)
    if not repo:
        return "Error: repo must be 'owner/name' or 'name'."
    branch = str(args.get("branch") or "").strip()
    if not branch:
        return "Error: provide a branch name."
    preview = _gate(
        args,
        f"Create branch '{branch}' in {repo}"
        + (f" from '{args['from_branch']}'" if args.get("from_branch") else ""),
    )
    if preview:
        return preview
    source = str(args.get("from_branch") or "").strip()
    if not source:
        data, err = _api("GET", f"/repos/{repo}")
        if err:
            return err
        source = data.get("default_branch", "main")
    data, err = _api(
        "GET", f"/repos/{repo}/git/ref/heads/{urllib.parse.quote(source)}"
    )
    if err:
        return err
    sha = data["object"]["sha"]
    data, err = _api(
        "POST", f"/repos/{repo}/git/refs",
        {"ref": f"refs/heads/{branch}", "sha": sha}, write=True,
    )
    if err:
        return err
    return f"Created branch '{branch}' in {repo} from '{source}' ({sha[:7]})."


@tool(
    name="github_write_file",
    description="WRITE: create or update a file in a GitHub repository (one commit). Without confirm=true, returns a preview and does nothing.",
    params={
        "repo": _REPO_PARAM,
        "path": {"type": "string", "description": "Path inside the repo"},
        "content": {"type": "string", "description": "Full new file content"},
        "message": {"type": "string", "description": "Commit message"},
        "branch": {"type": "string", "description": "Branch to commit on; omit for the default branch"},
        "confirm": _CONFIRM,
    },
    required=["repo", "path", "content", "message"],
)
def tool_github_write_file(args):
    repo = _repo(args)
    if not repo:
        return "Error: repo must be 'owner/name' or 'name'."
    path = str(args.get("path") or "").strip("/")
    content = args.get("content")
    message = str(args.get("message") or "").strip()
    if not path or content is None or not message:
        return "Error: provide path, content and message."
    preview = _gate(
        args,
        f"Write {path} in {repo}"
        + (f" on branch '{args['branch']}'" if args.get("branch") else "")
        + f" ({len(str(content))} chars), commit: {message}",
    )
    if preview:
        return preview
    quoted = urllib.parse.quote(path)
    url = f"/repos/{repo}/contents/{quoted}"
    if args.get("branch"):
        url += f"?ref={urllib.parse.quote(str(args['branch']))}"
    existing, err = _api("GET", url)
    body = {
        "message": message,
        "content": base64.b64encode(str(content).encode()).decode(),
    }
    if args.get("branch"):
        body["branch"] = str(args["branch"])
    if not err and isinstance(existing, dict) and existing.get("sha"):
        body["sha"] = existing["sha"]
    data, err = _api(
        "PUT", f"/repos/{repo}/contents/{quoted}", body, write=True
    )
    if err:
        return err
    commit = data.get("commit", {})
    return (
        f"Wrote {path} in {repo} "
        f"(commit {str(commit.get('sha', ''))[:7]}): {commit.get('html_url', '')}"
    )


@tool(
    name="github_create_pull_request",
    description="WRITE: open a pull request. Without confirm=true, returns a preview and does nothing.",
    params={
        "repo": _REPO_PARAM,
        "title": {"type": "string", "description": "PR title"},
        "head": {"type": "string", "description": "Branch with the changes"},
        "base": {"type": "string", "description": "Branch to merge into (default: main)"},
        "body": {"type": "string", "description": "PR description (Markdown)"},
        "confirm": _CONFIRM,
    },
    required=["repo", "title", "head"],
)
def tool_github_create_pull_request(args):
    repo = _repo(args)
    if not repo:
        return "Error: repo must be 'owner/name' or 'name'."
    title = str(args.get("title") or "").strip()
    head = str(args.get("head") or "").strip()
    base = str(args.get("base") or "main").strip()
    if not title or not head:
        return "Error: provide title and head branch."
    preview = _gate(args, f"Open PR in {repo}: '{title}' ({head} -> {base})")
    if preview:
        return preview
    data, err = _api(
        "POST", f"/repos/{repo}/pulls",
        {"title": title, "head": head, "base": base,
         "body": str(args.get("body") or "")},
        write=True,
    )
    if err:
        return err
    return f"Created pull request #{data['number']}: {data['html_url']}"


@tool(
    name="github_merge_pull_request",
    description="WRITE: merge a pull request. Without confirm=true, returns a preview and does nothing.",
    params={
        "repo": _REPO_PARAM,
        "number": {"type": "integer", "description": "PR number"},
        "method": {"type": "string", "description": "merge (default), squash or rebase"},
        "confirm": _CONFIRM,
    },
    required=["repo", "number"],
)
def tool_github_merge_pull_request(args):
    repo = _repo(args)
    if not repo:
        return "Error: repo must be 'owner/name' or 'name'."
    method = str(args.get("method") or "merge").lower()
    if method not in ("merge", "squash", "rebase"):
        return "Error: method must be merge, squash or rebase."
    preview = _gate(
        args, f"Merge PR {repo}#{args.get('number')} using '{method}'"
    )
    if preview:
        return preview
    data, err = _api(
        "PUT", f"/repos/{repo}/pulls/{int(args['number'])}/merge",
        {"merge_method": method}, write=True,
    )
    if err:
        return err
    return f"Merged PR #{args['number']} in {repo}: {data.get('message', 'done')}"
