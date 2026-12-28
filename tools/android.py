"""Android APK builder for the harness.

Bundles a full, Gradle-free Android build chain (aapt2 -> javac -> d8 ->
package -> zipalign -> apksigner) plus an SDK bootstrapper, so any model can
create and compile Android apps with one command.

Usage via the `android` tool:
    android status              check JDK + SDK toolchain
    android setup               auto-install SDK/build-tools (needs internet)
    android new <name>          generate a minimal app skeleton
    android build <name|path>   compile + sign + verify an APK
    android list                list app skeletons
"""

import os
import re
import shutil
import struct
import subprocess
import sys
import time
import urllib.request
import zipfile
import zlib

if "tool" not in globals():
    def tool(name=None, description=None, params=None, required=None):
        def decorator(fn):
            return fn
        return decorator

_HARNESS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ANDROID_ROOT = os.path.join(_HARNESS_DIR, "android")
SDK_DIR = os.path.join(ANDROID_ROOT, "sdk")
PLATFORM = "android-34"
BUILD_TOOLS = "34.0.0"
BUNDLED_JDK = os.path.join(_HARNESS_DIR, "jdk")
CMDLINE_URL = "https://dl.google.com/android/repository/commandlinetools-win-11076708_latest.zip"

def _user_root():
    """Return a writable base for apps/out. Falls back under the user profile
    when the harness is installed in a read-only location
    (e.g. C:\\Program Files\\OHP), which broke `android new` / `android build`
    with a PermissionError from os.makedirs."""
    try:
        os.makedirs(ANDROID_ROOT, exist_ok=True)
        probe = os.path.join(ANDROID_ROOT, ".write_probe")
        with open(probe, "w", encoding="utf-8") as f:
            f.write("ok")
        os.remove(probe)
        return ANDROID_ROOT
    except OSError:
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        root = os.path.join(base, "OHP")
        os.makedirs(os.path.join(root, "out"), exist_ok=True)
        return root


USER_ROOT = _user_root()
APPS_DIR = os.path.join(USER_ROOT, "apps")
OUT_DIR = os.path.join(USER_ROOT, "out")
TMP_DIR = os.path.join(OUT_DIR, ".build")
KEYSTORE = os.path.join(OUT_DIR, "debug.keystore")


def _run(argv, timeout=900, input_data=None):
    jh = _find_java()
    env = os.environ.copy()
    if jh:
        env["JAVA_HOME"] = jh
        env["PATH"] = os.path.join(jh, "bin") + os.pathsep + env.get("PATH", "")
    if isinstance(argv, (list, tuple)):
        argv = list(argv)
        if argv[0].lower().endswith(".bat"):
            argv = ["cmd.exe", "/c"] + argv
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              encoding="utf-8", errors="replace",
                              env=env, timeout=timeout, input=input_data)
    except FileNotFoundError:
        return -1, "command not found"
    except subprocess.TimeoutExpired:
        return -1, f"timed out after {timeout}s"
    out = proc.stdout or ""
    if proc.stderr:
        out += "\n[stderr] " + proc.stderr.strip()
    return proc.returncode, out.strip()


def _find_java():
    candidates = []
    bundled = os.path.join(BUNDLED_JDK, "bin", "java.exe")
    if os.path.isfile(bundled):
        candidates.append(BUNDLED_JDK)
    env_home = os.environ.get("JAVA_HOME", "")
    if env_home and os.path.isfile(os.path.join(env_home, "bin", "java.exe")):
        candidates.append(env_home)
    for root in (r"C:\Program Files\Eclipse Adoptium", r"C:\Program Files\Java",
                 r"C:\Program Files\Microsoft\jdk", os.environ.get("LOCALAPPDATA", "")):
        if not root or not os.path.isdir(root):
            continue
        for entry in sorted(os.listdir(root), reverse=True):
            if entry.lower().startswith("jdk") and os.path.isfile(os.path.join(root, entry, "bin", "java.exe")):
                candidates.append(os.path.join(root, entry))
    for c in candidates:
        if os.path.isfile(os.path.join(c, "bin", "java.exe")):
            return c
    return None


def _paths():
    bt = os.path.join(SDK_DIR, "build-tools", BUILD_TOOLS)
    pj = os.path.join(SDK_DIR, "platforms", PLATFORM, "android.jar")
    sm = os.path.join(SDK_DIR, "cmdline-tools", "latest", "bin", "sdkmanager.bat")
    return bt, pj, sm


def _sdk_status():
    bt, pj, sm = _paths()
    jh = _find_java()
    lines = []
    lines.append("JDK: " + (jh or "NOT FOUND"))
    lines.append("SDK root: " + (SDK_DIR if os.path.isdir(SDK_DIR) else "missing"))
    lines.append("sdkmanager: " + ("OK" if os.path.isfile(sm) else "missing"))
    lines.append(f"build-tools;{BUILD_TOOLS}: " + ("OK" if os.path.isfile(os.path.join(bt, "aapt2.exe")) else "missing"))
    lines.append(f"platforms;{PLATFORM}: " + ("OK" if os.path.isfile(pj) else "missing"))
    ready = jh and os.path.isfile(os.path.join(bt, "aapt2.exe")) and os.path.isfile(pj)
    lines.append("Ready to build: " + ("YES" if ready else "NO - run 'android setup'"))
    return "\n".join(lines)


