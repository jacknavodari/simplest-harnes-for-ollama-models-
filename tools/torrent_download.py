import subprocess
import os
import re
import json
import shutil
import tempfile
import urllib.request
import urllib.parse
import ssl
import html as _html

def _find_aria2():
    bundled = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "bin", "aria2c.exe")
    return (os.environ.get("ARIA2C") or shutil.which("aria2c")
            or (bundled if os.path.isfile(bundled) else "aria2c"))


ARIA2C = _find_aria2()

# aria2 gives up if there is zero download progress for this many consecutive
# seconds. Prevents hanging forever on dead torrents with no real seeders.
STALL_TIMEOUT = 120
# Hard cap on a single torrent_download call.
DOWNLOAD_TIMEOUT = 600


# --- helpers ----------------------------------------------------------------

def _size_to_bytes(s):
    """'0B' -> 0, '364KiB' -> 372736, '1.2MiB' -> ..."""
    m = re.match(r"^([\d.]+)\s*(B|KiB|MiB|GiB)?$", (s or "").strip(), re.IGNORECASE)
    if not m:
        return 0
    val = float(m.group(1))
    unit = (m.group(2) or "B").upper()
    mult = {"B": 1, "KIB": 1024, "MIB": 1024 ** 2, "GIB": 1024 ** 3}.get(unit, 1)
    return int(val * mult)


def _parse_progress(output):
    """Extract the last aria2 progress state from its console output.
    Handles both pre-metadata state (0B/0B without percent) and the
    normal SIZE/SIZE(percent%) state.
    Returns dict(downloaded, total, connections, seeders, rate, eta) or None."""
    last = None
    for line in (output or "").splitlines():
        # with percent:  [.. 512KiB/6.7MiB(7%) CN:1 SD:0 DL:364KiB ETA:17s]
        # pre-metadata:  [.. 0B/0B CN:10 SD:0 DL:0B]
        m = re.search(
            r"\[#\w+\s+(\S+)/(\S+)(?:\(\d+%\))?\s+CN:(\d+)\s+SD:(\d+)\s+DL:(\S+)(?:\s+ETA:(\S+))?\]",
            line,
        )
        if m:
            last = {
                "downloaded": m.group(1),
                "total": m.group(2),
                "connections": int(m.group(3)),
                "seeders": int(m.group(4)),
                "rate": m.group(5),
                "eta": m.group(6),
            }
    return last


def _torrent_webseeds(torrent_path):
    """Detect whether a .torrent file is web-seeded (archive.org style) and
    list its announce trackers. archive.org torrents seed over plain HTTP, so
    they can show 0 BitTorrent seeders yet still download fine.
    Returns (webseeded: bool, trackers: list[str])."""
    try:
        with open(torrent_path, "rb") as f:
            data = f.read()
    except Exception:
        return False, []
    low = data.lower()
    webseeded = b"archive.org" in low and b"webseed" in low
    trackers = sorted(set(re.findall(rb"(?:udp|http)://[^\x00- ]+?/announce", data)))
    trackers = [t.decode("utf-8", errors="replace") for t in trackers]
    return webseeded, trackers


def _run_aria2(cmd, timeout):
    """Run aria2 and always return (output, returncode) even on timeout."""
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )
    try:
        output, _ = proc.communicate(timeout=timeout)
        return output or "", proc.returncode
    except subprocess.TimeoutExpired:
        proc.kill()
        output, _ = proc.communicate()
        return (output or "") + "\n[TIMEOUT]", None


def _download_summary(output):
    """Pull the meaningful summary lines from an aria2 run."""
    lines = output.splitlines()
    summary = [l for l in lines if "Download complete" in l or "Summary" in l or "FILE:" in l]
    return "\n".join(summary[-10:]) if summary else ""


# --- archive.org webseed repair ---------------------------------------------

