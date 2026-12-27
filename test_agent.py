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
