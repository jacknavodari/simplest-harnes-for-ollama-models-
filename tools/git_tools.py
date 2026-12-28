"""Git tools: status/diff/log read; add/commit gated as mutating."""
import subprocess

def _git(*args):
    try:
        r = subprocess.run(["git", *args], capture_output=True, text=True, timeout=60)
    except FileNotFoundError:
        return "Error: git not found. Install: winget install Git.Git"
    except subprocess.TimeoutExpired:
        return "Error: git timed out after 60s."
    out = (r.stdout + r.stderr).strip()
    return out[:8000] or "(no output)"

@tool(name="git_status", description="Show git status of the working folder (branch, changed files).", params={})
def tool_git_status(args):
    return _git("status", "--short", "--branch")

@tool(name="git_diff", description="Show git diff of unstaged changes (or staged with staged=true).",
      params={"staged": {"type": "boolean", "description": "Diff staged changes instead"}})
def tool_git_diff(args):
    return _git("diff", "--staged") if args.get("staged") else _git("diff")

@tool(name="git_log", description="Show recent git commits (default 10).",
      params={"count": {"type": "integer", "description": "How many commits"}})
def tool_git_log(args):
    n = max(1, min(int(args.get("count") or 10), 50))
    return _git("log", "--oneline", f"-{n}")

@tool(name="git_add", description="Stage files for commit (paths list, or '.' for all).",
      params={"paths": {"type": "string", "description": "Space-separated paths or ."}}, required=["paths"])
def tool_git_add(args):
    return _git("add", *str(args["paths"]).split())

@tool(name="git_commit", description="Commit staged changes with a message. Only after the user approves committing.",
      params={"message": {"type": "string", "description": "Commit message"}}, required=["message"])
def tool_git_commit(args):
    return _git("commit", "-m", str(args["message"]))