def _bencode_parse(data, start):
    """Minimal bencode parser that keeps byte offsets for dict values so we can
    splice raw bytes without re-encoding (re-encoding the info dict would change
    the infohash). Tolerates a truncated tail, which is exactly how archive.org
    corrupts url-list. Returns (value, next_offset)."""
    if start >= len(data):
        raise ValueError("offset past end")
    c = data[start]
    if c == 0x69:  # integer  i<digits>e
        e = data.find(b"e", start + 1)
        if e < 0:
            raise ValueError("unterminated integer")
        try:
            return int(data[start + 1:e]), e + 1
        except ValueError:
            raise ValueError("bad integer")
    if 0x30 <= c <= 0x39:  # string  <len>:<bytes>
        colon = data.find(b":", start)
        if colon < 0:
            raise ValueError("unterminated string length")
        n = int(data[start:colon])
        vs = colon + 1
        return data[vs:vs + n], vs + n
    if c == 0x6c:  # list  l...e
        items = []
        pos = start + 1
        while pos < len(data) and data[pos] != 0x65:
            v, np = _bencode_parse(data, pos)
            items.append(v)
            pos = np
        return items, pos + 1
    if c == 0x64:  # dict  d...e  -> list of (key, value, value_start, value_end)
        entries = []
        pos = start + 1
        while pos < len(data) and data[pos] != 0x65:
            k, kp = _bencode_parse(data, pos)
            v, vp = _bencode_parse(data, kp)
            try:
                key = k.decode("utf-8")
            except UnicodeDecodeError:
                key = repr(k)
            entries.append((key, v, kp, vp))
            pos = vp
        return entries, pos + 1
    raise ValueError("bad bencode at offset %d" % start)


def _fix_archive_webseed(data):
    """Repair an archive.org .torrent whose url-list (webseed) was truncated by
    the server. Returns (fixed_bytes, changed: bool). Only the url-list value is
    spliced, so the info dict (and therefore the infohash) is untouched."""
    try:
        parsed = _bencode_parse(data, 0)[0]
    except (ValueError, IndexError):
        return data, False
    if not isinstance(parsed, list):
        return data, False
    created_by = None
    url_list_range = None
    for k, v, vs, ve in parsed:
        if k == "created by":
            created_by = v
        elif k == "url-list":
            url_list_range = (vs, ve)
    if url_list_range is None:
        return data, False
    if created_by != b"ia_make_torrent" and b"archive.org" not in data:
        return data, False
    vs, ve = url_list_range
    # 28 chars: "https://archive.org/download" (the item download root; the
    # torrent's internal file paths already include the item folder).
    fixed = data[:vs] + b"l28:https://archive.org/downloade" + data[ve:]
    return fixed, True


