import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

from zhihu import MAX_RESPONSE_BYTES, ZhihuClient, ZhihuError, _NoRedirect


SECRET = "test-secret-never-real"


def response(value):
    return io.BytesIO(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def item(**overrides):
    # Field names match the public global_search API and Skill examples.
    value = {
        "Title": "人工智能发展趋势", "ContentType": "article", "ContentID": "123456",
        "ContentText": "研究中的 <em>摘要</em>", "Url": "https://example.com/article",
        "CommentCount": 12, "VoteUpCount": 56, "AuthorName": "作者",
        "EditTime": 1753632000,
    }
    value.update(overrides)
    return value


def envelope(items=None):
    return {"Code": 0, "Message": "success", "Data": {
        "HasMore": False, "Items": [item()] if items is None else items}}


def completion(content, **choice_overrides):
    choice = {"message": {"role": "assistant", "content": content,
                           "reasoning_content": "Do not parse reasoning as output"},
              "finish_reason": "stop"}
    choice.update(choice_overrides)
    return {"choices": [choice]}


class ZhihuClientTests(unittest.TestCase):
    def setUp(self):
        self.client = ZhihuClient(SECRET)

    @patch("zhihu.urlopen")
    def test_quota_check_uses_only_free_endpoint_and_keeps_unknown_counts(self, opening):
        opening.return_value = response({"Code": 0, "Data": [
            {"APIID": "zhihu_search", "APIName": "知乎搜索", "TotalQuota": 500,
             "TotalUsed": 12, "RemainingQuota": 488},
            {"APIID": "global_search", "APIName": "全网搜索"},
        ]})
        self.assertEqual(self.client.quotas(), [
            {"api_id": "zhihu_search", "api_name": "知乎搜索", "total": 500,
             "used": 12, "remaining": 488},
            {"api_id": "global_search", "api_name": "全网搜索", "total": None,
             "used": None, "remaining": None},
        ])
        opening.assert_called_once()
        req = opening.call_args.args[0]
        self.assertEqual(req.get_method(), "GET")
        self.assertEqual(urlsplit(req.full_url).path, "/api/v1/quota")
        self.assertEqual(parse_qs(urlsplit(req.full_url).query), {
            "APIIDs": ["zhihu_search,global_search,zhida_openai"]})
        self.assertIsNone(req.data)
        self.assertEqual(req.get_header("Authorization"), "Bearer " + SECRET)
        self.assertNotIn(SECRET, req.full_url)

    @patch("zhihu.urlopen")
    def test_quota_empty_data_is_valid_but_bad_data_is_not_a_connection(self, opening):
        opening.return_value = response({"Code": 0, "Data": []})
        self.assertEqual(self.client.quotas(), [])
        row = {"APIID": "zhihu_search", "APIName": "知乎搜索", "RemainingQuota": 0}
        failures = [
            {}, {"Code": False, "Data": []}, {"Code": 0, "Data": {}},
            {"Code": 20001, "Message": SECRET}, {"Code": 30002}, {"Code": 30003},
            {"Code": 0, "Data": [{}]}, {"Code": 0, "Data": [row, row]},
            *({"Code": 0, "Data": [row | {"RemainingQuota": v}]}
              for v in (True, -1, "unlimited", 0.5)),
        ]
        for value in failures:
            with self.subTest(value=value):
                opening.return_value = response(value)
                with self.assertRaises(ZhihuError) as caught:
                    self.client.quotas()
                self.assertNotIn(SECRET, str(caught.exception))

    @patch("zhihu.time.time", return_value=1795824000.9)
    @patch("zhihu.urlopen")
    def test_search_auth_utf8_encoding_timeout_and_raw_items(self, opening, _clock):
        source = item(CommentInfoList=[{"Content": "评论"}], UnknownFutureField=True)
        opening.return_value = response(envelope([source]))
        self.assertEqual(self.client.search("  事件 & 讨论?  "), [source])
        req = opening.call_args.args[0]
        self.assertEqual(req.get_method(), "GET")
        address = urlsplit(req.full_url)
        self.assertEqual(address.netloc, "developer.zhihu.com")
        self.assertEqual(address.scheme, "https")
        self.assertEqual(address.path, "/api/v1/content/zhihu_search")
        self.assertEqual(parse_qs(address.query), {
            "Query": ["事件 & 讨论?"], "Count": ["10"], "SortBy": ["VoteUpCount:desc"]})
        headers = {k.lower(): v for k, v in req.header_items()}
        self.assertEqual(headers["authorization"], "Bearer " + SECRET)
        self.assertEqual(headers["x-request-timestamp"], "1795824000")
        self.assertEqual(headers["content-type"], "application/json")
        self.assertEqual(opening.call_args.kwargs, {"timeout": 30})

    @patch("zhihu.urlopen")
    def test_global_normalization_from_documented_fields(self, opening):
        opening.return_value = response(envelope())
        self.assertEqual(self.client.global_search("检索"), [{
            "id": "123456", "title": "人工智能发展趋势", "url": "https://example.com/article",
            "text": "研究中的 <em>摘要</em>", "scope": "excerpt", "published_at": ""}])
        req = opening.call_args.args[0]
        self.assertEqual(urlsplit(req.full_url).path, "/api/v1/content/global_search")
        self.assertEqual(parse_qs(urlsplit(req.full_url).query), {
            "Query": ["检索"], "Count": ["20"], "SearchDB": ["all"]})

    @patch("zhihu.urlopen")
    def test_empty_list_is_valid(self, opening):
        opening.return_value = response(envelope([]))
        self.assertEqual(self.client.search("无结果"), [])

    @patch("zhihu.urlopen")
    def test_api_failures_do_not_echo_message(self, opening):
        for code in (10001, 20001, 30001, 90001, 1234567):
            with self.subTest(code=code):
                opening.return_value = response({"Code": code, "Message": SECRET})
                with self.assertRaises(ZhihuError) as caught:
                    self.client.search("query")
                self.assertNotIn(SECRET, str(caught.exception))

    @patch("zhihu.urlopen")
    def test_schema_failures_are_not_silent_empty_results(self, opening):
        broken = [
            {}, {"Code": False, "Data": {"Items": []}}, {"Code": "0"},
            {"Code": 0}, {"Code": 0, "Data": {"items": []}},
            {"Code": 0, "Data": {"Items": {}}}, envelope([{}]),
            envelope([item(Url="javascript:alert(1)")]),
            envelope([item(Url="https://user:pass@example.com/x")]),
            envelope([item(ContentID=None)]), envelope([item(VoteUpCount=True)]),
            envelope([item(CommentCount=-1)]), envelope([item(CommentInfoList=[{}])]),
        ]
        for value in broken:
            with self.subTest(value=value):
                opening.return_value = response(value)
                with self.assertRaises(ZhihuError):
                    self.client.search("query")
        opening.return_value = response(envelope([{"title": "wrong schema"}]))
        with self.assertRaises(ZhihuError):
            self.client.global_search("query")

    @patch("zhihu.urlopen")
    def test_non_json_and_oversized_response(self, opening):
        for payload in (b"<html>" + SECRET.encode(), b"\xff", b"[]",
                        b"x" * (MAX_RESPONSE_BYTES + 1),
                        b'{"Code": NaN}', b'{"Code": 0, "Code": 1}'):
            with self.subTest(length=len(payload)):
                opening.return_value = io.BytesIO(payload)
                with self.assertRaises(ZhihuError) as caught:
                    self.client.search("query")
                self.assertNotIn(SECRET, str(caught.exception))

    @patch("zhihu.urlopen")
    def test_http_and_network_errors_do_not_echo_secret(self, opening):
        failures = [HTTPError("https://developer.zhihu.com/?secret=" + SECRET,
                              code, SECRET, {}, io.BytesIO(SECRET.encode()))
                    for code in (301, 400, 401, 403, 404, 429, 500)]
        failures.extend([URLError(SECRET), TimeoutError(SECRET), OSError(SECRET)])
        for failure in failures:
            with self.subTest(kind=type(failure).__name__):
                opening.side_effect = failure
                with self.assertRaises(ZhihuError) as caught:
                    self.client.search("query")
                self.assertNotIn(SECRET, str(caught.exception))
                self.assertIsNone(caught.exception.__cause__)

    @patch("zhihu.urlopen")
    def test_complete_sends_only_documented_fields(self, opening):
        opening.return_value = response(completion('{"观点": ["可验证"]}'))
        messages = [{"role": "system", "content": "请返回 JSON"},
                    {"role": "user", "content": "事件讨论"}]
        self.assertEqual(self.client.complete_json(messages, "zhida-thinking-1p5"),
                         {"观点": ["可验证"]})
        req = opening.call_args.args[0]
        self.assertEqual(req.full_url, "https://developer.zhihu.com/v1/chat/completions")
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(json.loads(req.data), {
            "model": "zhida-thinking-1p5", "messages": messages, "stream": False})
        self.assertEqual(opening.call_args.kwargs, {"timeout": 90})

    @patch("zhihu.urlopen")
    def test_single_json_fence_allowed_without_guessing(self, opening):
        messages = [{"role": "user", "content": "json"}]
        for content in ('  ```json\n{"score": 80}\n```  ',
                        '结果如下：\r\n```JSON\r\n{"score": 80}\r\n```\r\n补充说明。',
                        '```\n{"score": 80}\n```',
                        '\ufeff<think>推理中的示例：{}。</think>\n{"score": 80}'):
            with self.subTest(content=content):
                opening.return_value = response(completion(content))
                self.assertEqual(self.client.complete_json(messages, "zhida-fast-1p5"), {"score": 80})
        invalid = ['Here is JSON: {"score":80}', '{"score":80} trailing',
                   '说明\n```\n{}\n```', '```json\n{}\n```\n```json\n{}\n```',
                   '```json\n{}\n```\n另一个对象：{}', '```json\n{"score":80}',
                   '<think>推理前缀未闭合\n```json\n{}\n```', '<think>{"score":80}</think>',
                   '[]', '{"score":NaN}', '{"score":1,"score":2}',
                   '__import__("os").system("echo unsafe")']
        for content in invalid:
            with self.subTest(content=content):
                opening.return_value = response(completion(content))
                with self.assertRaises(ZhihuError):
                    self.client.complete_json(messages, "zhida-fast-1p5")

    @patch("zhihu.urlopen")
    def test_model_schema_errors_and_partial_output(self, opening):
        invalid = [{}, {"error": {"message": SECRET}}, {"choices": []},
                   {"choices": [{}]}, completion(None),
                   completion('{}', finish_reason="length"),
                   completion('{}', finish_reason="error")]
        for result in invalid:
            with self.subTest(result=result):
                opening.return_value = response(result)
                with self.assertRaises(ZhihuError) as caught:
                    self.client.complete_json([{"role": "user", "content": "json"}],
                                              "zhida-fast-1p5")
                self.assertNotIn(SECRET, str(caught.exception))

    @patch("zhihu.urlopen")
    def test_invalid_input_never_calls_network(self, opening):
        for secret in ("", "  ", None, "secret\r\nInjected: header", "中文"):
            with self.assertRaises(ZhihuError):
                ZhihuClient(secret)
        for query in (None, "", "  "):
            with self.assertRaises(ZhihuError):
                self.client.search(query)
        for sort_by in (None, "arbitrary", "VoteUpCount:desc:(10,1)"):
            with self.assertRaises(ZhihuError):
                self.client.search("query", sort_by)
        for messages, model in (([], "zhida-fast-1p5"), ([{}], "zhida-fast-1p5"),
                                ([{"role": "user", "content": "hi"}], "invalid model")):
            with self.assertRaises(ZhihuError):
                self.client.complete_json(messages, model)
        opening.assert_not_called()

    @patch("zhihu.urlopen")
    def test_custom_zhihu_model_names_are_forwarded(self, opening):
        opening.return_value = response(completion('{}'))
        self.assertEqual(self.client.complete_json(
            [{"role": "user", "content": "json"}], "future-zhida-model/v2"), {})
        self.assertEqual(json.loads(opening.call_args.args[0].data)["model"],
                         "future-zhida-model/v2")

    @patch("zhihu.urlopen")
    def test_invalid_custom_model_names_stop_before_request(self, opening):
        for model in (None, [], "", " ", "x" * 201, "model\nheader", "model\x00", "model\u200b"):
            with self.subTest(model=model), self.assertRaises(ZhihuError):
                self.client.complete_json([{"role": "user", "content": "json"}], model)
        opening.assert_not_called()

    def test_redirects_are_not_followed(self):
        self.assertIsNone(_NoRedirect().redirect_request(
            None, None, 302, "found", {}, "https://untrusted.example"))


if __name__ == "__main__":
    unittest.main()
