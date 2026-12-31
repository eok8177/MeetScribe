import subprocess
import unittest
from unittest.mock import patch
import local_summary as summary


class SummaryTests(unittest.TestCase):
    def test_chunks_preserve_text(self):
        chunks = summary._chunks("a " * 6000, 1000)
        self.assertEqual(" ".join(chunks), ("a " * 6000).strip())
        self.assertTrue(all(len(chunk) <= 1000 for chunk in chunks))

    def test_empty(self):
        with self.assertRaises(ValueError):
            summary.summarize("  ")

    @patch.object(summary, "ready", return_value=True)
    @patch.object(summary, "_generate", return_value="Стислий протокол")
    def test_long_input(self, generate, _ready):
        self.assertTrue(summary.summarize("Рішення. " * 1500).startswith("Стислий протокол"))
        self.assertTrue(any(call.kwargs.get("partial") for call in generate.call_args_list))
        self.assertFalse(generate.call_args.kwargs.get("partial", False))

    @patch.object(summary, "ready", return_value=True)
    @patch.object(summary, "_generate", return_value="Підсумок")
    def test_progress_single(self, _generate, _ready):
        labels = []
        summary.summarize("Зустріч", progress=labels.append)
        self.assertEqual(labels, ["Створення підсумку…"])

    @patch.object(summary, "ready", return_value=True)
    @patch.object(summary, "_generate", return_value="Підсумок")
    def test_progress_multiple(self, _generate, _ready):
        labels = []
        summary.summarize("а" * 11000, progress=labels.append)
        self.assertEqual(labels, [
            "Підсумок · частина 1 з 3",
            "Підсумок · частина 2 з 3",
            "Підсумок · частина 3 з 3",
            "Об’єднання підсумків…",
        ])

    @patch.object(summary, "ready", return_value=True)
    @patch.object(summary, "_generate")
    def test_progress_reduction(self, generate, _ready):
        generate.side_effect = lambda text, partial=False: "б" * (len(text) // 2) if partial else "Готово"
        labels = []
        result = summary.summarize("а" * 20000, progress=labels.append)
        self.assertTrue(result.startswith("Готово"))
        self.assertTrue(any(label.startswith("Об’єднання підсумків… · частина") for label in labels))
        self.assertEqual(labels[-1], "Об’єднання підсумків…")

    @patch.object(summary, "ready", return_value=True)
    @patch.object(summary, "_complete", return_value="[2, 0, 2]")
    def test_select_indices(self, _complete, _ready):
        labels = []
        self.assertEqual(summary.select_indices(["Факт", "Вступ", "Рішення"], labels.append), [0, 2])
        self.assertEqual(labels, ["Вибір реплік · частина 1 з 1"])

    @patch.object(summary, "ready", return_value=True)
    @patch.object(summary, "_complete")
    def test_invalid_selection(self, complete, _ready):
        for output in ('[99]', '[true]', '["0"]', '[]', 'JSON: [0]', '[0, 1.0]',
                       '{"indexes":[0],"text":"extra"}', 'not JSON'):
            with self.subTest(output=output):
                complete.return_value = output
                with self.assertRaises(RuntimeError):
                    summary.select_indices(["Факт"])

    @patch.object(summary, "ready", return_value=True)
    @patch.object(summary, "_complete", return_value='{"indexes":[1]}')
    def test_selection_object(self, _complete, _ready):
        self.assertEqual(summary.select_indices(["Вступ", "Рішення"]), [1])

    @patch.object(summary, "ready", return_value=True)
    @patch.object(summary, "_select_group")
    def test_selection_bounded(self, select, _ready):
        select.side_effect = lambda group: list(dict.fromkeys(index for index, _ in group))[:8]
        lines = [f"Рішення {i} " + "а" * 900 for i in range(50)]
        selected = summary.select_indices(lines)
        self.assertEqual(len(selected), 8)
        self.assertEqual(selected, sorted(set(selected)))
        self.assertTrue(all(0 <= index < len(lines) for index in selected))

    def test_selection_empty(self):
        with self.assertRaises(ValueError):
            summary.select_indices(["", "  "])

    @patch.object(summary, "ready", return_value=True)
    @patch("local_summary.subprocess.run")
    def test_private_prompt(self, run, _ready):
        def fake(args, **kwargs):
            self.assertNotIn("Приватний текст", str(args))
            with open(args[args.index("-f") + 1], encoding="utf-8") as f:
                self.assertIn("Приватний текст", f.read())
            return subprocess.CompletedProcess(args, 0, stdout="## Підсумок")
        run.side_effect = fake
        result = summary.summarize("Приватний текст")
        self.assertTrue(result.startswith("## Підсумок"))
        self.assertIn("Перевірте відповідальних і строки", result)


if __name__ == "__main__":
    unittest.main()
