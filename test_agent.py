"""Tests for the harness memory/reliability helpers. Run: python -m unittest -v"""

import os
import tempfile
import unittest

# Point all state files at a temp dir before importing agent.
_TMP = tempfile.mkdtemp()
os.environ["AGENT_SESSION_FILE"] = os.path.join(_TMP, "session.json")
os.environ["AGENT_MEMORY_FILE"] = os.path.join(_TMP, "memory.json")
os.environ["AGENT_LOG_FILE"] = os.path.join(_TMP, "agent.log.jsonl")

import agent  # noqa: E402


class TestNeedsTools(unittest.TestCase):
    def test_plain_chat_skips_tools(self):
        self.assertFalse(agent.needs_tools("hi"))
        self.assertFalse(agent.needs_tools("what is my name?"))

    def test_action_messages_use_tools(self):
        self.assertTrue(agent.needs_tools("read the file notes.txt"))
        self.assertTrue(agent.needs_tools("remember my code word is banana"))
        self.assertTrue(agent.needs_tools("open that one"))


class TestSession(unittest.TestCase):
    def test_round_trip_and_summary(self):
        messages = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "my code word is banana"},
            {"role": "assistant", "content": "ok"},
            {"role": "tool", "content": "huge tool dump"},
        ]
        agent.save_session(messages, summary="User code word is banana.")
        self.assertEqual(
            agent.load_session(),
            [
                {"role": "user", "content": "my code word is banana"},
                {"role": "assistant", "content": "ok"},
            ],
        )
        self.assertEqual(agent.load_summary(), "User code word is banana.")

    def test_trim_keeps_system_and_newest(self):
        messages = [{"role": "system", "content": "sys"}] + [
            {"role": "user", "content": "x" * 5000} for _ in range(10)
        ]
        trimmed = agent.trim_messages(messages)
        self.assertEqual(trimmed[0]["role"], "system")
        total = sum(len(m["content"]) for m in trimmed[1:])
        self.assertLessEqual(total, agent.HISTORY_CHARS + 100)


class TestFacts(unittest.TestCase):
    def test_remember_recall_forget(self):
        agent.remember_fact("name", "Ionel")
        agent.remember_fact("name", "Ionel Novac")  # replaces, no duplicate
        facts = [f for f in agent.load_facts() if f["key"] == "name"]
        self.assertEqual(facts, [{"key": "name", "value": "Ionel Novac"}])
        self.assertIn("Ionel Novac", agent.system_with_memory("You are helpful."))
        agent.forget_fact("name")
        self.assertNotIn("Ionel Novac", agent.system_with_memory("You are helpful."))


class TestCompaction(unittest.TestCase):
    def test_old_turns_become_summary(self):
        original_chat = agent.chat
        agent.chat = lambda *a, **k: {"role": "assistant", "content": "SUMMARY"}
        try:
            messages = [{"role": "system", "content": "sys"}] + [
                {"role": "user", "content": "y" * 2000} for _ in range(20)
            ]
            compacted = agent.maybe_compact(messages, "fake-model")
        finally:
            agent.chat = original_chat
        self.assertEqual(agent.load_summary(), "SUMMARY")
        self.assertLess(len(compacted), len(messages))
        self.assertIn("SUMMARY", agent.system_with_memory("sys"))


class TestExecTool(unittest.TestCase):
    def test_unknown_tool(self):
        self.assertIn("unknown tool", agent.exec_tool("nope", {}))

    def test_memory_tools_registered(self):
        for name in ("remember_fact", "recall_facts", "forget_fact"):
            self.assertIn(name, agent.TOOL_REGISTRY)


if __name__ == "__main__":
    unittest.main()