def _prepare_link(link):
    """Normalize a torrent source before handing it to aria2. Accepts magnet
    links, bare 40-char infohashes, local .torrent file paths, and .torrent URLs
    (e.g. archive.org). archive.org webseeds are repaired on the fly so the HTTP
    seed actually works. Returns (aria2_arg, note)."""
    note = ""
    low = link.lower().strip()

    if low.startswith("magnet:") or re.match(r"^[a-f0-9]{40}$", low):
        return link, note

    data = None
    if os.path.isfile(link):
        try:
            with open(link, "rb") as f:
                data = f.read()
        except OSError:
            return link, note
    elif low.startswith("http://") or low.startswith("https://"):
        if not re.search(r"\.torrent(?:\?|$)", low):
            return link, note
        try:
            req = urllib.request.Request(link, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = resp.read()
        except Exception:
            return link, note
    else:
        return link, note

    if data is None:
        return link, note

    fixed, changed = _fix_archive_webseed(data)
    if not changed and os.path.isfile(link):
        return link, note

    fd, tmp = tempfile.mkstemp(suffix=".torrent", prefix="aria_")
    os.close(fd)
    with open(tmp, "wb") as f:
        f.write(fixed)
    if changed:
        note = (" (fetched .torrent and repaired archive.org webseed: "
                "url-list -> https://archive.org/download)")
    else:
        note = " (fetched .torrent)"
    return tmp, note


# --- tools ------------------------------------------------------------------

def _apply_fingerprint_patch():
    """Idempotent. Scrapling hardcodes Chrome v149 but browserforge's bundled
    fingerprint data caps at ~142, which crashes its import. Discover the highest
    version that actually generates headers (same logic as scrapling_tools.py)."""
    try:
        import scrapling.engines.toolbelt.fingerprints as _fp

        for _v in range(149, 119, -1):
            _fp.chrome_version = _v
            _fp.chromium_version = _v
            try:
                _fp.generate_headers(browser_mode="chrome")
                break
            except Exception:
                continue
    except Exception:
        pass


def _scrapling_get(url, timeout=30):
    """Fetch HTML through scrapling's Chrome-impersonating HTTP fetcher
    (bypasses basic bot filters). Returns the decoded html string, or None if
    scrapling is not installed or the request fails."""
    try:
        _apply_fingerprint_patch()
        from scrapling.fetchers import Fetcher

        page = Fetcher.get(
            url, timeout=timeout, stealthy_headers=True,
            impersonate="chrome", follow_redirects=True,
        )
        return page.body.decode("utf-8", errors="replace")
    except Exception:
        return None


def _search_bitsearch(query, ctx):
    """Search Bitsearch - returns magnet links inline, no detail page needed."""
    url = "https://bitsearch.to/search?q=" + urllib.parse.quote(query)
    raw = _scrapling_get(url)
    if not raw:
        return f"Error: could not reach bitsearch for '{query}'."
    results = []
    for card in re.split(r'class="flex items-start justify-between"', raw)[1:]:
        try:
            tm = re.search(r"<h3[^>]*>\s*<a[^>]*>(.*?)</a>\s*</h3>", card, re.S)
            mm = re.search(r'href="(magnet:[^"]+)"', card)
            if not tm or not mm:
                continue
            name = re.sub(r"<[^>]+>", "", tm.group(1)).strip()
            magnet = _html.unescape(mm.group(1))
            nums = re.findall(r'<span class="font-medium">(\d+)</span>', card)
            seeds = int(nums[0]) if nums else 0
            leech = int(nums[1]) if len(nums) > 1 else 0
            sizem = re.search(r"<span>([\d.]+\s*(?:KB|MB|GB|TB))</span>", card)
            size = sizem.group(1) if sizem else "unknown"
            results.append({"name": name, "seeds": seeds, "leechers": leech, "size": size, "magnet": magnet})
        except Exception:
            continue
    if not results:
        return f"No results found for '{query}' on bitsearch."
    results.sort(key=lambda x: x["seeds"], reverse=True)
    lines = [f"Found {len(results)} result(s) from bitsearch "
             f"(magnets inline; seeder counts may be stale - verify with torrent_status):\n"]
    for i, r in enumerate(results[:7]):
        lines.append(f"{i+1}. {r['name']}")
        lines.append(f"   Seeds: {r['seeds']} | Leechers: {r['leechers']} | Size: {r['size']}")
        lines.append(f"   Magnet: {r['magnet'][:140]}...")
        lines.append("")
    lines.append("Pass the magnet to torrent_download as 'link'.")
    return "\n".join(lines)


def _search_bt4g(query, ctx):
    """Search BT4G - good general index, magnet lives on the item's detail page."""
    url = "https://bt4g.org/search/" + urllib.parse.quote(query.replace(" ", "-"))
    raw = _scrapling_get(url)
    if not raw:
        return f"Error: could not reach bt4g for '{query}'."
    results = []
    for item in re.split(r'class="notion-list-item"', raw)[1:]:
        try:
            tm = re.search(
                r'<div class="notion-list-item-title">\s*<a[^>]*title="([^"]+)"[^>]*href="([^"]+)"',
                item,
            )
            if not tm:
                continue
            name, href = tm.group(1).strip(), tm.group(2)
            if href.startswith("/"):
                href = "https://bt4g.org" + href
            sm = re.search(r'class="notion-seeders"[^>]*>\s*(\d+)\s*<', item)
            seeds = int(sm.group(1)) if sm else 0
            lm = re.search(r'class="notion-leechers"[^>]*>\s*(\d+)\s*<', item)
            leech = int(lm.group(1)) if lm else 0
            sizem = re.search(r'class="cpill yellow-pill">([^<]+)</b>', item)
            size = sizem.group(1).strip() if sizem else "unknown"
            results.append({"name": name, "seeds": seeds, "leechers": leech, "size": size, "url": href})
        except Exception:
            continue
    if not results:
        return f"No results found for '{query}' on bt4g."
    results.sort(key=lambda x: x["seeds"], reverse=True)
    lines = [f"Found {len(results)} result(s) from BT4G "
             f"(seeder counts may be stale - verify with torrent_status):\n"]
    for i, r in enumerate(results[:7]):
        lines.append(f"{i+1}. {r['name']}")
        lines.append(f"   Seeds: {r['seeds']} | Leechers: {r['leechers']} | Size: {r['size']}")
        lines.append(f"   Magnet page: {r['url']}")
        lines.append("")
    lines.append("Fetch the magnet page (scrapling_get) for the magnet link, then pass it to torrent_download.")
    return "\n".join(lines)


def _search_limetorrents(query, ctx):
    """Search LimeTorrents - infohash is exposed directly in the download link,
    so a full magnet is built without visiting detail pages."""
    url = "https://www.limetorrents.info/search/all/" + urllib.parse.quote(query.replace(" ", "-")) + "/"
    raw = _scrapling_get(url)
    if not raw:
        return f"Error: could not reach limetorrents for '{query}'."
    results = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", raw, re.S):
        try:
            hm = re.search(r"http://itorrents\.net/torrent/([0-9A-Fa-f]{40})\.torrent", row)
            nm = re.search(r'<a href="([^"]*-torrent-\d+\.html)">([^<]+)</a>', row)
            if not hm or not nm:
                continue
            hash_, path, name = hm.group(1), nm.group(1), nm.group(2).strip()
            cells = re.findall(r'<td class="tdnormal">([^<]*)</td>', row)
            size = cells[0].strip() if cells else "unknown"
            sm = re.search(r'<td class="tdseed">(\d+)</td>', row)
            seeds = int(sm.group(1)) if sm else 0
            lm = re.search(r'<td class="tdleech">(\d+)</td>', row)
            leech = int(lm.group(1)) if lm else 0
            magnet = "magnet:?xt=urn:btih:" + hash_.upper() + "&dn=" + urllib.parse.quote(name)
            results.append({
                "name": name, "seeds": seeds, "leechers": leech, "size": size,
                "magnet": magnet, "url": "https://www.limetorrents.info" + path,
            })
        except Exception:
            continue
    if not results:
        return f"No results found for '{query}' on limetorrents."
    results.sort(key=lambda x: x["seeds"], reverse=True)
    lines = [f"Found {len(results)} result(s) from LimeTorrents "
             f"(seeder counts may be stale - verify with torrent_status):\n"]
    for i, r in enumerate(results[:7]):
        lines.append(f"{i+1}. {r['name']}")
        lines.append(f"   Seeds: {r['seeds']} | Leechers: {r['leechers']} | Size: {r['size']}")
        lines.append(f"   Magnet: {r['magnet'][:140]}...")
        lines.append("")
    lines.append("Pass the magnet to torrent_download as 'link'.")
    return "\n".join(lines)


def _search_nyaa(query, ctx):
    """Search Nyaa (anime / Japanese audio focus) - magnet links inline."""
    url = "https://nyaa.si/?f=0&c=0_0&q=" + urllib.parse.quote(query)
    raw = _scrapling_get(url)
    if not raw:
        return f"Error: could not reach nyaa for '{query}'."
    results = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", raw, re.S):
        try:
            nm = re.search(r'<a href="/view/(\d+)"[^>]*title="([^"]+)"[^>]*>', row)
            mm = re.search(r'href="(magnet:[^"]+)"', row)
            if not nm or not mm:
                continue
            name = nm.group(2).strip()
            magnet = _html.unescape(mm.group(1))
            cells = re.findall(r'<td class="text-center">([^<]*)</td>', row)
            size = cells[0].strip() if cells else "unknown"
            seeds = int(cells[1].strip()) if len(cells) > 1 and cells[1].strip().isdigit() else 0
            leech = int(cells[2].strip()) if len(cells) > 2 and cells[2].strip().isdigit() else 0
            results.append({
                "name": name, "seeds": seeds, "leechers": leech, "size": size,
                "magnet": magnet, "url": "https://nyaa.si/view/" + nm.group(1),
            })
        except Exception:
            continue
    if not results:
        return f"No results found for '{query}' on nyaa."
    results.sort(key=lambda x: x["seeds"], reverse=True)
    lines = [f"Found {len(results)} result(s) from Nyaa "
             f"(seeder counts may be stale - verify with torrent_status):\n"]
    for i, r in enumerate(results[:7]):
        lines.append(f"{i+1}. {r['name']}")
        lines.append(f"   Seeds: {r['seeds']} | Leechers: {r['leechers']} | Size: {r['size']}")
        lines.append(f"   Magnet: {r['magnet'][:140]}...")
        lines.append("")
    lines.append("Pass the magnet to torrent_download as 'link'.")
    return "\n".join(lines)


# --- archive.org webseed repair ---------------------------------------------

@tool(
    name="torrent_download",
    description="Download files via torrent magnet link, .torrent file path, or .torrent URL using aria2. "
                "Saves to specified directory. archive.org .torrent URLs are auto-repaired (the site serves "
                "a corrupt webseed that stalls downloads; the tool fixes url-list before downloading). "
                "Has automatic stall detection: gives up after ~2 minutes of zero progress and says so, instead of "
                "waiting forever. Prefer archive.org torrents when possible - they are actually seeded by the Internet "
                "Archive (see torrent_search with site='archive').",
    params={
        "link": {"type": "string", "description": "Magnet link (magnet:?xt=...), a 40-char infohash, a path to a .torrent file, or a URL to a .torrent file (e.g. https://archive.org/download/<id>/<id>_archive.torrent)"},
        "output_dir": {"type": "string", "description": "Directory to save downloaded files"}
    },
    required=["link", "output_dir"]
)
def tool_torrent_download(args):
    link = args.get("link", "").strip()
    output_dir = args.get("output_dir", "").strip()

    if not link:
        return "Error: no magnet link or torrent file provided."
    if not output_dir:
        return "Error: no output directory provided."

    os.makedirs(output_dir, exist_ok=True)

    if not shutil.which(ARIA2C) and not os.path.isfile(ARIA2C):
        return ("Error: aria2c not found. Install aria2 (winget install aria2) "
                "or set ARIA2C to its path.")

    aria2_arg, note = _prepare_link(link)
    try:
        cmd = [
            ARIA2C,
            "--dir=" + output_dir,
            "--file-allocation=none",
            "--disable-ipv6=true",
            "--seed-time=0",
            "--bt-stop-timeout=%d" % STALL_TIMEOUT,
            "--summary-interval=10",
            aria2_arg,
        ]
        output, rc = _run_aria2(cmd, DOWNLOAD_TIMEOUT)
    finally:
        if aria2_arg != link:
            try:
                os.remove(aria2_arg)
            except OSError:
                pass
    output = output or ""

    if rc is None:
        return (f"Download timed out after {DOWNLOAD_TIMEOUT}s with no progress. "
                "The torrent likely has no real seeders. Run torrent_status on the link "
                "first, or try an archive.org torrent instead (torrent_search site='archive').")
    if rc != 0:
        low = output.lower()
        stalled = ("stop-timeout" in low or "will resume" in low or "not complete" in low
                   or re.search(r"no peer|timed out|download aborted", low))
        if stalled:
            return ("Download stalled: aria2 found peers but none sent data (fake/stale seeder "
                    "counts are common on torrent sites). Verify the link with torrent_status, "
                    "or use an archive.org torrent instead.")
        return f"Download failed:\n{output[-2000:]}"

    summary = _download_summary(output)
    if not summary:
        return "Download complete." + note
    return summary + note


@tool(
    name="torrent_status",
    description="Verify whether a torrent is actually alive BEFORE downloading. Probes the swarm "
                "for a few seconds with aria2 in a throwaway folder and reports ALIVE / STALLED / "
                "NO PEERS. Seeder counts shown on torrent sites are often inflated or stale - trust "
                "this probe instead. Works with magnet links, 40-char infohashes, .torrent files, "
                "and archive.org .torrent URLs (those are web-seeded, so they download even with 0 "
                "BitTorrent peers). Pass the resulting 'link' straight to torrent_download.",
    params={
        "link": {"type": "string", "description": "Magnet link (magnet:?xt=...), a 40-char infohash, a path to a .torrent file, or a URL to a .torrent file (e.g. https://archive.org/download/<id>/<id>_archive.torrent)"},
        "seconds": {"type": "integer", "description": "Probe duration in seconds (default 20, max 60)"}
    },
    required=["link"]
)
def tool_torrent_status(args):
    link = args.get("link", "").strip()
    if not link:
        return "Error: no link provided."

    if not shutil.which(ARIA2C) and not os.path.isfile(ARIA2C):
        return "Error: aria2c not found. Install aria2 or set ARIA2C."

    try:
        seconds = max(10, min(int(args.get("seconds", 20) or 20), 60))
    except (TypeError, ValueError):
        seconds = 20

    # Normalize the source first so the probe actually tests a repaired
    # archive.org webseed instead of the server-truncated one.
    aria2_arg, _ = _prepare_link(link)

    # Probe in a throwaway dir so we don't litter the target folder.
    probe_dir = tempfile.mkdtemp(prefix="aria_probe_")
    try:
        cmd = [
            ARIA2C,
            "--dir=" + probe_dir,
            "--file-allocation=none",
            "--disable-ipv6=true",
            "--seed-time=0",
            "--bt-stop-timeout=%d" % max(seconds - 5, 10),
            "--summary-interval=3",
            aria2_arg,
        ]
        output, _ = _run_aria2(cmd, seconds + 5)
    finally:
        shutil.rmtree(probe_dir, ignore_errors=True)
        if aria2_arg != link:
            try:
                os.remove(aria2_arg)
            except OSError:
                pass

    output = output or ""
    if "Download complete" in output:
        return "ALIVE - the download completed during the probe (swarm is healthy)."

    # Web-seed detection: local .torrent files are scanned directly; archive.org
    # .torrent URLs are web-seeded too (the Internet Archive seeds every item).
    is_torrent_file = os.path.isfile(link)
    if is_torrent_file:
        webseeded, trackers = _torrent_webseeds(link)
    elif "archive.org" in link.lower():
        webseeded, trackers = True, []
    else:
        webseeded, trackers = False, []

    prog = _parse_progress(output)
    if prog:
        rate = _size_to_bytes(prog["rate"])
        downloaded = _size_to_bytes(prog["downloaded"])
        total = _size_to_bytes(prog["total"])
        conns = prog["connections"]
        seeds = prog["seeders"]
        has_metadata = total > 0 or downloaded > 0
    else:
        rate = downloaded = total = conns = seeds = 0
        has_metadata = False

    if downloaded > 0 or rate > 0:
        return (f"ALIVE - downloading at {prog['rate']} (got {prog['downloaded']} so far, "
                f"{prog['eta'] or 'n/a'} ETA). {conns} peer connection(s), {seeds} seeder(s). "
                "Safe to call torrent_download.")
    if webseeded:
        return (f"PROBABLY WORKS - 0 BitTorrent peers sent data in {seconds}s, BUT this torrent "
                f"is web-seeded (HTTP) by the Internet Archive (e.g. archive.org), which seeds "
                f"over plain HTTP and may take a minute to kick in. Call torrent_download and let "
                "it run (it has stall protection).")
    if conns > 0:
        if not has_metadata:
            return (f"STALLED - {conns} peer(s) connected but the torrent metadata never "
                    f"arrived ({seeds} seeder(s), 0 bytes). Nobody is seeding the data, so the "
                    "site's seeder count is fake/stale. Pick a different source "
                    "(try torrent_search with site='archive').")
        return (f"STALLED - connected to {conns} peer(s) but none are sending data "
                f"({seeds} seeder(s), 0 bytes). The seeder count on the site is probably "
                "fake/stale. Pick a different source (try an archive.org torrent).")
    return ("NO PEERS - could not find any peers for this link. The torrent is likely dead. "
            "Try torrent_search with site='archive' for a reliably-seeded source.")


def _clean_query(query):
    """Strip junk filler words users append to a torrent query ('mp3 download
    free', 'full album', 'hd torrent', etc.). These make every index return
    empty results (bt4g even 404s on the spaces-turned-hyphens). Keeps the real
    artist/album/name terms."""
    if not query:
        return query
    junk = [
        "torrent", "magnet", "download", "free", "mp3", "mp4", "flac", "320kbps",
        "320", "full album", "full", "album", "album download", "hd", "720p", "1080p",
        "4k", "best", "quality", "lossless", "hi res", "remastered", "rip", "cd",
        "discography", "tracks", "songs", "song", "online", "watch", "stream", "movie",
    ]
    words = re.findall(r"[a-zA-Z0-9][a-zA-Z0-9'&.\- ]*", query.lower())
    tokens = []
    for w in words[0].split():
        if w in junk:
            continue
        tokens.append(w)
    cleaned = " ".join(tokens).strip()
    return cleaned or query


@tool(
    name="torrent_search",
    description="Search for torrents from multiple sources. Sites: 'archive' "
                "(archive.org - official .torrent, reliably seeded by the Internet Archive, "
                "and a legitimate source for public-domain/CC audio), "
                "'bitsearch' (magnet links inline), 'bt4g' (BT4G), 'limetorrents', 'nyaa' "
                "(anime/audio focus). Default searches ALL working sites and combines results. "
                "Junk words like 'download', 'free', 'mp3', 'full album' are auto-stripped from "
                "the query so indexes actually find results. "
                "NOTE: seeder counts on public sites are often inflated/stale - always verify with "
                "torrent_status before downloading. Sites that never yielded working downloads "
                "were removed from the harness: 1337x, thepiratebay, torrentgalaxy, yts, torrentdownloads.",
    params={
        "query": {"type": "string", "description": "Search query (e.g. 'Avantasia Lucifer'). Junk words like 'download free mp3' are auto-stripped."},
        "site": {"type": "string", "description": "Site to search: 'archive', 'bitsearch', 'bt4g', 'limetorrents', or 'nyaa'. Leave empty for default (searches all)."},
        "category": {"type": "string", "description": "Category: music, movies, tv, games, apps, anime, other (default: music)"}
    },
    required=["query"]
)
def tool_torrent_search(args):
    query = _clean_query(args.get("query", "").strip())
    site = args.get("site", "").strip().lower()
    category = args.get("category", "music").strip().lower()

    if not query:
        return "Error: no search query provided."

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    if site in ("1337x", "piratebay", "torrentgalaxy", "yts", "torrentdownloads"):
        return (f"Site '{site}' was removed from the harness - it never yielded working downloads. "
                "Use one of: 'archive', 'bitsearch', 'bt4g', 'limetorrents', 'nyaa'.")
    if site == "archive":
        return _search_archive(query, ctx)
    if site == "bitsearch":
        return _search_bitsearch(query, ctx)
    if site == "bt4g":
        return _search_bt4g(query, ctx)
    if site == "limetorrents":
        return _search_limetorrents(query, ctx)
    if site == "nyaa":
        return _search_nyaa(query, ctx)

    # Default: search all working sites and combine results
    calls = [
        ("archive.org", lambda: _search_archive(query, ctx)),
        ("bitsearch", lambda: _search_bitsearch(query, ctx)),
        ("bt4g", lambda: _search_bt4g(query, ctx)),
        ("limetorrents", lambda: _search_limetorrents(query, ctx)),
        ("nyaa", lambda: _search_nyaa(query, ctx)),
    ]
    results = []
    for _name, fn in calls:
        try:
            r = fn()
            if r and not r.startswith("Error") and not r.startswith("No "):
                results.append(r)
        except Exception:
            continue

    if not results:
        return f"No torrents found for '{query}' on any site."
    return "\n---\n".join(results)


def _search_archive(query, ctx):
    """Search archive.org and list items that ship an official, IA-seeded torrent.
    This is the RELIABLE source: archive.org seeds every item's torrent itself,
    so these downloads actually complete (unlike public-site magnets)."""
    try:
        search_url = (
            "https://archive.org/advancedsearch.php?q="
            + urllib.parse.quote(f'title:({query})')
            + "&fl[]=identifier&fl[]=title&fl[]=downloads&sort[]=downloads+desc"
            + "&rows=10&page=1&output=json"
        )
        req = urllib.request.Request(search_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20, context=ctx) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        docs = data.get("response", {}).get("docs", [])
    except Exception as e:
        return f"Error searching archive.org: {e}"

    if not docs:
        return f"No items found on archive.org for '{query}'."

    lines = [f"Found {len(docs)} item(s) on archive.org (official torrents, reliably seeded):\n"]
    for i, doc in enumerate(docs[:7], 1):
        ident = doc.get("identifier", "")
        title = doc.get("title") or ident
        dl = doc.get("downloads", 0)
        torrent = f"https://archive.org/download/{ident}/{ident}_archive.torrent"
        lines.append(f"{i}. {title}")
        lines.append(f"   Downloads: {dl:,} | Item: https://archive.org/details/{ident}")
        lines.append(f"   Torrent: {torrent}")
        lines.append("")
    lines.append("Pass the .torrent URL directly to torrent_download as 'link' (the tool fetches it and "
                 "auto-repairs archive.org's corrupt webseed), or check item pages for direct file downloads.")
    return "\n".join(lines)