def _bootstrap(jh):
    bt, pj, sm = _paths()
    log = ["JDK: " + jh]
    if not os.path.isdir(SDK_DIR):
        os.makedirs(SDK_DIR)
        log.append("created " + SDK_DIR)
    if not os.path.isfile(sm):
        os.makedirs(os.path.join(SDK_DIR, ".temp"), exist_ok=True)
        zpath = os.path.join(SDK_DIR, ".temp", "cmdline-tools.zip")
        log.append("downloading cmdline-tools...")
        try:
            urllib.request.urlretrieve(CMDLINE_URL, zpath)
        except Exception as e:
            return "\n".join(log) + f"\nERROR: download failed: {e}"
        extract = os.path.join(SDK_DIR, ".temp", "extract")
        if os.path.isdir(extract):
            shutil.rmtree(extract)
        os.makedirs(extract)
        with zipfile.ZipFile(zpath) as z:
            z.extractall(extract)
        src = os.path.join(extract, "cmdline-tools")
        dst = os.path.join(SDK_DIR, "cmdline-tools", "latest")
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.isdir(dst):
            shutil.rmtree(dst)
        shutil.move(src, dst)
        log.append("installed sdkmanager")
    if not os.path.isfile(sm):
        return "\n".join(log) + "\nERROR: sdkmanager still missing"
    rc, out = _run([sm, "--sdk_root=" + SDK_DIR, "--licenses"], timeout=600, input_data="y\n" * 60)
    log.append("licenses: " + ("accepted" if rc == 0 else "FAILED"))
    for pkg in (f"build-tools;{BUILD_TOOLS}", f"platforms;{PLATFORM}", "platform-tools"):
        rc, out = _run([sm, "--sdk_root=" + SDK_DIR, pkg], timeout=900)
        log.append(f"installed {pkg}: " + ("OK" if rc == 0 else "FAILED"))
        if rc != 0:
            log.append("  " + (out or "(no output)")[-400:])
    return "\n".join(log)


def _png(path, size=192):
    def px(x, y):
        cx, cy = x - size / 2.0, y - size / 2.0
        if cx * cx + cy * cy <= (size * 0.30) ** 2:
            return (255, 255, 255)
        if x < 2 or y < 2 or x >= size - 2 or y >= size - 2:
            return (255, 255, 255)
        return (244, 67, 54)
    raw = bytearray()
    for y in range(size):
        raw.append(0)
        for x in range(size):
            r, g, b = px(x, y)
            raw += bytes((r, g, b, 255))

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))
    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    data = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b""))
    with open(path, "wb") as f:
        f.write(data)


def _sanitize(name):
    name = re.sub(r"[^A-Za-z0-9_.-]+", "-", name).strip("-._")
    if not name:
        name = "myapp"
    return name.lower()


