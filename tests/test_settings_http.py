"""Settings routes and credential routing, without network or real user settings."""
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import app
from domain import InputError
from settings import SettingsStore
from zhihu import ZhihuError


class SettingsHandlerTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "settings.json"
        self.store = SettingsStore(self.path)
        self.patch_store = patch.object(app, "SETTINGS", self.store)
        self.patch_store.start()
        self.addCleanup(self.patch_store.stop)
        self.patch_env = patch.dict(os.environ, {"ZHIHU_ACCESS_SECRET": ""})
        self.patch_env.start()
        self.addCleanup(self.patch_env.stop)

    def handler(self, path, payload=None):
        handler = object.__new__(app.Handler)
        handler.path = path
        handler.server = SimpleNamespace(server_port=8765)
        body = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
        handler.headers = {"Host": "127.0.0.1:8765", "Origin": "http://127.0.0.1:8765",
                           "Content-Type": "application/json", "Content-Length": str(len(body))}
        handler.rfile = io.BytesIO(body)
        handler.connection = Mock()
        handler._send = Mock()
        return handler

    def call(self, path, payload=None, method="POST"):
        handler = self.handler(path, payload)
        getattr(handler, "do_" + method)()
        args = handler._send.call_args.args
        return args[0], args[1] if len(args) > 1 else 200

    def custom(self, **changes):
        profile = {"id": "custom-one", "label": "自定义测试", "provider": "openai_compatible",
                   "model": "org/model-test", "base_url": "http://127.0.0.1:9999/v1"}
        profile.update(changes)
        return profile

    @unittest.skipUnless(os.name == "nt", "DPAPI requires Windows")
    def test_save_refresh_restart_reveal_clear_and_no_public_secret(self):
        secret = "test-only-zhihu-secret"
        result, status = self.call("/api/settings", {"zhihu_secret": secret})
        self.assertEqual(status, 200)
        self.assertTrue(result["has_secret"])
        self.assertEqual(result["secret_source"], "saved")
        self.assertNotIn(secret, json.dumps(result))
        self.assertNotIn(secret, self.path.read_text("utf-8"))
        # The new instance represents restarting the application with the same file.
        with patch.object(app, "SETTINGS", SettingsStore(self.path)):
            result, status = self.call("/api/config", method="GET")
            self.assertTrue(result["saved_secret"])
            self.assertNotIn(secret, json.dumps(result))
            result, status = self.call("/api/secret/reveal", {"target": "zhihu"})
            self.assertEqual((result, status), ({"secret": secret}, 200))
            with patch("app.ZhihuClient") as client:
                client.return_value.quotas.return_value = []
                result, status = self.call("/api/connect")
                self.assertEqual(status, 200)
                client.assert_called_once_with(secret)
            result, status = self.call("/api/settings", {"clear_zhihu_secret": True})
            self.assertFalse(result["has_secret"])

    def test_settings_and_reveal_reject_cross_origin_and_non_json(self):
        for path in ("/api/settings", "/api/secret/reveal"):
            for field, value, status in (("Origin", "https://elsewhere.example", 403),
                                         ("Host", "elsewhere.example", 403),
                                         ("Content-Type", "text/plain", 415)):
                handler = self.handler(path, {"target": "zhihu", "zhihu_secret": "test-only"})
                handler.headers[field] = value
                with patch.object(self.store, "update") as update, patch.object(self.store, "reveal") as reveal:
                    handler.do_POST()
                    self.assertEqual(handler._send.call_args.args[1], status)
                    update.assert_not_called()
                    reveal.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "DPAPI requires Windows")
    def test_connect_only_saves_explicit_input_after_successful_authentication(self):
        secret = "test-only-verify-and-save"
        payload = {"secret": secret, "save_secret": True}
        with patch("app.ZhihuClient") as client:
            client.return_value.quotas.side_effect = ZhihuError("鉴权失败")
            self.assertEqual(self.call("/api/connect", payload)[1], 502)
            self.assertFalse(self.path.exists())
            client.return_value.quotas.side_effect = None
            client.return_value.quotas.return_value = []
            with patch.object(self.store, "update", side_effect=InputError("写入失败")):
                result, status = self.call("/api/connect", payload)
                self.assertEqual(status, 200)
                self.assertTrue(result["connected"])
                self.assertEqual(result["save_error"], "写入失败")
                self.assertNotIn("saved_config", result)
            self.assertFalse(self.path.exists())
            result, status = self.call("/api/connect", payload)
        self.assertEqual(status, 200)
        self.assertTrue(result["saved_config"]["saved_secret"])
        self.assertNotIn(secret, json.dumps(result))
        self.assertNotIn(secret, self.path.read_text("utf-8"))
        self.assertEqual(SettingsStore(self.path).zhihu_secret(), secret)

    def test_reveal_is_post_only_and_requires_valid_target(self):
        self.assertEqual(self.call("/api/secret/reveal", method="GET")[1], 404)
        for target in (None, "missing", [], {}):
            self.assertEqual(self.call("/api/secret/reveal", {"target": target})[1], 400)

    def test_custom_default_model_uses_saved_endpoint_and_can_run_without_zhihu(self):
        alternate = self.custom(id="custom-two", label="另一个模型", model="org/second",
                                base_url="http://127.0.0.1:9998/v1")
        self.store.update({"models": [self.custom(), alternate], "default_model": "custom-one"})
        with patch("app.OpenAICompatibleClient") as model, patch("app.ZhihuClient") as zhihu, patch("app.analyze") as analyze:
            analyze.return_value = {"model": "org/model-test", "claims": []}
            result, status = self.call("/api/analyze", {"research": False,
                                      "base_url": "https://not-used.example/v1", "api_key": "not-used"})
            self.assertEqual(status, 200)
            model.assert_called_once_with("http://127.0.0.1:9999/v1", "")
            zhihu.assert_not_called()
            self.assertIsNone(analyze.call_args.args[1])
            self.assertEqual(analyze.call_args.kwargs["model_name"], "org/model-test")
            self.assertIs(analyze.call_args.kwargs["model_client"], model.return_value)
            self.assertEqual(result["report"]["analysis_model"]["id"], "custom-one")
            self.assertNotIn("base_url", result["report"]["analysis_model"])

            model.reset_mock()
            result, status = self.call("/api/analyze", {"research": False, "model": "custom-two"})
            self.assertEqual(status, 200)
            model.assert_called_once_with("http://127.0.0.1:9998/v1", "")
            self.assertEqual(analyze.call_args.kwargs["model_name"], "org/second")
            self.assertEqual(result["report"]["analysis_model"]["id"], "custom-two")
            self.assertEqual(self.store.public_config()["default_model"], "custom-one")

    @unittest.skipUnless(os.name == "nt", "DPAPI requires Windows")
    def test_custom_key_and_zhihu_key_never_mix(self):
        self.store.update({"zhihu_secret": "test-zhihu-key", "models": [self.custom(api_key="test-model-key")]})
        with patch("app.OpenAICompatibleClient") as model, patch("app.ZhihuClient") as zhihu, patch("app.analyze") as analyze:
            analyze.return_value = {"model": "org/model-test"}
            result, status = self.call("/api/analyze", {"model": "custom-one", "research": True})
            self.assertEqual(status, 200)
            model.assert_called_once_with("http://127.0.0.1:9999/v1", "test-model-key")
            zhihu.assert_called_once_with("test-zhihu-key")
            self.assertIs(analyze.call_args.args[1], zhihu.return_value)
            self.assertNotIn("test-model-key", json.dumps(result))
            self.assertNotIn("test-zhihu-key", json.dumps(result))

    def test_custom_zhihu_model_uses_saved_profile_name_and_request_override(self):
        self.store.update({"models": [self.custom(provider="zhihu", model="zhida-new-version")]})
        with patch("app.OpenAICompatibleClient") as custom, patch("app.ZhihuClient") as zhihu, patch("app.analyze") as analyze:
            analyze.return_value = {"model": "zhida-new-version"}
            result, status = self.call("/api/analyze", {"model": "custom-one", "secret": "test-request-key"})
            self.assertEqual(status, 200)
            custom.assert_not_called()
            zhihu.assert_called_once_with("test-request-key")
            self.assertEqual(analyze.call_args.kwargs["model_name"], "zhida-new-version")
            self.assertNotIn("secret", analyze.call_args.args[0])

    def test_invalid_profile_or_research_fails_before_any_client(self):
        for payload in ({"model": "unregistered"}, {"model": []}, {"research": "false"}):
            with patch("app.OpenAICompatibleClient") as model, patch("app.ZhihuClient") as zhihu:
                self.assertEqual(self.call("/api/analyze", payload)[1], 400)
                model.assert_not_called()
                zhihu.assert_not_called()

    def test_custom_research_requires_zhihu_before_model_call(self):
        self.store.update({"models": [self.custom()]})
        with patch("app.OpenAICompatibleClient") as model:
            result, status = self.call("/api/analyze", {"model": "custom-one", "research": True})
            self.assertEqual(status, 400)
            self.assertIn("Access Secret", result["error"])
            model.assert_not_called()

    def test_invalid_file_is_not_overwritten_or_echoed(self):
        contents = "invalid test-only-secret"
        self.path.write_text(contents, encoding="utf-8")
        for method, path in (("GET", "/api/config"), ("POST", "/api/settings")):
            result, status = self.call(path, {}, method)
            self.assertEqual(status, 400)
            self.assertNotIn("test-only-secret", json.dumps(result))
            self.assertEqual(self.path.read_text("utf-8"), contents)


if __name__ == "__main__":
    unittest.main()
