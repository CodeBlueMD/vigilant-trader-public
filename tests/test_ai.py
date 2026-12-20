"""AI backend tests using a fake Claude Code program. Run: venv/bin/python -m unittest discover tests"""
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _env  # noqa: F401  (must come before project imports)

import ai_engine as ai


class FakeClaude(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.log = os.path.join(self.dir.name, "seen")
        self.engine = ai.AIEngine()

    def program(self, body: str) -> str:
        path = os.path.join(self.dir.name, "claude")
        with open(path, "w") as f:
            f.write("#!/bin/sh\n" + body + "\n")
        os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
        return path

    def test_clean_call_no_tools_no_api_key(self):
        path = self.program(f'echo "$@" > {self.log}; env >> {self.log}; pwd >> {self.log}; cat >> {self.log}; echo answer')
        with mock.patch.object(ai, "CLAUDE_CLI_PATH", path), \
             mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "should-not-pass", "CLAUDECODE": "1"}):
            self.assertEqual(self.engine._call_claude("sys", "the prompt"), "answer")
        seen = open(self.log).read()
        self.assertIn("--tools  --setting-sources", seen)   # empty values: no tools, no settings
        self.assertNotIn("ANTHROPIC_API_KEY", seen)
        self.assertNotIn("CLAUDECODE", seen)
        self.assertIn("the prompt", seen)
        self.assertNotIn(os.getcwd(), seen.split("PWD=")[0])

    def test_failure_and_missing_program_raise(self):
        path = self.program('echo "Failed to authenticate" ; exit 1')
        with mock.patch.object(ai, "CLAUDE_CLI_PATH", path):
            with self.assertRaisesRegex(RuntimeError, "authenticate"):
                self.engine._call_claude("s", "u")
        with mock.patch.object(ai, "CLAUDE_CLI_PATH", "/no/such/claude"):
            with self.assertRaises(ValueError):
                self.engine._call_claude("s", "u")

    def test_timeout_stays_enforced(self):
        self.assertEqual(self.engine.timeout, 30)
        self.engine.timeout = 1
        path = self.program("exec sleep 5")
        with mock.patch.object(ai, "CLAUDE_CLI_PATH", path):
            with self.assertRaises(ai.subprocess.TimeoutExpired):
                self.engine._call_claude("s", "u")

    def test_claude_only_no_backup(self):
        for backup in ("_call_groq", "_call_gemini", "_call_ollama"):
            self.assertFalse(hasattr(self.engine, backup))

    def test_limit_hit_returns_empty_and_says_so(self):
        path = self.program("echo \"You've hit your weekly limit\"; exit 1")
        with mock.patch.object(ai, "CLAUDE_CLI_PATH", path):
            self.assertEqual(self.engine.ask("s", "u"), "")
        self.assertEqual([b for b, _ in self.engine.status.failures], ["claude"])   # nothing tried after Claude
        self.assertEqual(self.engine.status.backend, "offline")
        self.assertEqual(self.engine.failure_note(), "AI analysis failed: Claude plan usage limit hit.")

    def test_expired_login_is_not_called_a_usage_limit(self):
        # The real 2026-11-30 error: it says "time limit" but it's a login problem
        path = self.program('echo "Failed to authenticate: this login reached its time limit and cannot be '
                            'renewed. Run claude auth login to sign in again"; exit 1')
        with mock.patch.object(ai, "CLAUDE_CLI_PATH", path), mock.patch.object(ai.time, "sleep") as sleep:
            self.engine.ask("s", "u")
        sleep.assert_not_called()   # a login error isn't retried
        self.assertIn("login expired", self.engine.failure_note())

    def test_failure_note_other_claude_error(self):
        path = self.program('echo "something odd"; exit 1')
        with mock.patch.object(ai, "CLAUDE_CLI_PATH", path):
            self.engine.ask("s", "u")
        self.assertEqual(self.engine.failure_note(), "AI analysis failed: Claude didn't answer.")

    def test_busy_is_retried_then_answers(self):
        count = os.path.join(self.dir.name, "count")
        path = self.program(f'echo x >> {count}; [ $(wc -l < {count}) -ge 3 ] && echo answer && exit 0; '
                            'echo "API Error: 529 Overloaded"; exit 1')
        with mock.patch.object(ai, "CLAUDE_CLI_PATH", path), mock.patch.object(ai.time, "sleep") as sleep:
            self.assertEqual(self.engine.ask("s", "u"), "answer")
        self.assertEqual(sleep.call_count, 2)

    def test_busy_gives_up_after_four_tries(self):
        path = self.program('echo "API Error: 529 Overloaded. retry-after: 7"; exit 1')
        with mock.patch.object(ai, "CLAUDE_CLI_PATH", path), mock.patch.object(ai.time, "sleep") as sleep:
            self.assertEqual(self.engine.ask("s", "u"), "")
        self.assertEqual(sleep.call_count, 3)
        self.assertTrue(all(7 <= c.args[0] < 8 for c in sleep.call_args_list))   # honours retry-after
        self.assertIn("busy", self.engine.failure_note())

    def test_each_error_gets_its_own_line(self):
        cases = {"timed out after 30 s": "longer than 30 seconds",
                 "Claude Code not found": "isn't installed",
                 "API Error: 404 not_found_error model: claude-x": "model name",
                 "You've hit your 5-hour limit": "usage limit"}
        for error, words in cases.items():
            self.assertIn(words, ai.classify_failure(error)[1], error)


class Triage(unittest.TestCase):
    ITEMS = [{"ticker": "T", "title": f"story {n}"} for n in range(3)]

    def run_with(self, reply):
        engine = ai.AIEngine()
        with mock.patch.object(engine, "ask", return_value=reply):
            return engine.triage_headlines(self.ITEMS)

    def test_keeps_only_chosen(self):
        kept, summary = self.run_with('{"keep": [2, 0, 0], "summary": "Unverified: x."}')
        self.assertEqual([i["title"] for i in kept], ["story 0", "story 2"])
        self.assertEqual(summary, "Unverified: x.")

    def test_tolerates_text_around_json(self):
        kept, _ = self.run_with('Here you go:\n```json\n{"keep": [1], "summary": ""}\n```')
        self.assertEqual([i["title"] for i in kept], ["story 1"])

    def test_empty_keep_is_a_valid_answer(self):
        self.assertEqual(self.run_with('{"keep": [], "summary": ""}')[0], [])

    def test_unusable_replies_keep_keyword_results(self):
        for reply in ("", "no json here", '{"summary": "x"}', '{"keep": [99]}', '{"keep": ["1"]}',
                      '{"keep": [true]}', '{"keep": "all"}', "{broken"):
            self.assertIsNone(self.run_with(reply), reply)


if __name__ == "__main__":
    unittest.main()
