"""Offline tests for model selection, llama.cpp and verified downloads."""
import hashlib
import io
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import core
import models
from models import GPU, MODELS, Settings, plan


class PlacementTests(unittest.TestCase):
    cards = [GPU("CUDA0", "Tesla P40", 24576, 24000),
             GPU("CUDA1", "NVIDIA GeForce RTX 3090", 24576, 23600)]

    def choose(self, preset, gpu="auto", context=0, cards=None):
        return plan(Settings(context, False, preset, gpu),
                    self.cards if cards is None else cards, MODELS[preset]["size"])

    def test_cuda_probe(self):
        result = Mock(returncode=0, stderr="", stdout="Available devices:\n"
                      "  CUDA0: Tesla P40 (24576 MiB, 24000 MiB free)\n"
                      "  CUDA1: NVIDIA GeForce RTX 3090 (24576 MiB, 23600 MiB free)\n")
        with patch("models.subprocess.run", return_value=result):
            self.assertEqual(models.devices("llama-server.exe"), self.cards)

    def test_placement(self):
        for key in ("fast", "reasoning", "coding", "balanced"):
            self.assertEqual(self.choose(key).devices, "CUDA1", key)
        self.assertEqual(self.choose("balanced").context, 16384)
        for key in ("quality", "maximum"):
            settings = self.choose(key)
            self.assertEqual(settings.devices, "CUDA1,CUDA0")
            self.assertEqual(settings.split, "22064,22464")
        self.assertEqual(self.choose("fast", "CUDA0").devices, "CUDA0")
        self.assertEqual(self.choose("fast", "all").devices, "CUDA1,CUDA0")

    def test_context_limits(self):
        cards = [self.cards[1]._replace(free=12900)]
        self.assertEqual(self.choose("fast", cards=cards).context, 32768)
        with self.assertRaises(ValueError):
            self.choose("fast", context=131072, cards=cards)
        with self.assertRaises(ValueError):
            self.choose("maximum", "CUDA0")
        with self.assertRaises(ValueError):
            self.choose("fast", cards=[])

    def test_generated_commands_are_recognized(self):
        system = core.System()
        for key in MODELS:
            request = Settings(32768, True, key, "CUDA1,CUDA0", "20000,18000")
            args = system.command(request)
            self.assertIn(MODELS[key]["filename"], args[args.index("-m")+1])
            self.assertIn("--api-key-file", args)
            proc = Mock(info={"exe": str(system.server_exe)})
            proc.cmdline.return_value = args
            probe = Mock(info={"exe": str(system.server_exe)})
            probe.cmdline.return_value = [args[0], "--list-devices"]
            with patch("core.psutil.process_iter", return_value=[proc, probe]):
                self.assertEqual(system.server_settings(), request)

    def test_sandbox_profile(self):
        with tempfile.TemporaryDirectory() as folder:
            config = core.ClaudeConfig(folder)
            for preset, model in MODELS.items():
                core.switch_to_local(config, core.DryRunSystem(), 0, False, lambda _: None, preset)
                profile = core.read_json(config.profile)
                self.assertIn(model["label"], profile["inferenceModels"][0]["labelOverride"])


class DownloadTests(unittest.TestCase):
    data = b"GGUF-small-test-file"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = temp.name
        self.path = models.model_path(self.root, "fast")
        self.path.parent.mkdir()
        self.part = self.path.with_suffix(".gguf.part")
        model = dict(MODELS["fast"], size=len(self.data),
                     sha256=hashlib.sha256(self.data).hexdigest())
        self.enterContext(patch.dict(MODELS, fast=model))
        self.cancel = threading.Event()

    def fetch(self, start=0, data=None):
        response = io.BytesIO(self.data[start:] if data is None else data)
        response.status = 206 if start else 200
        n = len(self.data)
        response.headers = {"Content-Range": f"bytes {start}-{n-1}/{n}"}
        with patch("models.urllib.request.urlopen", return_value=response) as opener:
            models.download(self.root, "fast", lambda _: None, self.cancel)
            if start:
                self.assertEqual(opener.call_args.args[0].get_header("Range"), f"bytes={start}-")

    def test_download_and_no_overwrite(self):
        self.fetch()
        self.assertEqual(self.path.read_bytes(), self.data)
        with self.assertRaises(FileExistsError):
            self.fetch()

    def test_interruption_and_resume(self):
        with self.assertRaises(IOError):
            self.fetch(data=self.data[:5])
        self.assertFalse(self.path.exists())
        self.fetch(5)
        self.assertEqual(self.path.read_bytes(), self.data)

    def test_corruption(self):
        with self.assertRaisesRegex(ValueError, "Checksum"):
            self.fetch(data=b"!" * len(self.data))
        self.assertFalse(self.path.exists())
        self.assertFalse(self.part.exists())

    def test_pause(self):
        self.cancel.set()
        self.fetch()
        self.assertTrue(self.part.exists())
        self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
