import json
import os
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import frappe
import httpx
import numpy as np

from dinext_dms import rag_config
from document_management.frappe_document_management.rag import config as stock


class TestYandexProvider(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"YANDEX_IAM_TOKEN": "synthetic-iam",
            "OPENAI_BASE_URL": "https://unused.invalid/v1", "HTTPS_PROXY": "http://unused.invalid"}, clear=True))
        self.enterContext(patch.object(frappe, "conf", frappe._dict(
            dinext_dms_yandex_folder_id="synthetic", dinext_dms_yandex_ai_enabled=1,
        )))
        self.config = rag_config.get_config()
        self.calls = []
        client = httpx.Client

        def capture(request):
            self.calls.append((str(request.url), dict(request.headers), json.loads(request.content)))
            if request.url.path.endswith("/embeddings"):
                return httpx.Response(200, json={"data": [{"index": 0, "embedding": [3.0, 4.0]}]})
            body = {"choices": [{"index": 0, "delta": {"content": "Synthetic"}}]}
            return httpx.Response(200, text="data: " + json.dumps(body) + "\n\ndata: [DONE]\n\n",
                                  headers={"Content-Type": "text/event-stream"})

        testcase = self

        class SyntheticClient(client):
            def __init__(self, **kwargs):
                testcase.assertIs(kwargs["trust_env"], False)
                testcase.assertIs(kwargs["follow_redirects"], False)
                super().__init__(transport=httpx.MockTransport(capture), **kwargs)

        self.enterContext(patch.object(httpx, "Client", SyntheticClient))

    def test_dedicated_models_single_strings_and_pinned_transport(self):
        vectors = rag_config.embed(["first", "second line"], self.config)
        np.testing.assert_allclose(vectors, [[0.6, 0.8], [0.6, 0.8]], rtol=1e-5)
        rag_config.embed(["query"], self.config, query=True)
        result = rag_config.complete([{"role": "user", "content": "Synthetic"}], self.config)
        self.assertEqual(result, "Synthetic")
        self.assertEqual([call[2]["model"] for call in self.calls], [
            self.config.document_model, self.config.document_model, self.config.query_model, self.config.chat_model])
        self.assertTrue(all(url.startswith(rag_config.ENDPOINT + "/") for url, _, _ in self.calls))
        self.assertTrue(all(headers["authorization"] == "Bearer synthetic-iam" for _, headers, _ in self.calls))
        for _, headers, data in self.calls[:3]:
            self.assertEqual(headers["x-data-logging-enabled"], "false")
            self.assertIsInstance(data["input"], str)
            self.assertEqual(data["encoding_format"], "float")

    def test_embedding_stops_before_revoked_chunk_is_sent(self):
        def authorize():
            if self.calls:
                raise frappe.PermissionError

        with self.assertRaises(frappe.PermissionError):
            rag_config.embed(["available", "revoked"], self.config, before_send=authorize)
        self.assertEqual([call[2]["input"] for call in self.calls], ["available"])

    def test_explicit_switch_and_credentials(self):
        frappe.conf.pop("dinext_dms_yandex_ai_enabled")
        self.assertFalse(rag_config.configured())
        frappe.conf.dinext_dms_yandex_ai_enabled = 1
        with patch.dict(os.environ, {"YANDEX_API_KEY": "synthetic-key"}):
            self.assertEqual(rag_config._credential(), "synthetic-key")
        with patch.dict(os.environ, {"OPENAI_API_KEY": "other"}, clear=True):
            self.assertFalse(rag_config.configured())

    def test_site_hook_blocks_stock_configuration_before_credentials(self):
        with patch.object(frappe, "local", SimpleNamespace(site="synthetic")), \
             patch.object(frappe, "get_hooks", return_value=[True]), \
             patch.object(frappe, "get_single", side_effect=AssertionError), \
             patch.object(frappe, "_", side_effect=lambda x: x), \
             patch.object(frappe, "throw", side_effect=frappe.ValidationError):
            with self.assertRaises(frappe.ValidationError):
                stock.get_rag_config()
