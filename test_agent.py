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
