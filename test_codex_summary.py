"""Перевірки обгортки Codex без доступу до мережі."""
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

import codex_summary as c


class CodexSummaryTests(unittest.TestCase):
    def test_empty_input(self):
        with patch.object(c, "_executable") as executable:
            with self.assertRaisesRegex(RuntimeError, "порожній"):
                c.summarize("  ")
            executable.assert_not_called()

    def test_command_isolation_and_cleanup(self):
        seen = {}
        class FakeProcess:
            returncode = 0
            def __init__(self, args, **kwargs):
                seen.update(args=args, kwargs=kwargs, cwd=Path(kwargs["cwd"]))
                output = Path(args[args.index("--output-last-message") + 1])
                output.write_text("## Підсумок\n\nФакт [00:00:01–00:00:04].", encoding="utf-8")
            def communicate(self, input, timeout):
                seen.update(input=input, timeout=timeout)
        with patch.object(c, "_executable", return_value="/fake/codex"), \
             patch.object(c.subprocess, "Popen", FakeProcess):
            result = c.summarize("секретний тестовий текст", lambda _: None)
        self.assertIn("Підсумок", result)
        self.assertEqual(seen["input"], "секретний тестовий текст")
        args = seen["args"]
        self.assertNotIn(seen["input"], " ".join(args))
        for flag, value in (("--model", "gpt-6-luna"), ("--effort", "low"),
                            ("--sandbox", "read-only"), ("--web-search", "disabled")):
            self.assertEqual(args[args.index(flag) + 1], value)
        for flag in ("--no-subagents", "--no-read-memories", "--ephemeral",
                     "--ignore-user-config", "--ignore-rules"):
            self.assertIn(flag, args)
        self.assertEqual(seen["kwargs"]["stderr"], subprocess.DEVNULL)
        self.assertEqual(seen["kwargs"]["stdout"], subprocess.DEVNULL)
        self.assertFalse(seen["cwd"].exists())

    def test_prompt_handles_rough_and_short_transcripts(self):
        prompt = c._command("/fake/codex", Path("/tmp/test"))[-1]
        for rule in ("українською", "помилки розпізнавання", "короткій зустрічі",
                     "невідомі скорочення", "невизначеність", "відносні формулювання",
                     "часову позначку", "адресата", "слова-паразити"):
            with self.subTest(rule=rule):
                self.assertIn(rule, prompt)

    def test_failure_is_sanitized(self):
        class FakeProcess:
            returncode = 1
            def __init__(self, *args, **kwargs):
                pass
            def communicate(self, **kwargs):
                pass
        with patch.object(c, "_executable", return_value="/fake/codex"), \
             patch.object(c.subprocess, "Popen", FakeProcess):
            with self.assertRaisesRegex(RuntimeError, "Codex не зміг") as exc:
                c.summarize("private transcript", lambda _: None)
        self.assertNotIn("private transcript", str(exc.exception))

    def test_timeout_stops_process(self):
        class FakeProcess:
            def __init__(self, *args, **kwargs):
                pass
            def communicate(self, **kwargs):
                raise subprocess.TimeoutExpired("codex", 1)
        with patch.object(c, "_executable", return_value="/fake/codex"), \
             patch.object(c.subprocess, "Popen", FakeProcess), patch.object(c, "_stop") as stop:
            with self.assertRaisesRegex(RuntimeError, "вчасно"):
                c.summarize("test", lambda _: None)
        stop.assert_called_once()

    def test_missing_output(self):
        class FakeProcess:
            returncode = 0
            def __init__(self, *args, **kwargs):
                pass
            def communicate(self, **kwargs):
                pass
        with patch.object(c, "_executable", return_value="/fake/codex"), \
             patch.object(c.subprocess, "Popen", FakeProcess):
            with self.assertRaisesRegex(RuntimeError, "не повернув"):
                c.summarize("test", lambda _: None)


if __name__ == "__main__":
    unittest.main()
