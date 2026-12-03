import base64
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from domain import InputError
from settings import DEFAULT_MODEL, SettingsStore, _protect_secret, _unprotect_secret


SECRET = "test-secret-not-real-12345"
KEY = "test-api-key-not-real-98765"


def fake_dpapi(data, decrypt):
    if decrypt:
        if not data.startswith(b"test-encryption:"):
            raise ValueError()
        return data[len(b"test-encryption:"):][::-1]
    return b"test-encryption:" + data[::-1]


def custom(**changes):
    result = {"id": "custom-main", "label": "测试模型", "provider": "openai_compatible",
              "model": "test-model-1", "base_url": "https://models.example.test/v1"}
    result.update(changes)
    return result


class SettingsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="zhihu-settings-test-")
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / ".local" / "settings.json"
        self.store = SettingsStore(self.path)
        self.dpapi = patch("settings._dpapi", side_effect=fake_dpapi)
        self.dpapi.start()
        self.addCleanup(self.dpapi.stop)
        self.env = patch.dict(os.environ, {"ZHIHU_ACCESS_SECRET": ""})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_default_config_is_read_only_and_returns_builtins(self):
        config = self.store.public_config()
        self.assertFalse(self.path.exists())
        self.assertEqual(config["default_model"], DEFAULT_MODEL)
        self.assertEqual(config["secret_source"], "none")
        self.assertFalse(config["saved_secret"])
        self.assertFalse(config["has_secret"])
        self.assertEqual([p["id"] for p in config["models"]],
                         ["zhida-thinking-1p5", "zhida-fast-1p5"])
        self.assertTrue(all(p["builtin"] for p in config["models"]))
        self.assertEqual(self.store.model_profile()["provider"], "zhihu")

    def test_secrets_persist_encrypted_and_public_response_is_redacted(self):
        self.store.update({"zhihu_secret": SECRET, "models": [custom(api_key=KEY)],
                           "default_model": "custom-main"})
        raw = self.path.read_text(encoding="utf-8")
        self.assertNotIn(SECRET, raw)
        self.assertNotIn(KEY, raw)
        self.assertIn("dpapi-v1:", raw)
        reopened = SettingsStore(self.path)
        self.assertEqual(reopened.zhihu_secret(), SECRET)
        self.assertEqual(reopened.model_profile()["api_key"], KEY)
        self.assertEqual(reopened.reveal("custom-main"), KEY)
        self.assertEqual(reopened.reveal("zhihu"), SECRET)
        public = reopened.public_config()
        self.assertTrue(public["has_secret"])
        self.assertTrue(public["saved_secret"])
        self.assertEqual(public["secret_source"], "saved")
        self.assertTrue(public["models"][-1]["has_api_key"])
        public_json = json.dumps(public)
        for sensitive in (SECRET, KEY, "dpapi-v1:", "api_key_encrypted", "zhihu_secret_encrypted"):
            self.assertNotIn(sensitive, public_json)
        self.assertNotIn("api_key", public["models"][-1])

    def test_saved_secret_wins_over_environment_and_clear_restores_environment(self):
        with patch.dict(os.environ, {"ZHIHU_ACCESS_SECRET": "environment-test-secret"}):
            self.assertEqual(self.store.public_config()["secret_source"], "environment")
            self.assertEqual(self.store.zhihu_secret(), "environment-test-secret")
            self.store.update({"zhihu_secret": SECRET})
            self.assertEqual(self.store.zhihu_secret(), SECRET)
            public = self.store.update({"clear_zhihu_secret": True})
            self.assertEqual(public["secret_source"], "environment")
            self.assertFalse(public["saved_secret"])
            self.assertEqual(self.store.zhihu_secret(), "environment-test-secret")
        self.assertEqual(self.store.zhihu_secret(), "")

    def test_blank_and_omitted_keys_retain_existing_encrypted_credentials(self):
        self.store.update({"zhihu_secret": SECRET, "models": [custom(api_key=KEY)]})
        original = json.loads(self.path.read_text(encoding="utf-8"))
        self.store.update({"zhihu_secret": "", "models": [custom(api_key="", label="改名", model="new-model")]})
        changed = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(changed["zhihu_secret_encrypted"], original["zhihu_secret_encrypted"])
        self.assertEqual(changed["models"][0]["api_key_encrypted"], original["models"][0]["api_key_encrypted"])
        self.store.update({"models": [custom()]})
        self.assertEqual(self.store.reveal("custom-main"), KEY)
        self.assertEqual(self.store.zhihu_secret(), SECRET)

    def test_explicit_clear_removes_keys(self):
        self.store.update({"zhihu_secret": SECRET, "models": [custom(api_key=KEY)]})
        config = self.store.update({"clear_zhihu_secret": True,
                                    "models": [custom(clear_api_key=True)]})
        self.assertFalse(config["has_secret"])
        self.assertFalse(config["models"][-1]["has_api_key"])
        self.assertEqual(self.store.reveal("custom-main"), "")

    def test_endpoint_change_needs_new_key_or_explicit_clear(self):
        self.store.update({"models": [custom(api_key=KEY)]})
        before = self.path.read_bytes()
        for changes in ({"base_url": "https://other.example.test/v1"},
                        {"base_url": "https://models.example.test/v2"},
                        {"provider": "zhihu"}):
            with self.subTest(changes=changes), self.assertRaises(InputError):
                self.store.update({"models": [custom(**changes)]})
            self.assertEqual(self.path.read_bytes(), before)
        self.store.update({"models": [custom(base_url="https://other.example.test/v1", api_key="new-test-key")]})
        self.assertEqual(self.store.reveal("custom-main"), "new-test-key")
        self.store.update({"models": [custom(base_url="https://third.example.test/v1", clear_api_key=True)]})
        self.assertEqual(self.store.reveal("custom-main"), "")

    def test_endpoint_normalization_preserves_key_and_profile_copy_is_independent(self):
        self.store.update({"models": [custom(base_url="https://MODELS.example.test/v1/", api_key=KEY)]})
        self.store.update({"models": [custom()]})
        profile = self.store.model_profile("custom-main")
        profile["api_key"] = "changed-locally"
        profile["base_url"] = "https://changed.example.test"
        self.assertEqual(self.store.reveal("custom-main"), KEY)
        self.assertEqual(self.store.model_profile("custom-main")["base_url"], custom()["base_url"])

    def test_unicode_endpoint_is_persisted_canonically_and_retains_key(self):
        config = self.store.update({"models": [custom(
            base_url="https://例子.测试:8443/模型/v1/", api_key=KEY)]})
        canonical = "https://xn--fsqu00a.xn--0zwm56d:8443/%E6%A8%A1%E5%9E%8B/v1"
        self.assertEqual(config["models"][-1]["base_url"], canonical)
        reopened = SettingsStore(self.path)
        self.assertEqual(reopened.model_profile("custom-main")["base_url"], canonical)
        reopened.update({"models": [custom(base_url=canonical)]})
        self.assertEqual(reopened.reveal("custom-main"), KEY)

    def test_custom_zhihu_models_and_default_removal(self):
        self.store.update({"models": [custom(provider="zhihu", base_url="", model="future-zhida")],
                           "default_model": "custom-main"})
        self.assertEqual(self.store.model_profile()["model"], "future-zhida")
        self.assertEqual(self.store.model_profile()["api_key"], "")
        self.assertEqual(self.store.update({"models": []})["default_model"], DEFAULT_MODEL)
        for unknown in ("missing", "", {}, []):
            with self.subTest(unknown=unknown), self.assertRaises(InputError):
                self.store.model_profile(unknown)
        for unknown in (None, "missing", "", {}, []):
            with self.subTest(unknown=unknown), self.assertRaises(InputError):
                self.store.reveal(unknown)

    def test_readonly_public_model_fields_can_be_posted_back(self):
        config = self.store.update({"models": [custom(api_key=KEY)]})
        self.store.update({"models": [config["models"][-1]]})
        self.assertEqual(self.store.reveal("custom-main"), KEY)

    def test_base_url_boundaries(self):
        accepted = ("https://api.example.test/v1", "http://localhost:1234/v1",
                    "http://127.0.0.1:8080/v1", "http://[::1]:1234/v1")
        for value in accepted:
            with self.subTest(value=value):
                self.store.update({"models": [custom(base_url=value)]})
        rejected = ("http://example.test/v1", "http://localhost.example.test/v1",
                    "http://127.0.0.2/v1", "https://user:password@example.test/v1",
                    "https://@example.test", "https://example.test?", "https://example.test#",
                    "https://example.test?key=SECRET", "https://example.test/#fragment",
                    "https://example.test:invalid/v1", "https://example.test:70000/v1",
                    "https://example.test:0/v1", "https://example.test:/v1", "https://",
                    "https://exam\nple.test/v1", "https://example.test\\@other.test/v1",
                    "file:///secret", "https://bad%2ehost.test", None, [])
        before = self.path.read_bytes()
        for value in rejected:
            with self.subTest(value=value), self.assertRaises(InputError):
                self.store.update({"models": [custom(base_url=value)]})
            self.assertEqual(self.path.read_bytes(), before)

    def test_invalid_inputs_are_safe_and_never_echo_secrets(self):
        self.store.update({"zhihu_secret": SECRET})
        before = self.path.read_bytes()
        bad_payloads = (None, [], {"unknown": SECRET}, {"zhihu_secret": 123},
                        {"zhihu_secret": SECRET + "\nnot-allowed"},
                        {"zhihu_secret": SECRET, "clear_zhihu_secret": True},
                        {"clear_zhihu_secret": "yes"}, {"models": {}},
                        {"default_model": SECRET}, {"models": [custom(id="zhihu")]},
                        {"models": [custom(id=DEFAULT_MODEL)]}, {"models": [custom(id="../../file")]},
                        {"models": [custom(id="a" * 81)]}, {"models": [custom(label="a" * 81)]},
                        {"models": [custom(model="a" * 201)]}, {"models": [custom(model="bad model")]},
                        {"models": [custom(model="bad\u200bmodel")]}, {"models": [custom(label="bad\x80label")]},
                        {"models": [custom(provider=[])]}, {"models": [custom(), custom()]},
                        {"models": [custom(api_key=KEY, clear_api_key=True)]},
                        {"models": [custom(provider="zhihu", api_key=KEY)]},
                        {"models": [custom(api_key=KEY + "\ninvalid")]},
                        {"models": [custom(id=f"m{i}") for i in range(21)]})
        for payload in bad_payloads:
            with self.subTest(payload_type=type(payload).__name__):
                with self.assertRaises(InputError) as caught:
                    self.store.update(payload)
                self.assertNotIn(SECRET, str(caught.exception))
                self.assertNotIn(KEY, str(caught.exception))
                self.assertEqual(self.path.read_bytes(), before)

    def test_bad_file_is_not_silently_reset_or_overwritten(self):
        self.path.parent.mkdir(parents=True)
        for data in (b"not json", b"[]", b'{"version":1,"version":1}',
                     json.dumps({"version": 1, "zhihu_secret_encrypted": "plaintext",
                                 "models": [], "default_model": DEFAULT_MODEL}).encode(),
                     json.dumps({"version": 1, "zhihu_secret_encrypted": "dpapi-v1:" + base64.b64encode(b"not-ciphertext").decode(),
                                 "models": [], "default_model": DEFAULT_MODEL}).encode()):
            self.path.write_bytes(data)
            for action in (self.store.public_config, lambda: self.store.update({"zhihu_secret": SECRET})):
                with self.assertRaises(InputError):
                    action()
                self.assertEqual(self.path.read_bytes(), data)

    def test_atomic_write_failure_retains_existing_file_and_cleans_temporary_file(self):
        self.store.update({"zhihu_secret": SECRET})
        before = self.path.read_bytes()
        with patch("settings.os.replace", side_effect=OSError("fake write failure")):
            with self.assertRaises(InputError):
                self.store.update({"clear_zhihu_secret": True})
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_multiple_instances_do_not_lose_independent_updates(self):
        errors = []
        barrier = threading.Barrier(2)

        def change(payload):
            try:
                barrier.wait(timeout=5)
                SettingsStore(self.path).update(payload)
            except Exception as exc:
                errors.append(type(exc).__name__)

        workers = [threading.Thread(target=change, args=(payload,)) for payload in
                   ({"zhihu_secret": SECRET}, {"models": [custom(api_key=KEY)]})]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=5)
            self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(self.store.zhihu_secret(), SECRET)
        self.assertEqual(self.store.reveal("custom-main"), KEY)

    def test_non_windows_rejects_secret_storage_but_accepts_nonsecret_profiles(self):
        self.dpapi.stop()
        with patch("settings.os.name", "posix"):
            self.store.update({"models": [custom()]})
            before = self.path.read_bytes()
            for payload in ({"zhihu_secret": SECRET}, {"models": [custom(api_key=KEY)]}):
                with self.assertRaisesRegex(InputError, "不支持 Windows DPAPI"):
                    self.store.update(payload)
                self.assertEqual(self.path.read_bytes(), before)


@unittest.skipUnless(os.name == "nt", "Windows DPAPI integration")
class WindowsDPAPITests(unittest.TestCase):
    def test_real_dpapi_roundtrip_and_saved_reopen(self):
        ciphertext = _protect_secret(SECRET)
        self.assertNotIn(SECRET, ciphertext)
        self.assertNotIn(SECRET.encode(), base64.b64decode(ciphertext.split(":", 1)[1]))
        self.assertEqual(_unprotect_secret(ciphertext), SECRET)
        with tempfile.TemporaryDirectory(prefix="zhihu-dpapi-test-") as directory:
            path = Path(directory) / "settings.json"
            SettingsStore(path).update({"zhihu_secret": SECRET, "models": [custom(api_key=KEY)]})
            self.assertEqual(SettingsStore(path).zhihu_secret(), SECRET)
            self.assertEqual(SettingsStore(path).reveal("custom-main"), KEY)
            self.assertNotIn(KEY, path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
