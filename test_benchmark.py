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
