"""Тести обробки без мережі та мовних моделей."""
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
import wave

import processing as p


def silent_wav(path):
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        out.writeframes(b"\x00" * 32000)


def long_transcript():
    return p._transcript([
        (0, 10000, "mic", "Команда обговорює план запуску нового сервісу для клієнтів у різних регіонах України."),
        (10000, 20000, "remote", "Дизайнери підготували макети інтерфейсу та перевірили доступність основних сторінок продукту."),
        (20000, 30000, "mic", "Інженери працюють над інтеграцією платежів і тестуванням системи повідомлень перед релізом."),
    ])


class ProcessingTests(unittest.TestCase):
    def test_merge_and_summary(self):
        rows = [(2000, 3200, "remote", "Потрібно перевірити звіт."),
                (0, 1000, "mic", "Обговорюємо бюджет.")]
        transcript = p._transcript(rows)
        self.assertLess(transcript.index("Мікрофон"), transcript.index("Співрозмовники"))
        summary = p.extractive_summary(transcript)
        self.assertIn("Обговорюємо бюджет.", summary)
        self.assertIn("00:00:00", summary)
        self.assertNotIn("Надійно визначити", summary)

    def test_process_silence(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name in ("mic.wav", "remote.wav"):
                silent_wav(folder / name)
            with patch.object(p, "ready", return_value=True), patch.object(p, "_summary") as summary:
                p.process(folder, lambda _: None)
                summary.assert_not_called()
            self.assertIn("Мовлення не виявлено", (folder / "transcript.md").read_text())
            self.assertIn("Мовлення не виявлено", (folder / "summary.md").read_text())

    def test_missing_files(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(p, "ready", return_value=True):
            with self.assertRaisesRegex(RuntimeError, "Відсутній"):
                p.process(Path(tmp))

    def test_language_passed_to_both_tracks(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name in ("mic.wav", "remote.wav"):
                silent_wav(folder / name)
            with patch.object(p, "ready", return_value=True), \
                 patch.object(p, "_transcribe", return_value=[]) as transcribe:
                p.process(folder, lambda _: None, language="en")
            self.assertEqual([call.args[3] for call in transcribe.call_args_list], ["en", "en"])

    def test_process_forwards_backend_and_preserves_transcript(self):
        rows = [(0, 1000, "mic", "План запуску."), (1000, 2000, "remote", "Перевіримо макет.")]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name in ("mic.wav", "remote.wav"):
                silent_wav(folder / name)
            with patch.object(p, "ready", return_value=True), \
                 patch.object(p, "_transcribe", side_effect=[rows[:1], rows[1:]]), \
                 patch.object(p, "_summary", return_value="# Підсумок") as summary:
                p.process(folder, lambda _: None, backend="local")
            raw = p._transcript(rows)
            self.assertEqual((folder / "transcript.md").read_text(), raw)
            self.assertEqual(summary.call_args.args[0], raw)
            self.assertEqual(summary.call_args.kwargs["backend"], "local")

    def test_invalid_backend_rejected_before_processing(self):
        with patch.object(p, "ready") as ready:
            with self.assertRaises(ValueError):
                p.process(Path("."), backend="unknown")
            ready.assert_not_called()

    def test_whisper_progress_stream(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            audio = folder / "mic.wav"
            with wave.open(str(audio), "wb") as out:
                out.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                out.writeframes(bytes([100, 0]) * 160)
            cli = folder / "fake-whisper"
            cli.write_text(
                f"#!{sys.executable}\n"
                "import json, sys\n"
                "for n in (10, 10, 40, 90):\n"
                "    print(f'whisper_print_progress_callback: progress = {n:3d}%', file=sys.stderr, flush=True)\n"
                "out = sys.argv[sys.argv.index('-of') + 1] + '.json'\n"
                "with open(out, 'w') as f: json.dump({'transcription': []}, f)\n"
            )
            cli.chmod(0o755)
            events = []
            with patch.object(p, "CLI", cli), \
                 patch.object(p, "_active_model", return_value=(Path("fake-model"), "large-v3-turbo")):
                self.assertEqual(p._transcribe(audio, "mic", folder, "uk", events.append), [])
            self.assertEqual(events, ["Мікрофон · розпізнавання (large-v3-turbo)…", "Мікрофон · 10%",
                                      "Мікрофон · 40%", "Мікрофон · 90%", "Мікрофон · 100%"])

    def test_whisper_error_is_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            audio = folder / "remote.wav"
            with wave.open(str(audio), "wb") as out:
                out.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                out.writeframes(bytes([100, 0]) * 160)
            cli = folder / "fake-whisper"
            cli.write_text(f"#!{sys.executable}\nimport sys\nsys.stderr.write('x' * 10000)\nsys.exit(2)\n")
            cli.chmod(0o755)
            with patch.object(p, "CLI", cli), \
                 patch.object(p, "_active_model", return_value=(Path("fake-model"), "large-v3-turbo")):
                with self.assertRaises(RuntimeError) as error:
                    p._transcribe(audio, "remote", folder, progress=lambda _: None)
            self.assertLess(len(str(error.exception)), 900)

    def test_cloud_requires_opt_in(self):
        transcript = long_transcript()
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test", "MEETSCRIBE_OPENAI": "0"}), \
             patch.object(p, "_cloud_summary") as cloud, \
             patch.dict("sys.modules", {"local_summary": None, "codex_summary": None}):
            self.assertIn("Команда", p._summary(transcript, lambda _: None))
            cloud.assert_not_called()

    def test_codex_default_and_explicit(self):
        transcript = long_transcript()
        codex = types.SimpleNamespace(summarize=lambda text, progress: "# Рішення\nПлан запуску")
        with patch.dict(os.environ, {"MEETSCRIBE_OPENAI": "0"}), \
             patch.dict("sys.modules", {"codex_summary": codex}), \
             patch.object(p, "_cloud_summary") as cloud:
            result = p._summary(transcript, lambda _: None)
            self.assertIn("Джерело підсумку · Codex · GPT-6 Luna · low", result)
            self.assertIn("План запуску", result)
            cloud.assert_not_called()

    def test_codex_failure_uses_only_local(self):
        def fail(*args, **kwargs):
            raise RuntimeError("offline")
        codex = types.SimpleNamespace(summarize=fail)
        local = types.SimpleNamespace(ready=lambda: True, select_indices=lambda lines, progress: [1])
        with patch.dict(os.environ, {"MEETSCRIBE_OPENAI": "1", "OPENAI_API_KEY": "test"}), \
             patch.dict("sys.modules", {"codex_summary": codex, "local_summary": local}), \
             patch.object(p, "_cloud_summary") as cloud:
            result = p._summary(long_transcript(), lambda _: None, backend="codex")
            self.assertIn("Codex недоступний. локальна модель Qwen3-1.7B Q4_K_M", result)
            self.assertIn("Дизайнери", result)
            cloud.assert_not_called()

    def test_implicit_openai_without_key_falls_back(self):
        local = types.SimpleNamespace(ready=lambda: True, select_indices=lambda lines, progress: [1])
        with patch.dict(os.environ, {"MEETSCRIBE_OPENAI": "1", "OPENAI_API_KEY": ""}), \
             patch.dict("sys.modules", {"local_summary": local}), \
             patch.object(p, "_cloud_summary") as cloud:
            result = p._summary(long_transcript(), lambda _: None)
            self.assertIn("OpenAI недоступний", result)
            self.assertIn("Qwen3-1.7B", result)
            cloud.assert_not_called()

    def test_local_never_uses_cloud(self):
        with patch.dict(os.environ, {"MEETSCRIBE_OPENAI": "1", "OPENAI_API_KEY": "test"}), \
             patch.dict("sys.modules", {"codex_summary": None, "local_summary": None}), \
             patch.object(p, "_cloud_summary") as cloud:
            result = p._summary(long_transcript(), lambda _: None, backend="local")
            self.assertIn("локальний автоматичний витяг", result)
            cloud.assert_not_called()

    def test_explicit_openai_requires_opt_in_and_key(self):
        for env in ({"MEETSCRIBE_OPENAI": "0", "OPENAI_API_KEY": "test"},
                    {"MEETSCRIBE_OPENAI": "1", "OPENAI_API_KEY": ""}):
            with patch.dict(os.environ, env), patch.object(p, "_cloud_summary") as cloud:
                with self.assertRaises(ValueError):
                    p._summary(long_transcript(), lambda _: None, backend="openai")
                cloud.assert_not_called()
        with patch.dict(os.environ, {"MEETSCRIBE_OPENAI": "1", "OPENAI_API_KEY": "test"}), \
             patch.object(p, "_cloud_summary", return_value="# Підсумок") as cloud:
            result = p._summary(long_transcript(), lambda _: None, backend="openai")
            self.assertIn("Джерело підсумку · OpenAI", result)
            cloud.assert_called_once()

    def test_cloud_failure_falls_back(self):
        transcript = long_transcript()
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test", "MEETSCRIBE_OPENAI": "1"}), \
             patch.object(p, "_cloud_summary", side_effect=OSError), \
             patch.dict("sys.modules", {"local_summary": None}):
            self.assertIn("Команда", p._summary(transcript, lambda _: None))

    def test_short_soundcheck_never_calls_models(self):
        transcript = p._transcript([(0, 12000, "mic", "Раз, два, три. Мене чути? Перевірка мікрофона.")])
        with patch.dict(os.environ, {"MEETSCRIBE_OPENAI": "1", "OPENAI_API_KEY": "test"}), \
             patch.object(p, "_cloud_summary") as cloud, \
             patch.dict("sys.modules", {"local_summary": None}):
            summary = p._summary(transcript, lambda _: None)
        cloud.assert_not_called()
        self.assertIn("Надійно визначити", summary)
        self.assertNotIn("Раз, два, три", summary)
        self.assertNotIn("Урок", summary)

    def test_brief_meaningful_meetings_reach_codex(self):
        cases = [
            ["Начнем обсуждение.", "Проверю расписание.",
             "Нужно открыть выставочный зал к девяти утра в субботу.",
             "Для экскурсии подготовим карточки экспонатов к понедельнику.",
             "До свидания."],
            ["Треба надіслати звіт до п’ятниці."],
            ["Решили выпустить обновление завтра."],
            ["We need to deploy the feature by 7 pm."],
            ["Бюджет узгоджено."],
        ]
        codex = types.SimpleNamespace(summarize=lambda text, progress: "# Підсумок\nГотово.")
        with patch.dict("sys.modules", {"codex_summary": codex}), \
             patch.dict(os.environ, {"MEETSCRIBE_OPENAI": "0"}):
            for texts in cases:
                with self.subTest(texts=texts):
                    rows = [(i * 1000, (i + 1) * 1000, "mic", text)
                            for i, text in enumerate(texts)]
                    transcript = p._transcript(rows)
                    result = p._summary(transcript, lambda _: None)
                    self.assertIn("Codex · GPT-6 Luna · low", result)

    def test_repeated_action_is_not_noise(self):
        rows = [(i * 1000, (i + 1) * 1000, "mic", "Потрібно надіслати звіт завтра.")
                for i in range(5)]
        self.assertFalse(p._sparse(p._entries(p._transcript(rows))))

    def test_only_filler_or_repeated_noise_skips_models(self):
        for texts in (["Привіт.", "Дякую.", "До побачення."],
                      ["Абра кадабра."] * 5,
                      ["Проверка связи. Раз-два, шуршат картонки, хлопает занавеска."],
                      ["Раз два три. Мене чути?"] * 5):
            rows = [(i * 1000, (i + 1) * 1000, "mic", text) for i, text in enumerate(texts)]
            transcript = p._transcript(rows)
            self.assertTrue(p._sparse(p._entries(transcript)))
            result = p._summary(transcript, lambda _: None)
            self.assertIn("Надійно визначити", result)
            self.assertNotIn("> [", result)

    def test_soundcheck_with_substantive_action_is_retained(self):
        rows = [(0, 1000, "mic", "Раз-два, мене чути? Треба надіслати звіт до 17:00.")]
        self.assertFalse(p._sparse(p._entries(p._transcript(rows))))

    def test_validated_selection_and_fallback(self):
        import types
        transcript = long_transcript()
        local = types.SimpleNamespace(ready=lambda: True, select_indices=lambda lines, progress: [1])
        with patch.dict(os.environ, {"MEETSCRIBE_OPENAI": "0"}), patch.dict("sys.modules", {"local_summary": local}):
            summary = p._summary(transcript, lambda _: None, backend="local")
            self.assertIn("Дизайнери", summary)
            self.assertNotIn("Команда", summary)
            local.select_indices = lambda lines, progress: [999]
            fallback = p._summary(transcript, lambda _: None, backend="local")
            self.assertIn("Автоматичний витяг", fallback)
            self.assertIn("00:00:", fallback)
            local.select_indices = lambda lines, progress: [True]
            self.assertIn("Автоматичний витяг", p._summary(transcript, lambda _: None, backend="local"))

    def test_long_meeting_with_repeated_vocabulary_is_not_sparse(self):
        rows = []
        for first in ("дизайн", "розробка", "тестування", "документація", "підтримка"):
            for second in ("клієнтів", "партнерів", "команди", "сервісу", "продукту"):
                for third in ("важливі", "складні", "нові", "поточні", "планові", "термінові"):
                    i = len(rows)
                    rows.append((i * 1000, (i + 1) * 1000, "mic",
                                 f"{first} для {second}: {third} завдання потрібно обговорити."))
        self.assertFalse(p._sparse(p._entries(p._transcript(rows))))

    def test_repetitive_lines_are_sparse(self):
        rows = [(i * 1000, (i + 1) * 1000, "mic",
                 ("Проверка микрофона, меня слышно?" if i % 2 else "Раз, два, три."))
                for i in range(50)]
        self.assertTrue(p._sparse(p._entries(p._transcript(rows))))


if __name__ == "__main__":
    unittest.main()