def _new(name, webview=False):
    name = _sanitize(name)
    if name in (".", ".."):
        return "Error: invalid app name."
    pkg_seg = name.replace("-", "")
    if pkg_seg[0].isdigit():
        pkg_seg = "app" + pkg_seg
    pkg = "com.example." + pkg_seg
    appdir = os.path.join(APPS_DIR, name)
    if os.path.isdir(appdir):
        return f"Error: {appdir} already exists. Pick another name or delete it."
    label = name.capitalize()
    src_dir = os.path.join(appdir, "src", *pkg.split("."))
    res = os.path.join(appdir, "res")
    os.makedirs(src_dir, exist_ok=True)
    os.makedirs(os.path.join(res, "layout"), exist_ok=True)
    os.makedirs(os.path.join(res, "values"), exist_ok=True)
    os.makedirs(os.path.join(res, "mipmap"), exist_ok=True)

    if webview:
        # --- WebView app skeleton ---
        os.makedirs(os.path.join(appdir, "assets"), exist_ok=True)
        manifest = f'''<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="{pkg}">

    <uses-permission android:name="android.permission.INTERNET" />

    <application
        android:label="@string/app_name"
        android:icon="@mipmap/ic_launcher"
        android:allowBackup="true">

        <activity
            android:name=".MainActivity"
            android:exported="true">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
        </activity>
    </application>
</manifest>
'''
        main_java = f'''package {pkg};

import android.app.Activity;
import android.graphics.Color;
import android.os.Build;
import android.os.Bundle;
import android.view.View;
import android.view.Window;
import android.view.WindowManager;
import android.webkit.WebChromeClient;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.view.KeyEvent;

public class MainActivity extends Activity {{

    private WebView webView;

    @Override
    protected void onCreate(Bundle savedInstanceState) {{
        super.onCreate(savedInstanceState);
        requestWindowFeature(Window.FEATURE_NO_TITLE);

        // Transparent status bar (API 21+)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {{
            Window window = getWindow();
            window.clearFlags(WindowManager.LayoutParams.FLAG_TRANSLUCENT_STATUS);
            window.addFlags(WindowManager.LayoutParams.FLAG_DRAWS_SYSTEM_BAR_BACKGROUNDS);
            window.setStatusBarColor(Color.TRANSPARENT);
            window.getDecorView().setSystemUiVisibility(
                View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN);
        }}

        setContentView(R.layout.activity_main);

        webView = (WebView) findViewById(R.id.webview);
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(true);
        settings.setAllowContentAccess(true);
        settings.setUseWideViewPort(true);
        settings.setLoadWithOverviewMode(true);
        settings.setCacheMode(WebSettings.LOAD_NO_CACHE);

        webView.setWebViewClient(new WebViewClient());
        webView.setWebChromeClient(new WebChromeClient());
        webView.loadUrl("file:///android_asset/index.html");
    }}

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {{
        if (keyCode == KeyEvent.KEYCODE_BACK && webView.canGoBack()) {{
            webView.goBack();
            return true;
        }}
        return super.onKeyDown(keyCode, event);
    }}
}}
'''
        layout = '''<?xml version="1.0" encoding="utf-8"?>
<FrameLayout xmlns:android="http://schemas.android.com/apk/res/android"
    android:layout_width="match_parent"
    android:layout_height="match_parent">

    <WebView
        android:id="@+id/webview"
        android:layout_width="match_parent"
        android:layout_height="match_parent" />
</FrameLayout>
'''
        index_html = '''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
<title>My App</title>
<style>
  * { margin: 0; padding: 0; box-sizing: border-box; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
    min-height: 100vh;
    background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
    display: flex; flex-direction: column;
    align-items: center; justify-content: center;
    color: white; padding: 24px;
  }
  .container { text-align: center; max-width: 400px; }
  h1 { font-size: 2.5em; margin-bottom: 16px; text-shadow: 0 2px 4px rgba(0,0,0,0.3); }
  p { font-size: 1.2em; opacity: 0.9; line-height: 1.5; margin-bottom: 24px; }
  .btn {
    background: white; color: #667eea; border: none; padding: 14px 32px;
    border-radius: 30px; font-size: 1.1em; font-weight: 600;
    cursor: pointer; box-shadow: 0 4px 15px rgba(0,0,0,0.2);
    transition: transform 0.2s, box-shadow 0.2s;
  }
  .btn:active { transform: scale(0.95); box-shadow: 0 2px 8px rgba(0,0,0,0.2); }
  #counter { font-size: 3em; font-weight: 700; margin: 16px 0; }
</style>
</head>
<body>
  <div class="container">
    <h1>Hello!</h1>
    <p>Your app is working. Edit assets/index.html to customize.</p>
    <div id="counter">0</div>
    <button class="btn" onclick="tap()">Tap Me</button>
  </div>
  <script>
    let n = 0;
    function tap() {
      n++;
      document.getElementById('counter').textContent = n;
    }
  </script>
</body>
</html>
'''
        strings = f'''<?xml version="1.0" encoding="utf-8"?>
<resources>
    <string name="app_name">{label}</string>
</resources>
'''
        with open(os.path.join(appdir, "AndroidManifest.xml"), "w", encoding="utf-8") as f:
            f.write(manifest)
        with open(os.path.join(src_dir, "MainActivity.java"), "w", encoding="utf-8") as f:
            f.write(main_java)
        with open(os.path.join(res, "layout", "activity_main.xml"), "w", encoding="utf-8") as f:
            f.write(layout)
        with open(os.path.join(res, "values", "strings.xml"), "w", encoding="utf-8") as f:
            f.write(strings)
        with open(os.path.join(appdir, "assets", "index.html"), "w", encoding="utf-8") as f:
            f.write(index_html)
        _png(os.path.join(res, "mipmap", "ic_launcher.png"))
        return (f"Created WebView app skeleton at {appdir}\n"
                f"  package: {pkg}\n"
                f"  HTML: {os.path.join(appdir, 'assets', 'index.html')}\n"
                "Edit assets/index.html with your HTML/CSS/JS, then run: "
                f"android build {name}")

    # --- Native Java app skeleton ---
    manifest = f'''<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="{pkg}">

    <application
        android:label="@string/app_name"
        android:icon="@mipmap/ic_launcher"
        android:allowBackup="true">

        <activity
            android:name=".MainActivity"
            android:exported="true">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
        </activity>
    </application>
</manifest>
'''
    main_java = f'''package {pkg};

import android.app.Activity;
import android.os.Bundle;
import android.widget.Button;
import android.widget.TextView;

public class MainActivity extends Activity {{

    private int count = 0;

    @Override
    protected void onCreate(Bundle savedInstanceState) {{
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);

        final TextView label = (TextView) findViewById(R.id.label);
        Button button = (Button) findViewById(R.id.button);

        button.setOnClickListener(v -> {{
            count++;
            label.setText("Taps: " + count);
        }});
    }}
}}
'''
    layout = '''<?xml version="1.0" encoding="utf-8"?>
<LinearLayout xmlns:android="http://schemas.android.com/apk/res/android"
    android:layout_width="match_parent"
    android:layout_height="match_parent"
    android:orientation="vertical"
    android:gravity="center"
    android:padding="24dp">

    <TextView
        android:id="@+id/title"
        android:layout_width="wrap_content"
        android:layout_height="wrap_content"
        android:text="@string/title"
        android:textSize="24sp"
        android:textStyle="bold"
        android:layout_marginBottom="24dp" />

    <TextView
        android:id="@+id/label"
        android:layout_width="wrap_content"
        android:layout_height="wrap_content"
        android:text="Taps: 0"
        android:textSize="20sp"
        android:layout_marginBottom="24dp" />

    <Button
        android:id="@+id/button"
        android:layout_width="wrap_content"
        android:layout_height="wrap_content"
        android:text="@string/button" />
</LinearLayout>
'''
    strings = f'''<?xml version="1.0" encoding="utf-8"?>
<resources>
    <string name="app_name">{label}</string>
    <string name="title">Hello {label}!</string>
    <string name="button">Tap me</string>
</resources>
'''
    with open(os.path.join(appdir, "AndroidManifest.xml"), "w", encoding="utf-8") as f:
        f.write(manifest)
    with open(os.path.join(src_dir, "MainActivity.java"), "w", encoding="utf-8") as f:
        f.write(main_java)
    with open(os.path.join(res, "layout", "activity_main.xml"), "w", encoding="utf-8") as f:
        f.write(layout)
    with open(os.path.join(res, "values", "strings.xml"), "w", encoding="utf-8") as f:
        f.write(strings)
    _png(os.path.join(res, "mipmap", "ic_launcher.png"))
    return (f"Created app skeleton at {appdir}\n"
            f"  package: {pkg}\n"
            "Next: edit src/**/MainActivity.java / res/**/*.xml as you like, "
            f"then run: android build {name}")


