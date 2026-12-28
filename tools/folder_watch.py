import os
import fnmatch
import time

_SEEN = {}
_MAX_CHARS = 40000


def _files(folder, pattern):
    out = []
    for name in sorted(os.listdir(folder)):
        fpath = os.path.join(folder, name)
        if not os.path.isfile(fpath):
            continue
        if pattern and not fnmatch.fnmatch(name, pattern):
            continue
        out.append((name, os.path.getsize(fpath), time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(os.path.getmtime(fpath)))))
    return out


def _fmt(folder, new_files, note):
    lines = [note]
    if new_files:
        lines.append(f"\nNew/changed files in {folder}:")
        for name, size, mtime in new_files:
            lines.append(f"  {name}  ({size:,} bytes, {mtime})")
    else:
        lines.append(f"\nNo new files in {folder}.")
    return "\n".join(lines)


@tool(
    name="folder_watch",
    description="Watch a folder and report files that appeared or changed since the last call. On the first call it records a baseline and lists current files. Set poll_seconds > 0 to block waiting for a new matching file to appear (use this to wait for an incoming file).",
    params={
        "path": {"type": "string", "description": "Absolute path of the folder to watch."},
        "pattern": {"type": "string", "description": "Optional glob filter, e.g. '*.pdf' or 'report*'."},
        "poll_seconds": {"type": "integer", "description": "Block up to N seconds waiting for a new file (default 0 = snapshot now)."},
    },
    required=["path"],
)
def tool_folder_watch(args):
    folder = (args.get("path") or "").strip()
    if not folder:
        return "Error: path is required."
    if not os.path.isdir(folder):
        return f"Error: folder not found: {folder}"
    pattern = (args.get("pattern") or "").strip() or None
    try:
        poll = int(args.get("poll_seconds") or 0)
    except (TypeError, ValueError):
        poll = 0
    poll = max(0, min(poll, 600))
    key = (folder, pattern)
    now = _files(folder, pattern)
    prev = _SEEN.get(key)
    if prev is None:
        _SEEN[key] = now
        if not poll:
            note = f"Baseline recorded for {folder}. {len(now)} file(s) matching{(' pattern ' + pattern) if pattern else ' any pattern'} currently present."
            return _fmt(folder, [], note)
        prev = now  # first call with poll: baseline now, then wait
    deadline = time.time() + poll
    new_files = [e for e in now if e not in prev]
    while not new_files and time.time() < deadline:
        time.sleep(1)
        now = _files(folder, pattern)
        new_files = [e for e in now if e not in prev]
    _SEEN[key] = now
    note = f"Watch report for {folder}" + (f" (pattern '{pattern}')" if pattern else "") + "."
    return _fmt(folder, new_files, note)


@tool(
    name="folder_watch_reset",
    description="Reset the baseline for a watched folder so the next folder_watch call treats all current files as old (not new).",
    params={
        "path": {"type": "string", "description": "Absolute path of the watched folder."},
    },
    required=["path"],
)
def tool_folder_watch_reset(args):
    folder = (args.get("path") or "").strip()
    if not folder:
        return "Error: path is required."
    for key in [k for k in _SEEN if k[0] == folder]:
        _SEEN.pop(key, None)
    return f"Baseline reset for {folder}. Next folder_watch call will re-snapshot it."