class TestWebStreaming(unittest.TestCase):
    def test_chat_calls_on_token_per_delta(self):
        import io
        import json as _json

        lines = b"".join(
            (_json.dumps(c) + "\n").encode()
            for c in [
                {"message": {"content": "Hel"}},
                {"message": {"content": "lo"}},
                {"message": {"content": ""}, "done": True, "eval_count": 2},
            ]
        )
        original = agent.urllib.request.urlopen
        agent.urllib.request.urlopen = lambda req, timeout=None: io.BytesIO(lines)
        try:
            seen = []
            result = agent.chat(
                "fake", [{"role": "user", "content": "hi"}],
                use_tools=False, stream_to_stdout=False, on_token=seen.append,
            )
        finally:
            agent.urllib.request.urlopen = original
        self.assertEqual(seen, ["Hel", "lo"])
        self.assertEqual(result["content"], "Hello")

    def test_web_chat_streams_ndjson_events(self):
        import json as _json
        import threading
        import urllib.request
        from http.server import HTTPServer

        original_chat = agent.chat
        original_model = agent.selected_model_name

        def fake_chat(model, messages, **kwargs):
            kwargs["on_token"]("Hel")
            kwargs["on_token"]("lo")
            return {"role": "assistant", "content": "Hello"}

        agent.chat = fake_chat
        agent.selected_model_name = "fake"
        agent.save_session([], summary="")
        server = HTTPServer(("127.0.0.1", 0), agent.ChatHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{server.server_address[1]}/api/chat",
                data=_json.dumps({"message": "hi", "model": "fake"}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                self.assertIn("application/x-ndjson", resp.headers["Content-Type"])
                events = [_json.loads(line) for line in resp if line.strip()]
        finally:
            server.shutdown()
            server.server_close()
            agent.chat = original_chat
            agent.selected_model_name = original_model
        self.assertEqual(
            events,
            [
                {"type": "token", "content": "Hel"},
                {"type": "token", "content": "lo"},
                {"type": "done", "content": "Hello", "tool_calls": []},
            ],
        )

    def test_web_ui_reads_stream(self):
        self.assertIn("getReader()", agent.WEB_HTML)
        self.assertIn("ev.type === 'token'", agent.WEB_HTML)


def _load_github_plugin():
    import importlib.util

    registry = {}

    def fake_tool(name, description, params, required=None):
        def decorator(fn):
            registry[name] = fn
            return fn
        return decorator

    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools", "github.py")
    spec = importlib.util.spec_from_file_location("github_plugin", path)
    mod = importlib.util.module_from_spec(spec)
    mod.__dict__["tool"] = fake_tool
    spec.loader.exec_module(mod)
    return mod, registry


class TestGitHubPlugin(unittest.TestCase):
    def setUp(self):
        self.mod, self.tools = _load_github_plugin()
        self.calls = []

        def fake_api(method, path, body=None, write=False):
            self.calls.append((method, path, body, write))
            if path.endswith("/issues") and method == "POST":
                return {"number": 7, "html_url": "https://github.com/x/y/issues/7"}, None
            if "/contents/" in path and method == "GET":
                return {"sha": "abc123"}, None
            if "/contents/" in path and method == "PUT":
                return {"commit": {"sha": "deadbeefcafe", "html_url": "https://github.com/x/y/commit/deadbee"}}, None
            return {}, None

        self.mod._api = fake_api

    def test_all_tools_registered(self):
        self.assertEqual(len(self.tools), 13)
        for name in ("github_repos", "github_commits", "github_issues",
                     "github_pull_requests", "github_read_file",
                     "github_search_code", "github_create_issue",
                     "github_comment", "github_update_issue",
                     "github_create_branch", "github_write_file",
                     "github_create_pull_request", "github_merge_pull_request"):
            self.assertIn(name, self.tools)

    def test_write_without_confirm_does_nothing(self):
        result = self.tools["github_create_issue"](
            {"repo": "x/y", "title": "Bug"})
        self.assertIn("NOT DONE", result)
        self.assertEqual(self.calls, [])

    def test_write_with_confirm_calls_api(self):
        result = self.tools["github_create_issue"](
            {"repo": "y", "title": "Bug", "confirm": True})
        self.assertIn("#7", result)
        method, path, body, write = self.calls[0]
        self.assertEqual((method, write), ("POST", True))
        self.assertIn("/repos/jacknavodari/y/issues", path)

    def test_write_file_updates_existing_with_sha(self):
        result = self.tools["github_write_file"]({
            "repo": "x/y", "path": "a.txt", "content": "hi",
            "message": "update", "confirm": True})
        self.assertIn("deadbee", result)
        put = [c for c in self.calls if c[0] == "PUT"][0]
        self.assertEqual(put[2]["sha"], "abc123")

    def test_bad_repo_rejected(self):
        self.assertIn("Error", self.tools["github_commits"]({"repo": "a/b/c"}))

    def test_github_messages_activate_tools(self):
        self.assertTrue(agent.needs_tools("what issues are open on github?"))
        self.assertTrue(agent.needs_tools("show recent commits in my repo"))


class TestEscX(unittest.TestCase):
    def test_esc_then_x_stops(self):
        d = agent.EscXDetector(window=0.6)
        self.assertFalse(d.feed("\x1b", now=100.0))
        self.assertTrue(d.feed("x", now=100.3))

    def test_esc_alone_and_x_alone_do_nothing(self):
        d = agent.EscXDetector(window=0.6)
        self.assertFalse(d.feed("x", now=100.0))
        self.assertFalse(d.feed("\x1b", now=100.0))
        self.assertFalse(d.feed("x", now=101.0))  # too late
        d3 = agent.EscXDetector()  # default window fits a deliberate press
        self.assertFalse(d3.feed("\x1b", now=0.0))
        self.assertTrue(d3.feed("x", now=1.2))
        d2 = agent.EscXDetector(window=0.6)
        d2.feed("\x1b", now=100.0)
        self.assertFalse(d2.feed("a", now=100.2))  # wrong key resets
        self.assertFalse(d2.feed("x", now=100.3))

    def test_watcher_buffers_typeahead(self):
        stopped = []
        w = agent.KeyWatcher(lambda: stopped.append(True))
        for key in "hello":
            w.feed_key(key)
        w.feed_key("\x7f")  # backspace
        self.assertEqual("".join(w.buffer), "hell")
        w.feed_key("\x1b")
        self.assertTrue(w.feed_key("X"))
        self.assertEqual(stopped, [True])
        self.assertEqual("".join(w.buffer), "hell")  # Esc+X not buffered

    def test_chat_interrupt_keeps_partial(self):
        import io
        import json as _json

        lines = b"".join(
            (_json.dumps(c) + "\n").encode()
            for c in [{"message": {"content": "partial answer"}}]
        )
        original = agent.urllib.request.urlopen
        agent.urllib.request.urlopen = lambda req, timeout=None: io.BytesIO(lines)
        agent._INTERRUPT.clear()
        try:
            with self.assertRaises(agent.AgentInterrupted) as ctx:
                agent.chat(
                    "fake", [{"role": "user", "content": "hi"}],
                    use_tools=False, stream_to_stdout=False,
                    on_token=lambda delta: agent._INTERRUPT.set(),
                )
            self.assertEqual(ctx.exception.partial, "partial answer")
        finally:
            agent.urllib.request.urlopen = original
            agent._INTERRUPT.clear()

    def test_run_command_interrupt_and_timeout(self):
        import sys as _sys
        import threading as _threading
        import time as _time

        sleep_cmd = f'"{_sys.executable}" -c "import time; time.sleep(30)"'
        agent._INTERRUPT.clear()
        _threading.Timer(0.5, agent._INTERRUPT.set).start()
        t0 = _time.monotonic()
        result = agent.exec_tool("run_command", {"command": sleep_cmd})
        self.assertIn("Interrupted by user", result)
        self.assertLess(_time.monotonic() - t0, 10)
        agent._INTERRUPT.clear()

        os.environ["AGENT_COMMAND_TIMEOUT"] = "1"
        try:
            t0 = _time.monotonic()
            result = agent.exec_tool(
                "run_command", {"command": sleep_cmd + " # timeout-test"})
            self.assertIn("timed out", result)
            self.assertLess(_time.monotonic() - t0, 10)
        finally:
            del os.environ["AGENT_COMMAND_TIMEOUT"]


class TestWebAudit(unittest.TestCase):
    def _server(self):
        import threading
        from http.server import ThreadingHTTPServer

        server = ThreadingHTTPServer(("127.0.0.1", 0), agent.ChatHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server, f"http://127.0.0.1:{server.server_address[1]}"

    def test_models_tools_history_status_endpoints(self):
        import json as _json
        import urllib.request

        agent.save_session(
            [{"role": "user", "content": "hello"},
             {"role": "assistant", "content": "hi there"}],
            summary="",
        )
        server, base = self._server()
        try:
            for path, key in [("/api/models", "models"), ("/api/tools", "tools"),
                              ("/api/history", "messages"), ("/api/status", "status")]:
                with urllib.request.urlopen(base + path, timeout=5) as resp:
                    data = _json.loads(resp.read())
                self.assertIn(key, data, path)
            with urllib.request.urlopen(base + "/api/history", timeout=5) as resp:
                history = _json.loads(resp.read())["messages"]
            self.assertEqual([m["content"] for m in history], ["hello", "hi there"])
        finally:
            server.shutdown(); server.server_close()

    def test_stop_interrupts_web_chat_and_saves_partial(self):
        import json as _json
        import threading
        import time as _time
        import urllib.request

        original_chat = agent.chat

        def slow_chat(model, messages, **kwargs):
            kwargs["on_token"]("partial")
            # Wait until /api/stop sets the interrupt flag.
            for _ in range(100):
                if agent._INTERRUPT.is_set():
                    raise agent.AgentInterrupted("partial")
                _time.sleep(0.05)
            return {"role": "assistant", "content": "too late"}

        agent.chat = slow_chat
        agent.save_session([], summary="")
        server, base = self._server()
        result = {}

        def do_chat():
            req = urllib.request.Request(
                base + "/api/chat",
                data=_json.dumps({"message": "hi", "model": "fake"}).encode(),
                headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=10) as resp:
                result["events"] = [_json.loads(l) for l in resp if l.strip()]

        thread = threading.Thread(target=do_chat)
        try:
            thread.start()
            _time.sleep(0.5)
            # Second chat while busy -> 409, status still responsive.
            req = urllib.request.Request(
                base + "/api/chat",
                data=_json.dumps({"message": "again"}).encode(),
                headers={"Content-Type": "application/json"}, method="POST")
            try:
                urllib.request.urlopen(req, timeout=5)
                self.fail("expected 409 while busy")
            except urllib.error.HTTPError as e:
                self.assertEqual(e.code, 409)
            req = urllib.request.Request(
                base + "/api/stop", data=b"{}",
                headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(_json.loads(resp.read())["status"], "stopping")
            thread.join(timeout=10)
        finally:
            server.shutdown(); server.server_close()
            agent.chat = original_chat
            agent._INTERRUPT.clear()
        types = [e["type"] for e in result["events"]]
        self.assertIn("stopped", types)
        saved = agent.load_session()
        self.assertTrue(any("partial" in m["content"] for m in saved))

    def test_web_ui_wiring(self):
        html = agent.WEB_HTML
        self.assertNotIn("toggleWebMode", html)          # dead button removed
        self.assertIn("api('/api/models')", html)        # GET, not POST
        self.assertIn("loadHistory", html)               # history on refresh
        self.assertIn("stopAgent", html)                 # stop button + Esc+X
        self.assertIn("modelSelect", html)
        self.assertIn("addEventListener('change'", html)  # model picker works

    def test_web_server_binds_localhost(self):
        server = agent.start_web_server(port=0)
        try:
            self.assertEqual(server.server_address[0], "127.0.0.1")
        finally:
            agent.stop_web_server()


class TestRelevantTools(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        agent.load_plugins()

    def test_code_turn_sends_only_core(self):
        names = agent.select_tool_names("fix the bug in agent.py and run tests")
        self.assertIn("edit_file", names)
        self.assertIn("run_command", names)
        self.assertNotIn("github_repos", names)
        self.assertNotIn("web_search", names)
        self.assertLess(len(names), 27)  # core grew: find_python, launch_app

    def test_github_turn_adds_github_group(self):
        names = agent.select_tool_names("check github issues and push")
        self.assertIn("github_issues", names)
        self.assertIn("edit_file", names)  # core still there

    def test_web_and_memory_groups(self):
        self.assertIn("web_search",
                      agent.select_tool_names("search the web for news"))
        self.assertIn("remember_fact",
                      agent.select_tool_names("remember this fact about me"))

    def test_schema_payload_shrinks(self):
        import json as _json

        full = len(_json.dumps(agent.build_tool_schemas()))
        subset = len(_json.dumps(agent.select_tools("fix agent.py")))
        self.assertLess(subset, full // 2)


class TestPermissionModes(unittest.TestCase):
    def setUp(self):
        agent.set_permission_mode("auto")
        agent._CONFIRM_HANDLER = None

    def tearDown(self):
        agent.set_permission_mode("auto")
        agent._CONFIRM_HANDLER = None

    def test_plan_blocks_writes_allows_reads(self):
        agent.set_permission_mode("plan")
        self.assertIn("plan mode", agent.exec_tool(
            "create_file", {"path": "x.txt", "content": "hi"}))
        self.assertIsNone(agent.permission_gate("read_file", {"path": "x"}))
        self.assertIsNone(agent.permission_gate(
            "run_command", {"command": "git status"}))
        self.assertIn("plan mode", agent.permission_gate(
            "run_command", {"command": "python script.py"}))

    def test_ask_without_handler_blocks_mutating(self):
        agent.set_permission_mode("ask")
        result = agent.exec_tool("edit_file", {"path": "x", "old": "a", "new": "b"})
        self.assertIn("NOT DONE", result)
        self.assertIsNone(agent.permission_gate("read_file", {"path": "x"}))

    def test_ask_with_handler_yes_and_no(self):
        agent.set_permission_mode("ask")
        agent._CONFIRM_HANDLER = lambda what: False
        self.assertIn("denied", agent.permission_gate("create_file", {}))
        agent._CONFIRM_HANDLER = lambda what: True
        self.assertIsNone(agent.permission_gate("create_file", {}))

    def test_auto_is_unchanged(self):
        self.assertIsNone(agent.permission_gate("create_file", {}))
        self.assertIsNone(agent.permission_gate(
            "run_command", {"command": "python x.py"}))

    def test_invalid_mode_rejected(self):
        self.assertIsNone(agent.set_permission_mode("yolo"))
        self.assertEqual(agent.PERMISSION_MODE, "auto")


class TestAutoVerify(unittest.TestCase):
    def test_detect_unittest_project(self):
        import tempfile

        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "test_x.py"), "w") as f:
                f.write("import unittest\n")
            self.assertIn("unittest", agent.detect_verify_command(d))

    def test_run_verify_pass_and_fail(self):
        import tempfile

        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "test_x.py"), "w") as f:
                f.write("import unittest\nclass T(unittest.TestCase):\n"
                        "    def test_ok(self): self.assertTrue(True)\n")
            ok, report = agent.run_verify(d)
            self.assertTrue(ok, report)
            with open(os.path.join(d, "test_x.py"), "w") as f:
                f.write("import unittest\nclass T(unittest.TestCase):\n"
                        "    def test_bad(self): self.assertTrue(False)\n")
            ok, report = agent.run_verify(d)
            self.assertFalse(ok)
            self.assertIn("FAILED", report)


class TestContextDoctor(unittest.TestCase):
    def test_suggested_tiers_by_ram(self):
        self.assertEqual(agent.suggested_num_ctx(None, ram_gb=8), 8192)
        self.assertEqual(agent.suggested_num_ctx(None, ram_gb=16), 16384)
        self.assertEqual(agent.suggested_num_ctx(None, ram_gb=32), 32768)
        self.assertEqual(agent.suggested_num_ctx(None, ram_gb=64), 65536)

    def test_suggested_capped_by_model_context(self):
        original = agent.model_context_length
        agent.model_context_length = lambda model: 8192
        try:
            self.assertEqual(agent.suggested_num_ctx("m", ram_gb=64), 8192)
        finally:
            agent.model_context_length = original

    def test_doctor_warns_when_below_suggested(self):
        original_ctx = agent.model_context_length
        original_ram = agent.system_ram_gb
        agent.model_context_length = lambda model: 131072
        agent.system_ram_gb = lambda: 32.0
        original_num_ctx = agent.NUM_CTX
        agent.NUM_CTX = 8192  # pinned small: doctor should warn
        try:
            report = agent.context_doctor("big-model")
        finally:
            agent.model_context_length = original_ctx
            agent.system_ram_gb = original_ram
            agent.NUM_CTX = original_num_ctx
        self.assertEqual(report["suggested_num_ctx"], 32768)
        self.assertTrue(any("below the suggested" in w
                            for w in report["warnings"]))
        self.assertGreater(report["tool_schema_tokens_all"],
                           report["tool_schema_tokens_core"])

    def test_doctor_endpoint(self):
        import json as _json
        import threading
        import urllib.request
        from http.server import ThreadingHTTPServer

        server = ThreadingHTTPServer(("127.0.0.1", 0), agent.ChatHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = (f"http://127.0.0.1:{server.server_address[1]}"
                   "/api/doctor?model=fake")
            with urllib.request.urlopen(url, timeout=5) as resp:
                data = _json.loads(resp.read())
            self.assertIn("effective_num_ctx", data)
            self.assertIn("warnings", data)
        finally:
            server.shutdown(); server.server_close()
