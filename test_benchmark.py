import contextlib
import csv
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock

import benchmark
import core


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config = core.ClaudeConfig(folder.name)
        self.file = Path(folder.name) / "results.csv"
        self.cancel = threading.Event()
        self.system = Mock()
        self.system.managed.return_value = (Mock(), core.Settings(32768, False, "coding", "CUDA1"))
        self.system.server_status.return_value = ("ready", 32768)
        self.system.api_key.return_value = "secret-placeholder"
        self.requests = []

        @contextlib.contextmanager
        def request(path, proc, key, body):
            self.assertEqual(path, "/completion")
            self.assertFalse(body["cache_prompt"])
            self.requests.append(body["n_predict"])
            rate = [200, 12, 33, 15][(len(self.requests)-1) % 4]
            final = dict(stop=True, timings=dict(predicted_n=body["n_predict"],
                         prompt_per_second=234.5, predicted_per_second=rate))
            yield [b'data: {"content":"hello"}', b'', b'data: '+json.dumps(final).encode()]
        self.system.request = request

    def execute(self):
        return benchmark.run(self.config, self.system, self.file, lambda _: None, self.cancel)

    def test_median_append_and_privacy(self):
        result = self.execute()
        self.assertEqual(self.requests, [16, 128, 128, 128])
        self.assertEqual(result["generation_tps"], 15)
        self.assertEqual(result["devices"], "CUDA1")
        self.execute()
        with self.file.open() as stream:
            self.assertEqual(len(list(csv.DictReader(stream))), 2)
        self.assertNotIn("secret-placeholder", self.file.read_text())
        self.assertNotIn("hello", self.file.read_text())

    def test_cancel(self):
        self.cancel.set()
        self.assertIsNone(self.execute())
        self.assertFalse(self.file.exists())

    def test_no_server(self):
        self.system.managed.return_value = (None, None)
        with self.assertRaises(core.ToggleError):
            self.execute()
        self.system.api_key.assert_not_called()

    def test_missing_timings(self):
        self.system.request = lambda *args: contextlib.nullcontext([b'data: {"stop":true}'])
        with self.assertRaises(core.ToggleError):
            self.execute()
        self.assertFalse(self.file.exists())


class BatchTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        import models
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.config = core.ClaudeConfig(self.root)
        self.system = Mock(llm_dir=self.root)
        self.previous = core.Settings(32768, True, "fast", "CUDA1")
        self.system.server_settings.side_effect = [self.previous, None]
        self.cancel = threading.Event()
        self.cards = [models.GPU("CUDA0", "Tesla P40", 24576, 23000),
                      models.GPU("CUDA1", "NVIDIA GeForce RTX 3090", 24576, 23000),
                      models.GPU("CUDA2", "RTX 4090", 24576, 23000)]
        self.enterContext(patch("models.devices", return_value=self.cards))
        self.enterContext(patch("models.installed", side_effect=lambda root, key: key in ("fast", "quality")))
        for key in ("fast", "quality"):
            path = models.model_path(self.root, key)
            path.parent.mkdir(exist_ok=True)
            path.touch()
        self.enterContext(patch("benchmark.isolated_server",
                                side_effect=lambda system, req, cancel: contextlib.nullcontext(req)))
        self.measured = []

        def measure(req, destination, report, cancel):
            self.measured.append(req)
            return dict(generation_tps=30 if req.split else 20,
                        first_text_ms=40 if req.devices == "CUDA1" else 80)

        self.measure = self.enterContext(patch("benchmark.measure", side_effect=measure))

    def execute(self):
        return benchmark.batch(self.config, self.system, self.root / "results.csv",
                               lambda _: None, self.cancel, lambda rows: None)

    def test_fastest_available(self):
        import models
        row = dict(model=models.MODELS["fast"]["label"], status="Complete", context=8192,
                   thinking_off=False, generation_tps=50, first_text_ms=20, gpu="RTX 3090")
        rows = [row, dict(row, gpu="3090 + P40", first_text_ms=10),
                dict(row, generation_tps=100, status="Failed"),
                dict(row, generation_tps=200, model=models.MODELS["coding"]["label"])]
        key, best = benchmark.fastest(rows, self.root, self.cards)
        self.assertEqual(key, "fast")
        self.assertEqual(best["gpu"], "3090 + P40")
        plan = models.plan(core.Settings(8192, False, key, best["gpu"]), self.cards, 1000)
        self.assertEqual(plan.devices, "CUDA1,CUDA0")
        self.assertEqual(benchmark.fastest(rows, self.root, self.cards[1:])[1], row)
        with self.assertRaises(core.ToggleError):
            benchmark.fastest(rows, self.root, [])

    def test_full_matrix_and_ranking(self):
        rows = self.execute()
        self.assertEqual(len(rows), 6)
        self.assertEqual([r["gpu"] for r in rows[:4]], ["3090 + P40"]*2 + ["RTX 3090"]*2)
        self.assertEqual([s.devices for s in self.measured[:3]], ["CUDA1", "CUDA0", "CUDA1,CUDA0"])
        self.assertTrue(all(s.context == 8192 for s in self.measured))
        self.assertEqual(json.loads((self.root / "rankings.json").read_text()), rows)
        self.system.ensure_server.assert_called_once_with(self.previous, unittest.mock.ANY)

    def test_missing_gpu_and_failed_load(self):
        self.cards.pop(0)
        self.measure.side_effect = [core.ToggleError("load"), dict(generation_tps=22, first_text_ms=15)]
        rows = self.execute()
        self.assertEqual(sum(r["status"].startswith("Skipped") for r in rows), 4)
        self.assertEqual(rows[0]["generation_tps"], 22)
        self.assertTrue(any("Failed" in r["status"] for r in rows))

    def test_cancel_restores(self):
        self.measure.side_effect = lambda *args: self.cancel.set()
        self.assertEqual(self.execute(), [])
        self.system.ensure_server.assert_called_once()
        self.assertFalse((self.root / "rankings.json").exists())

    def test_no_cards_leaves_server_alone(self):
        self.cards.clear()
        with self.assertRaises(core.ToggleError):
            self.execute()
        self.system.stop_server.assert_not_called()

    def test_low_memory_and_no_previous_server(self):
        self.system.server_settings.side_effect = [None]
        self.cards[0] = self.cards[0]._replace(free=500)
        rows = self.execute()
        self.assertEqual(sum("generation_tps" in row for row in rows), 2)
        self.system.ensure_server.assert_not_called()
        self.system.stop_server.assert_not_called()

class IsolationTests(unittest.TestCase):
    def test_isolated_server_port_and_cleanup(self):
        from unittest.mock import patch
        self.system = core.System()
        self.previous = core.Settings(8192, False, "fast", "CUDA0")
        self.cancel = threading.Event()
        child = Mock(pid=123)
        child.poll.return_value = None
        with patch("benchmark.subprocess.Popen", return_value=child) as launch, patch.object(
                core.System, "managed", return_value=(Mock(pid=123), self.previous)), patch.object(
                core.System, "server_status", return_value=("ready", self.previous.context)):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                with benchmark.isolated_server(self.system, self.previous, self.cancel) as server:
                    command = launch.call_args.args[0]
                    self.assertNotEqual(server.port, 8080)
                    self.assertEqual(command[command.index("--port")+1], str(server.port))
                    raise RuntimeError("interrupted")
        child.terminate.assert_called_once()
        child.wait.assert_called_once()
