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
