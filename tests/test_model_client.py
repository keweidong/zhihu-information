"""Custom model protocol checks with no real credentials or network calls."""

import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from model_client import OpenAICompatibleClient, validate_base_url, urlopen
from zhihu import MAX_RESPONSE_BYTES, ZhihuError, _NoRedirect


KEY = "fake-provider-key-never-real"
MESSAGES = [{"role": "system", "content": "请返回 JSON 对象"},
            {"role": "user", "content": "待分析材料"}]


def completion(content='{"claims": []}', **overrides):
    return {"choices": [{"message": {"role": "assistant", "content": content,
                                     "reasoning_content": "not output"},
                         "finish_reason": "stop", **overrides}]}


def response(value):
    return io.BytesIO(json.dumps(value, ensure_ascii=False).encode("utf-8"))


class ModelClientTests(unittest.TestCase):
    @patch("model_client.urlopen")
    def test_custom_endpoint_own_key_and_minimal_chat_body(self, opening):
        opening.return_value = response(completion())
        client = OpenAICompatibleClient("https://models.example.org/custom/v1/", KEY)
        self.assertEqual(client.complete_json(MESSAGES, "vendor/model-v3:latest"), {"claims": []})
        request = opening.call_args.args[0]
        self.assertEqual(request.full_url, "https://models.example.org/custom/v1/chat/completions")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(json.loads(request.data), {
            "model": "vendor/model-v3:latest", "messages": MESSAGES, "stream": False})
        self.assertEqual(request.get_header("Authorization"), "Bearer " + KEY)
        self.assertIsNone(request.get_header("X-request-timestamp"))
        self.assertNotIn(KEY, request.full_url)
        self.assertNotIn(KEY, request.data.decode("utf-8"))
        self.assertEqual(opening.call_args.kwargs, {"timeout": 90})

    @patch("model_client.urlopen")
    def test_local_service_can_omit_authorization(self, opening):
        for base in ("http://127.0.0.1:11434/v1", "http://localhost:1234/v1", "http://[::1]:1234/v1"):
            with self.subTest(base=base):
                opening.return_value = response(completion())
                OpenAICompatibleClient(base).complete_json(MESSAGES, "local-model")
                self.assertEqual(opening.call_args.args[0].full_url, base + "/chat/completions")
                self.assertIsNone(opening.call_args.args[0].get_header("Authorization"))

    @patch("model_client.urlopen")
    def test_invalid_endpoints_never_make_requests(self, opening):
        invalid = [None, [], "", " models.example.org", "models.example.org/v1",
                   "ftp://models.example.org/v1", "http://models.example.org/v1",
                   "http://localhost.attacker.example/v1", "http://192.168.1.8/v1",
                   "http://127.0.0.2/v1", "http://127.1.2.3/v1", "http://localhost./v1",
                   "https://user:password@models.example.org/v1",
                   "https://models.example.org/v1?key=hidden", "https://models.example.org/v1#part",
                   "https://models.example.org/v1?", "https://models.example.org/v1#",
                   "https://models.example.org:abc/v1", "https://models.example.org:70000/v1",
                   "https://models.example.org:0/v1", "https://models.example.org:/v1",
                   "https://models.example.org\n/v1", "https://models.example.org\\attacker/v1",
                   "https://[broken-ip/v1", "https:///v1", "https://.example.org/v1"]
        for base in invalid:
            with self.subTest(base=base), self.assertRaises(ZhihuError):
                OpenAICompatibleClient(base, KEY)
        opening.assert_not_called()

    def test_endpoint_preserves_user_api_path(self):
        self.assertEqual(validate_base_url("https://models.example.org/openai/v1///"),
                         "https://models.example.org/openai/v1")
        self.assertEqual(validate_base_url("https://models.example.org"), "https://models.example.org")

    def test_unicode_hosts_paths_and_explicit_ports_are_normalized(self):
        self.assertEqual(validate_base_url("HTTPS://BÜCHER.Example:443/模型/v1///"),
                         "https://xn--bcher-kva.example:443/%E6%A8%A1%E5%9E%8B/v1")
        self.assertEqual(validate_base_url("https://MODELS.example.org/v1/%E4%B8%AD/%2F/a:b@c;d=1+2"),
                         "https://models.example.org/v1/%E4%B8%AD/%2F/a:b@c;d=1+2")
        self.assertEqual(validate_base_url("https://[2001:DB8::1]:8443/模型/"),
                         "https://[2001:db8::1]:8443/%E6%A8%A1%E5%9E%8B")
        self.assertEqual(validate_base_url("http://LOCALHOST:1234/v1/"),
                         "http://localhost:1234/v1")

    @patch("model_client.urlopen")
    def test_unicode_base_url_produces_ascii_request_target(self, opening):
        opening.return_value = response(completion())
        client = OpenAICompatibleClient("https://BÜCHER.Example:8443/模型/v1/", KEY)
        client.complete_json(MESSAGES, "model")
        request = opening.call_args.args[0]
        self.assertEqual(request.full_url,
                         "https://xn--bcher-kva.example:8443/%E6%A8%A1%E5%9E%8B/v1/chat/completions")
        self.assertTrue(request.full_url.isascii())

    @patch("model_client.urlopen")
    def test_invalid_keys_models_and_messages_stop_before_request(self, opening):
        for key in (None, [], "bad\r\nheader", "中文", "x" * 8193):
            with self.subTest(key=type(key)), self.assertRaises(ZhihuError):
                OpenAICompatibleClient("https://models.example.org/v1", key)
        client = OpenAICompatibleClient("https://models.example.org/v1", KEY)
        for model in (None, [], "", "model name", "model\nname", "x" * 201, "model\u200b"):
            with self.subTest(model=model), self.assertRaises(ZhihuError):
                client.complete_json(MESSAGES, model)
        for messages in (None, [], [{}], [{"role": "tool", "content": "{}"}],
                         [{"role": "user", "content": {}}]):
            with self.subTest(messages=messages), self.assertRaises(ZhihuError):
                client.complete_json(messages, "model")
        opening.assert_not_called()

    @patch("model_client.urlopen")
    def test_only_strict_object_or_single_json_fence_is_accepted(self, opening):
        client = OpenAICompatibleClient("https://models.example.org/v1", KEY)
        for content in ('{"score":80}', ' \n```json\n{"score":80}\n``` ',
                        '<think>thinking</think>\nResult:\n```JSON\n{"score":80}\n```'):
            opening.return_value = response(completion(content))
            self.assertEqual(client.complete_json(MESSAGES, "model"), {"score": 80})
        invalid = ['[]', '{"score": NaN}', '{"score":Infinity}', '{"score":1,"score":2}',
                   'Here is JSON: {}', '{} trailing', 'Result:\n```\n{}\n```',
                   '```json\n{}\n```\n```json\n{}\n```', '__import__("os").system("unsafe")']
        for content in invalid:
            with self.subTest(content=content):
                opening.return_value = response(completion(content))
                with self.assertRaises(ZhihuError):
                    client.complete_json(MESSAGES, "model")

    @patch("model_client.urlopen")
    def test_schema_and_incomplete_results_do_not_echo_server_body(self, opening):
        client = OpenAICompatibleClient("https://models.example.org/v1", KEY)
        for value in ({}, {"error": {"message": KEY}}, {"choices": []}, {"choices": [None]},
                      {"choices": [{}]}, completion(None), completion('{}', finish_reason="length"),
                      completion('{}', finish_reason="tool_calls")):
            with self.subTest(value=value):
                opening.return_value = response(value)
                with self.assertRaises(ZhihuError) as caught:
                    client.complete_json(MESSAGES, "model")
                self.assertNotIn(KEY, str(caught.exception))

    @patch("model_client.urlopen")
    def test_invalid_json_utf8_and_oversized_response_are_bounded(self, opening):
        client = OpenAICompatibleClient("https://models.example.org/v1", KEY)
        for payload in (b"<html>" + KEY.encode(), b"\xff", b"[]", b'{"result":NaN}',
                        b'{"choices":[],"choices":[]}', b"x" * (MAX_RESPONSE_BYTES + 1)):
            with self.subTest(length=len(payload)):
                opening.return_value = io.BytesIO(payload)
                with self.assertRaises(ZhihuError) as caught:
                    client.complete_json(MESSAGES, "model")
                self.assertNotIn(KEY, str(caught.exception))

    @patch("model_client.urlopen")
    def test_http_redirect_and_network_errors_are_sanitized(self, opening):
        client = OpenAICompatibleClient("https://models.example.org/v1", KEY)
        failures = [HTTPError("https://models.example.org/" + KEY, code, KEY,
                              {"Location": "https://other.example.org"}, io.BytesIO(KEY.encode()))
                    for code in (301, 302, 307, 308, 400, 401, 403, 404, 422, 429, 500)]
        failures.extend([URLError(KEY), TimeoutError(KEY), OSError(KEY)])
        for failure in failures:
            with self.subTest(kind=type(failure).__name__):
                opening.side_effect = failure
                with self.assertRaises(ZhihuError) as caught:
                    client.complete_json(MESSAGES, "model")
                self.assertNotIn(KEY, str(caught.exception))
                self.assertIsNone(caught.exception.__cause__)

    def test_custom_opener_has_redirects_disabled(self):
        handler = next(handler for handler in urlopen.__self__.handlers
                       if isinstance(handler, _NoRedirect))
        self.assertIsNone(handler.redirect_request(
            None, None, 302, "found", {}, "https://other.example.org"))


if __name__ == "__main__":
    unittest.main()