def _resolve_app(name):
    name = name.strip().strip('"').strip("'")
    if os.path.isdir(name):
        return os.path.abspath(name)
    cand = os.path.join(APPS_DIR, name)
    if os.path.isdir(cand):
        return cand
    legacy = os.path.join(ANDROID_ROOT, "app")
    if os.path.isdir(legacy) and os.path.isfile(os.path.join(legacy, "AndroidManifest.xml")):
        return legacy
    return None


def _fail(steps):
    """Report the failing step with enough surrounding log for an LLM to
    self-correct: the FIRST error line matters as much as the last one."""
    trail = " -> ".join(s for s, rc, _ in steps)
    for step, rc, out in steps:
        if rc != 0:
            text = out or "(no output)"
            if len(text) > 4000:
                text = text[:1500] + "\n...[snip]...\n" + text[-2500:]
            return (f"[android] FAILED at {step} (exit {rc})\n"
                    f"pipeline: {trail}\n\n{text}")
    return "[android] FAILED with unknown error"


def _read_manifest(appdir: str) -> str:
    try:
        with open(os.path.join(appdir, "AndroidManifest.xml"), encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def _app_package(appdir: str) -> str:
    m = re.search(r'package\s*=\s*"([^"]+)"', _read_manifest(appdir))
    return m.group(1) if m else ""


def _app_info_text(appdir: str) -> str:
    name = os.path.basename(appdir.rstrip("\\/"))
    man = _read_manifest(appdir)
    pkg = _app_package(appdir)
    activities = re.findall(r'<activity[^>]*android:name="([^"]*)"', man)
    perms = re.findall(r'<uses-permission[^>]*android:name="([^"]*)"', man)
    minsdk = re.search(r'<uses-sdk[^>]*android:minSdkVersion="([^"]*)"', man)
    layouts = []
    ldir = os.path.join(appdir, "res", "layout")
    if os.path.isdir(ldir):
        layouts = sorted(f for f in os.listdir(ldir) if f.endswith(".xml"))
    nstrings = 0
    sfile = os.path.join(appdir, "res", "values", "strings.xml")
    if os.path.isfile(sfile):
        with open(sfile, encoding="utf-8") as f:
            nstrings = len(re.findall(r"<string\s+name=", f.read()))
    apk = os.path.join(OUT_DIR, name + "-debug.apk")
    apk_s = f"{os.path.getsize(apk):,} bytes, built {time.strftime('%Y-%m-%d %H:%M', time.localtime(os.path.getmtime(apk)))}" if os.path.isfile(apk) else "not built yet"
    lines = [
        f"App: {name}",
        f"Package: {pkg or '(unknown)'}",
        f"Activities: {', '.join(activities) if activities else '(none declared)'}",
        f"Permissions: {', '.join(perms) if perms else '(none)'}",
        f"Layouts: {', '.join(layouts) if layouts else '(none)'}",
        f"Strings defined: {nstrings}",
        f"APK: {apk_s}",
    ]
    return "\n".join(lines)


def _build(appdir, sdk_version="21"):
    jh = _find_java()
    if not jh:
        return "Error: no JDK found. Install JDK 17+ or set JAVA_HOME."
    bt, pj, sm = _paths()
    # Use the available platform jar
    if not os.path.isfile(pj):
        # Try to find any available platform jar
        platforms_dir = os.path.join(SDK_DIR, "platforms")
        if os.path.isdir(platforms_dir):
            for platform in sorted(os.listdir(platforms_dir), reverse=True):
                candidate = os.path.join(platforms_dir, platform, "android.jar")
                if os.path.isfile(candidate):
                    pj = candidate
                    break
    if not os.path.isfile(os.path.join(bt, "aapt2.exe")) or not os.path.isfile(pj):
        return ("Error: Android SDK not installed. Run 'android setup' first.\n" + _sdk_status())
    name = os.path.basename(appdir.rstrip("\\/"))
    build = os.path.join(TMP_DIR, name)
    res_zip = os.path.join(build, "res.zip")
    base_apk = os.path.join(build, "base.apk")
    gen = os.path.join(build, "gen")
    classes = os.path.join(build, "classes")
    dex = os.path.join(build, "dex")
    unsigned = os.path.join(build, "app-unsigned.apk")
    aligned = os.path.join(build, "app-aligned.apk")
    final_apk = os.path.join(OUT_DIR, name + "-debug.apk")
    for d in (build, classes, dex, gen):
        os.makedirs(d, exist_ok=True)
    steps = []

    rc, out = _run([os.path.join(bt, "aapt2.exe"), "compile", "--dir", os.path.join(appdir, "res"), "-o", res_zip])
    steps.append(("aapt2 compile", rc, out))
    if rc != 0:
        return _fail(steps)

    link_args = [os.path.join(bt, "aapt2.exe"), "link", "-o", base_apk, "-I", pj,
                    "--manifest", os.path.join(appdir, "AndroidManifest.xml"),
                    "--java", gen, "--min-sdk-version", sdk_version,
                    "--target-sdk-version", "31"]
    assets_dir = os.path.join(appdir, "assets")
    if os.path.isdir(assets_dir):
        # Verify assets exist
        asset_files = []
        for root, dirs, files in os.walk(assets_dir):
            for f in files:
                rel = os.path.relpath(os.path.join(root, f), assets_dir)
                asset_files.append(rel)
        if asset_files:
            link_args += ["-A", assets_dir]
        else:
            pass  # No assets to include
    # Version injection: apps may ship version.properties (versionCode=2,
    # versionName=1.1). Defaults keep APK analyzers happy (no empty fields).
    vcode, vname = "1", "1.0"
    ver_path = os.path.join(appdir, "version.properties")
    if os.path.isfile(ver_path):
        try:
            with open(ver_path, encoding="utf-8") as vf:
                for line in vf:
                    if "=" in line:
                        k, _, v = line.partition("=")
                        k = k.strip().lower()
                        v = v.strip()
                        if k == "versioncode":
                            vcode = v
                        elif k == "versionname":
                            vname = v
        except OSError:
            pass
    link_args += ["--version-code", vcode, "--version-name", vname]
    link_args.append(res_zip)
    rc, out = _run(link_args)
    steps.append(("aapt2 link", rc, out))
    if rc != 0:
        return _fail(steps)

    src_files = []
    for root, _dirs, files in os.walk(os.path.join(appdir, "src")):
        for fn in sorted(files):
            if fn.endswith(".java"):
                src_files.append(os.path.join(root, fn))
    for root, _dirs, files in os.walk(gen):
        for fn in sorted(files):
            if fn.endswith(".java"):
                src_files.append(os.path.join(root, fn))
    if not src_files:
        return "Error: no .java sources found in app."
    rc, out = _run([os.path.join(jh, "bin", "javac.exe"), "--release", "17",
                    "-classpath", pj, "-d", classes] + src_files, timeout=300)
    steps.append(("javac", rc, out))
    if rc != 0:
        return _fail(steps)

    classes_jar = os.path.join(build, "classes.jar")
    rc, out = _run([os.path.join(jh, "bin", "jar.exe"), "cf", classes_jar, "-C", classes, "."])
    steps.append(("jar classes", rc, out))
    if rc != 0:
        return _fail(steps)

    rc, out = _run([os.path.join(jh, "bin", "java.exe"), "-Xmx1024M",
                    "-cp", os.path.join(bt, "lib", "d8.jar"),
                    "com.android.tools.r8.D8", "--release", "--lib", pj,
                    "--output", dex, classes_jar], timeout=300)
    steps.append(("d8", rc, out))
    if rc != 0:
        return _fail(steps)

    classes_dex = os.path.join(dex, "classes.dex")
    with zipfile.ZipFile(base_apk) as src, zipfile.ZipFile(unsigned, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            dst.writestr(info, src.read(info.filename))
        dst.write(classes_dex, "classes.dex")
    steps.append(("package apk", 0, ""))

    rc, out = _run([os.path.join(bt, "zipalign.exe"), "-f", "4", unsigned, aligned])
    steps.append(("zipalign", rc, out))
    if rc != 0:
        return _fail(steps)

    if not os.path.isfile(KEYSTORE):
        os.makedirs(OUT_DIR, exist_ok=True)
        rc, out = _run([os.path.join(jh, "bin", "keytool.exe"), "-genkeypair",
                        "-keystore", KEYSTORE, "-alias", "androiddebugkey",
                        "-keyalg", "RSA", "-keysize", "2048", "-validity", "10000",
                        "-storepass", "android", "-keypass", "android",
                        "-dname", "CN=Android Debug,O=Android,C=US"])
        steps.append(("keytool", rc, out))
        if rc != 0:
            return _fail(steps)

    apksigner = os.path.join(bt, "apksigner.bat")
    rc, out = _run([apksigner, "sign", "--v1-signing-enabled", "true",
                    "--v2-signing-enabled", "true", "--v3-signing-enabled", "true",
                    "--ks", KEYSTORE, "--ks-pass", "pass:android",
                    "--key-pass", "pass:android", "--out", final_apk, aligned])
    steps.append(("apksigner", rc, out))
    if rc != 0:
        return _fail(steps)

    rc, verify_out = _run([apksigner, "verify", "--verbose", final_apk])
    steps.append(("apksigner verify", rc, verify_out))
    schemes = []
    for line in (verify_out or "").splitlines():
        m = re.search(r"Verified using (v[0-9.]+ scheme(?: \([^)]*\))?): true", line)
        if m:
            schemes.append(m.group(1).strip())
    badging = ""
    rc2, badging = _run([os.path.join(bt, "aapt2.exe"), "dump", "badging", final_apk])
    meta = []
    if rc2 == 0:
        for line in badging.splitlines():
            for prefix in ("package:", "sdkVersion:", "targetSdkVersion:", "launchable-activity:"):
                if line.startswith(prefix):
                    meta.append(line)
    size = os.path.getsize(final_apk)
    lines = [f"[android] BUILD OK -> {final_apk} ({size:,} bytes)",
             "  signatures: " + (", ".join(schemes) or "none verified")]
    if meta:
        lines.append("  " + meta[0])
        for m in meta[1:]:
            if not m.startswith("package"):
                lines.append("  " + m)
    return "\n".join(lines)


def _adb_path():
    """Return the path to adb.exe in the SDK, or None if not found."""
    bt = os.path.join(SDK_DIR, "platform-tools")
    exe = os.path.join(bt, "adb.exe")
    return exe if os.path.isfile(exe) else None


def _adb(args_list, timeout=60):
    """Run an adb command and return (returncode, stdout)."""
    adb = _adb_path()
    if not adb:
        return 1, "Error: adb not found. Is the Android SDK platform-tools installed?"
    try:
        proc = subprocess.Popen([adb] + args_list,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True)
        try:
            out, _ = proc.communicate(timeout=timeout)
            return proc.returncode, out or ""
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            return -1, f"(timed out after {timeout}s)"
    except Exception as e:
        return 1, f"Error running adb: {e}"


def tool_android_install(app_name_or_apk):
    """Install an APK on a connected device or emulator via adb.

    If given an app name (from 'android new <name>'), builds it first and then
    installs the resulting APK. If given a direct .apk path, installs it in place.
    After installation, launches the app's main activity automatically."""
    apk_path = None
    if os.path.isfile(app_name_or_apk) and app_name_or_apk.lower().endswith(".apk"):
        apk_path = os.path.abspath(app_name_or_apk)
    else:
        resolved = _resolve_app(app_name_or_apk)
        if not resolved:
            return (f"Error: app '{app_name_or_apk}' not found. "
                    f"Use 'android list' to see available apps, or pass a direct .apk path.")
        build_result = _build(resolved)
        if not build_result.startswith("[android] BUILD OK"):
            return f"[android install] Build failed:\n{build_result}"
        apk_path = os.path.join(OUT_DIR, os.path.basename(resolved.rstrip("\\/")) + "-debug.apk")

    if not os.path.isfile(apk_path):
        return f"Error: APK not found at {apk_path}"

    rc, out = _adb(["install", "-r", apk_path], timeout=120)
    output_lines = ["[android install] " + ("OK" if rc == 0 else "FAILED") + f" -> {os.path.basename(apk_path)}"]
    if out:
        for line in out.splitlines()[:20]:
            output_lines.append("  " + line)
    if rc != 0:
        return "\n".join(output_lines)

    # Launch the main activity — extract package name from the APK's AndroidManifest
    pkg = None
    import re as _re
    with zipfile.ZipFile(apk_path) as zf:
        manifest_bytes = zf.read("AndroidManifest.xml")
    try:
        manifest_text = manifest_bytes.decode("utf-8", errors="replace")
    except Exception:
        manifest_text = ""
    m = _re.search(r'package="([^"]+)"', manifest_text)
    pkg = m.group(1) if m else None

    if pkg:
        act_line = ""
        rc4, act_out = _adb(["shell", "monkey", "-p", pkg, "-c",
                             "android.intent.category.LAUNCHER", "1"], timeout=15)
        if rc4 == 0:
            act_line = f"\n  launched: {pkg}"
        else:
            act_line = f"\n  (launch skipped — monkey exited {rc4})"
        output_lines.append(f"  package: {pkg}{act_line}")
    else:
        output_lines.append("  (could not determine package name from manifest)")

    return "\n".join(output_lines)


def tool_android_logcat(filter_tag=None):
    """Capture recent logcat entries, optionally filtered by a tag.

    Use 'android logcat' for the last ~100 lines of logs.
    Use 'android logcat <TAG>' to filter (e.g. 'android logcat ActivityManager')."""
    adb = _adb_path()
    if not adb:
        return "Error: adb not found."
    args = ["logcat", "-d"]  # -d = dump and exit (one-shot, no streaming)
    if filter_tag:
        args += ["-s", filter_tag]
    rc, out = _adb(args, timeout=30)
    if rc < 0:
        return "[android logcat] Timed out waiting for a device. Connect an emulator or USB device first."
    if rc != 0:
        return f"[android logcat] adb error (exit {rc}):\n{out or '(no output)'}"
    # Keep the last ~150 lines so the output is bounded
    lines = out.splitlines()
    cutoff = max(0, len(lines) - 150)
    snippet = "\n".join(lines[cutoff:])
    tag_note = f" (tag: {filter_tag})" if filter_tag else ""
    return (f"[android logcat]{tag_note} — {len(lines)} lines captured"
            f"\n{'─' * 60}\n{snippet}")


def tool_android_emulator(avd_name):
    """Launch an Android Virtual Device (AVD) by name.

    Lists available AVDs when called with no argument, or launches the named one."""
    emulator = os.path.join(SDK_DIR, "emulator", "emulator.exe")
    if not os.path.isfile(emulator):
        return "Error: emulator.exe not found in SDK. Run 'android setup' to install it."

    avd_manager = os.path.join(SDK_DIR, "emulator", "avdmanager.bat"
                               if os.name == "nt" else "avdmanager")
    # List available AVDs
    try:
        proc = subprocess.Popen([emulator, "-list-avds"],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True)
        list_out, _ = proc.communicate(timeout=15)
        rc_list = proc.returncode
    except Exception as e:
        return f"Error listing AVDs: {e}"
    avds = [line.strip() for line in (list_out or "").splitlines() if line.strip()]

    if not avd_name:
        if not avds:
            return ("[android emulator] No AVDs found.\n"
                    "Create one with Android Studio, then run 'android emulator <name>'.")
        return ("[android emulator] Available AVDs:\n  " + "\n  ".join(avds) +
                "\n\nLaunch one: android emulator <name>")

    if avd_name not in avds:
        return (f"Error: AVD '{avd_name}' not found.\n"
                f"Available: {', '.join(avds) or 'none'}")

    # Launch detached — don't wait for it to close
    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    proc = subprocess.Popen([emulator, avd_name], creationflags=creationflags)
    return (f"[android emulator] Launched '{avd_name}' (PID {proc.pid}).\n"
            "Wait ~30s for it to boot, then use 'android install <app>' or "
            "'android logcat' to interact with it.")


@tool(
    name="android",
    description=("Build Android apps into installable .apk files with a bundled Gradle-free toolchain. "
                 "Commands: 'status' (check JDK + Android SDK), 'setup' (auto-install SDK + build-tools, needs internet, first time only), "
                 "'new <name>' (generate a minimal app skeleton under android\\apps\\<name>), "
                 "'new <name> --webview' (generate an HTML/WebView app skeleton that loads assets/index.html), "
                 "'build <name-or-path>' (compile + sign + verify the app into an APK, output <writable>\\out\\<name>-debug.apk, "
                 "where <writable> is android\\ when the harness dir is writable, else %LOCALAPPDATA%\\OHP\\), "
                 "'list' (show app skeletons), "
                 "'install <name-or-apk>' (build+install the APK on a connected device/emulator via adb and launch it), "
                 "'logcat [tag]' (capture recent logcat, optionally filtered by tag — useful for debugging crashes), "
                 "'emulator [avd_name]' (list AVDs with no args, or launch the named one), "
                 "'info <name>' (show package/activities/permissions/layouts/APK status - call BEFORE editing to understand an app), "
                 "'clean <name>' (delete intermediate build files - use when builds act strangely), "
                 "'devices' (list connected devices/emulators), "
                 "'screenshot' (capture device screen to a PNG in android\\out), "
                 "'uninstall <name-or-package>' (remove the app from a device). "
                 "Workflow: android new <name> -> edit the .java / res files with the file tools -> android build <name> -> "
                 "android install <name>. "
                 "Each app is AndroidManifest.xml + src\\**\\*.java + res\\** (layout/values/mipmap). "
                 "The tool compiles with aapt2, javac --release 17, d8, packages, zipaligns and signs (v1+v2+v3) automatically."),
    params={
        "command": {"type": "string", "description": "One of: status / setup / list / new <name> [/ --webview] / build <name-or-path> / install <name-or-apk> / logcat [tag] / emulator [avd] / info <name> / clean <name> / devices / screenshot / uninstall <name-or-pkg>"},
    },
    required=["command"],
)
def tool_android(args):
    cmd = args.get("command", "").strip()
    if not cmd:
        return "Error: provide a command. See 'status', 'setup', 'new <name>', 'build <name-or-path>', 'list'."
    low = cmd.lower()
    if low == "status":
        return _sdk_status()
    if low == "setup":
        jh = _find_java()
        if not jh:
            return "Error: no JDK found. Install JDK 17+ (e.g. Eclipse Adoptium) before running android setup."
        return _bootstrap(jh)
    if low == "list":
        lines = ["Apps:"]
        if os.path.isdir(APPS_DIR):
            for entry in sorted(os.listdir(APPS_DIR)):
                if os.path.isfile(os.path.join(APPS_DIR, entry, "AndroidManifest.xml")):
                    lines.append("  " + entry)
        legacy = os.path.join(ANDROID_ROOT, "app")
        if os.path.isfile(os.path.join(legacy, "AndroidManifest.xml")):
            lines.append("  app  (legacy sample)")
        return "\n".join(lines) if len(lines) > 1 else "No apps yet. Use: android new <name>"
    parts = cmd.split(None, 1)
    action, rest = parts[0].lower(), (parts[1].strip() if len(parts) > 1 else "")
    if action == "new":
        if not rest:
            return "Error: usage 'android new <name>' or 'android new <name> --webview'."
        webview = "--webview" in rest.lower()
        rest = rest.replace("--webview", "").replace("--WebView", "").strip()
        if not rest:
            return "Error: usage 'android new <name>' or 'android new <name> --webview'."
        return _new(rest, webview=webview)
    if action == "build":
        if not rest:
            return "Error: usage 'android build <name-or-path>'."
        appdir = _resolve_app(rest)
        if not appdir:
            return (f"Error: app '{rest}' not found. Use 'android list' to see apps, "
                    f"or 'android new <name>' to create one.")
        return _build(appdir)
    if action == "install":
        if not rest:
            return "Error: usage 'android install <name-or-apk>'."
        return tool_android_install(rest)
    if action == "logcat":
        return tool_android_logcat(rest or None)
    if action == "emulator":
        return tool_android_emulator(rest or None)
    if action == "info":
        appdir = _resolve_app(rest) if rest else None
        if not appdir:
            return ("Error: usage 'android info <name-or-path>'. "
                    "Use 'android list' to see apps.")
        return _app_info_text(appdir)
    if action == "clean":
        if not rest:
            return "Error: usage 'android clean <name>'."
        bdir = os.path.join(TMP_DIR, os.path.basename(rest.strip().strip('"').strip("'")))
        if os.path.isdir(bdir):
            shutil.rmtree(bdir, ignore_errors=True)
            return f"Cleaned build dir for '{os.path.basename(bdir)}'. Next build is from scratch."
        return f"No build dir found for '{rest}' (nothing to clean)."
    if action == "devices":
        adb = _adb_path()
        if not adb or not os.path.isfile(adb):
            return "Error: adb missing - run 'android setup' first."
        rc, out = _adb(["devices", "-l"])
        return out or rc
    if action == "screenshot":
        adb = _adb_path()
        if not adb or not os.path.isfile(adb):
            return "Error: adb missing - run 'android setup' first."
        proc = subprocess.run([adb, "exec-out", "screencap", "-p"],
                              capture_output=True, timeout=90)
        if proc.returncode != 0 or not proc.stdout:
            err = (proc.stderr or b"").decode("utf-8", errors="replace")[:300]
            return f"Error: screencap failed. {err}"
        os.makedirs(OUT_DIR, exist_ok=True)
        fp = os.path.join(OUT_DIR, "screenshot-" + time.strftime("%Y%m%d-%H%M%S") + ".png")
        with open(fp, "wb") as sf:
            sf.write(proc.stdout)
        return f"Screenshot saved: {fp} ({len(proc.stdout):,} bytes)"
    if action == "uninstall":
        if not rest:
            return "Error: usage 'android uninstall <name-or-package>'."
        pkg = rest
        appdir = _resolve_app(rest)
        if appdir:
            pkg = _app_package(appdir) or rest
        adb = _adb_path()
        if not adb or not os.path.isfile(adb):
            return "Error: adb missing - run 'android setup' first."
        rc, out = _adb(["uninstall", pkg], timeout=120)
        return f"uninstall {pkg}: {out or ('exit ' + str(rc))}"
    return (f"Error: unknown android command '{action}'. "
            f"Try: status / setup / list / new <name> / build <name-or-path> / install <name-or-apk> / "
            f"logcat [tag] / emulator [avd] / info <name> / clean <name> / devices / screenshot / uninstall <name>")


if __name__ == "__main__":
    cmd = " ".join(sys.argv[1:]) if len(sys.argv) > 1 else "status"
    print(tool_android({"command": cmd}))
