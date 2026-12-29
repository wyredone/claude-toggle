"""Tests that use a temporary folder and a fake system. Run: python test_core.py"""
import json
import re
import tempfile
import unittest
from unittest.mock import Mock, patch
from pathlib import Path

import core


class FakeSystem:
    def __init__(self, fail=None):
        self.calls, self.fail = [], fail

    def _call(self, name):
        self.calls.append(name)
        if self.fail == name:
            raise core.ToggleError(name + " failed")

    def preflight_claude(self):
        self._call("preflight")

    def desktop_running(self):
        return True

    def server_settings(self):
        return None

    def credential(self, config):
        return "__sealed__:v1:test-key"

    def ensure_server(self, request, report):
        self._call("server")
        return request

    def stop_claude(self):
        self._call("stop_claude")

    def start_claude(self):
        self._call("start_claude")

    def stop_server(self):
        self._call("stop_server")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


class ToggleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config = core.ClaudeConfig(self.temp.name)
        self.say = lambda text: None

    def test_empty_folder_means_claude(self):
        self.assertEqual(self.config.mode(), "claude")

    def test_round_trip(self):
        core.switch_to_local(self.config, FakeSystem(), 262144, False, self.say)
        self.assertEqual(self.config.mode(), "local")
        self.assertEqual(load(self.config.desktop)["deploymentMode"], "3p")
        profile = load(self.config.profile)
        self.assertEqual(profile["inferenceGatewayApiKey"], "__sealed__:v1:test-key")
        self.assertEqual(profile["inferenceGatewayBaseUrl"], "http://127.0.0.1:8080")
        core.switch_to_claude(self.config, FakeSystem(), True, self.say)
        self.assertEqual(self.config.mode(), "claude")
        self.assertEqual(load(self.config.desktop)["deploymentMode"], "1p")

    def test_other_settings_survive_and_no_duplicates(self):
        other = "11111111-2222-3333-4444-555555555555"
        self.config.meta.parent.mkdir(parents=True)
        self.config.desktop.write_text('{"preferences": {"a": 1}}', encoding="utf-8")
        self.config.meta.write_text(json.dumps(
            {"appliedId": other, "entries": [{"id": other, "name": "Mine"}]}), encoding="utf-8")
        for _ in range(2):
            self.config.use_local("__sealed__:v1:k")
        self.config.use_claude()
        self.assertEqual(load(self.config.desktop)["preferences"], {"a": 1})
        ids = [e["id"] for e in load(self.config.meta)["entries"]]
        self.assertEqual(ids, [other, core.PROFILE_ID])

    def test_damaged_file_is_not_overwritten(self):
        self.config.desktop.write_text("{broken", encoding="utf-8")
        with self.assertRaises(core.ToggleError):
            self.config.use_local("__sealed__:v1:k")
        self.assertEqual(self.config.desktop.read_text(encoding="utf-8"), "{broken")
        self.assertFalse(self.config.profile.exists())

    def test_server_failure_leaves_claude_alone(self):
        system = FakeSystem(fail="server")
        with self.assertRaises(core.ToggleError):
            core.switch_to_local(self.config, system, 262144, False, self.say)
        self.assertNotIn("stop_claude", system.calls)
        self.assertFalse(self.config.desktop.exists())

    def test_invalid_config_prevents_shutdown(self):
        self.config.desktop.write_text("{broken", encoding="utf-8")
        system = FakeSystem()
        with self.assertRaises(core.ToggleError):
            core.switch_to_claude(self.config, system, True, self.say)
        self.assertNotIn("stop_claude", system.calls)
        self.assertNotIn("stop_server", system.calls)

    def test_partial_write_restores_all_files(self):
        core.write_json(self.config.desktop, {"deploymentMode": "1p"})
        core.write_json(self.config.meta, {"entries": [], "appliedId": "prior"})
        original = self.config.meta.read_bytes()
        write = core.write_json

        def fail_last(path, data):
            if path == self.config.desktop:
                raise PermissionError("locked")
            write(path, data)

        with patch.object(core, "write_json", fail_last), self.assertRaises(PermissionError):
            core.switch_to_local(self.config, FakeSystem(), 262144, False, self.say)
        self.assertEqual(self.config.meta.read_bytes(), original)
        self.assertFalse(self.config.profile.exists())
        self.assertEqual(self.config.mode(), "claude")

    def test_launch_failure_restores_server_and_reopens(self):
        system = FakeSystem()
        system.desktop_running = Mock(side_effect=[True, False])
        system.start_claude = Mock(side_effect=[core.ToggleError("launch"), None])
        system.server_settings = Mock(side_effect=[core.Settings(131072, True), core.Settings(262144, False)])
        system.ensure_server = Mock(side_effect=lambda settings, report: settings)
        with self.assertRaisesRegex(core.ToggleError, "launch"):
            core.switch_to_local(self.config, system, 262144, False, self.say)
        system.ensure_server.assert_called_with(core.Settings(131072, True), self.say)
        self.assertEqual(system.start_claude.call_count, 2)
        self.assertFalse(self.config.desktop.exists())

    def test_cloud_stop_failure_restores_local(self):
        self.config.use_local("__sealed__:v1:dummy")
        with self.assertRaises(core.ToggleError):
            core.switch_to_claude(self.config, FakeSystem("stop_server"), True, self.say)
        self.assertEqual(self.config.mode(), "local")

    def test_block_unsealed_and_redact_legacy_backup(self):
        with self.assertRaises(core.ToggleError):
            self.config.use_local("dummy")
        core.write_json(self.config.profile, {"inferenceGatewayApiKey": "dummy"})
        with self.assertRaises(core.ToggleError):
            core.System().credential(self.config)
        core.write_json(self.config.profile, {})
        self.assertNotIn("dummy", self.config.profile.with_suffix(".json.toggle-bak").read_text())

    def test_unknown_deployment_stops_before_shutdown(self):
        core.write_json(self.config.desktop, {"deploymentMode": "new"})
        system = FakeSystem()
        with self.assertRaises(core.ToggleError):
            core.switch_to_claude(self.config, system, True, self.say)
        self.assertEqual(system.calls, ["preflight"])

    def test_wrong_peer_gets_no_request(self):
        with patch("core.http.client.HTTPConnection") as connection, patch(
                "core.psutil.net_connections", return_value=[]):
            with self.assertRaises(core.ToggleError):
                core.System()._get("/props", Mock(), "dummy")
            connection.return_value.request.assert_not_called()

    def test_context_mismatch_fails(self):
        system = core.System()
        system.managed = Mock(return_value=(Mock(), (262144, False)))
        system.api_key = Mock(return_value="dummy")
        system._get = Mock(side_effect=[{"status": "ok"},
                           {"default_generation_settings": {"n_ctx": 131072}}])
        with self.assertRaises(core.ToggleError):
            system.server_status()

    def test_lock_blocks_second_launcher(self):
        with core.switch_lock(self.config), self.assertRaises(core.ToggleError):
            with core.switch_lock(self.config):
                self.fail("lock acquired twice")

    def test_ids_match_what_the_app_accepts(self):
        self.assertRegex(core.PROFILE_ID, re.compile(r"^[a-f0-9-]{36}$"))
        self.assertIn("claude", core.MODEL_ALIAS)


if __name__ == "__main__":
    unittest.main(verbosity=2)
