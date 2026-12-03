import json
import os
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe
import httpx
import numpy as np
from document_management.frappe_document_management.rag import config as stock

from dinext_dms import console, rag_config


class TestYandexProvider(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"YANDEX_IAM_TOKEN": "synthetic-iam",
            "OPENAI_BASE_URL": "https://unused.invalid/v1", "HTTPS_PROXY": "http://unused.invalid"}, clear=True))
        self.enterContext(patch.object(frappe, "conf", frappe._dict(
            dinext_dms_yandex_folder_id="synthetic", dinext_dms_yandex_ai_enabled=1,
        )))
        self.settings = frappe._dict(
            enable_semantic_search=1,
            chat_provider="OpenAI Compatible",
            embedding_provider="OpenAI Compatible",
            chat_endpoint=rag_config.ENDPOINT,
            embedding_endpoint=rag_config.ENDPOINT,
            rag_model="gpt://synthetic/yandexgpt-5.1",
            embedding_model="emb://synthetic/text-search-doc/latest",
        )
        self.settings.get_password = Mock(side_effect=lambda name, **kwargs: self.settings.get(name))
        self.settings.has_value_changed = Mock(return_value=True)
        self.load_settings = self.enterContext(patch.object(frappe, "get_cached_doc", return_value=self.settings))
        self.enterContext(patch.object(rag_config, "_", side_effect=lambda message: message))
        self.config = rag_config.get_config()
        self.calls = []
        client = httpx.Client

        def capture(request):
            self.calls.append((str(request.url), dict(request.headers), json.loads(request.content)))
            if request.url.path.endswith("/embeddings"):
                return httpx.Response(200, json={"data": [{"index": 0, "embedding": [3.0, 4.0]}]})
            if self.calls[-1][2].get("response_format"):
                return httpx.Response(200, json={"choices": [{
                    "index": 0, "finish_reason": "stop",
                    "message": {"role": "assistant", "content": '{"tag_1": true}'},
                }]})
            body = {"choices": [{"index": 0, "delta": {"content": "Synthetic"}}]}
            usage = {"choices": [], "usage": {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3}}
            events = f"data: {json.dumps(body)}\n\ndata: {json.dumps(usage)}\n\ndata: [DONE]\n\n"
            return httpx.Response(200, text=events,
                                  headers={"Content-Type": "text/event-stream"})

        testcase = self

        class SyntheticClient(client):
            def __init__(self, **kwargs):
                testcase.assertIs(kwargs["trust_env"], False)
                testcase.assertIs(kwargs["follow_redirects"], False)
                testcase.assertIsNone(kwargs.get("proxy"))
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

    def test_classification_reuses_configured_yandex_chat_transport(self):
        schema = {"name": "document_tags", "schema": {
            "type": "object", "properties": {"tag_1": {"type": "boolean"}},
            "required": ["tag_1"], "additionalProperties": False,
        }}
        result = rag_config.complete_json(
            [{"role": "user", "content": "Synthetic document"}], self.config,
            schema=schema, max_tokens=128,
        )
        self.assertEqual(result, {"tag_1": True})
        url, headers, data = self.calls[-1]
        self.assertEqual(url, rag_config.ENDPOINT + "/chat/completions")
        self.assertEqual(headers["x-data-logging-enabled"], "false")
        self.assertEqual(data["model"], self.config.chat_model)
        self.assertEqual(data["response_format"], {"type": "json_schema", "json_schema": schema})

    def test_embedding_stops_before_revoked_chunk_is_sent(self):
        def authorize():
            if self.calls:
                raise frappe.PermissionError

        with self.assertRaises(frappe.PermissionError):
            rag_config.embed(["available", "revoked"], self.config, before_send=authorize)
        self.assertEqual([call[2]["input"] for call in self.calls], ["available"])

    def test_explicit_switch_and_credentials(self):
        self.settings.enable_semantic_search = 0
        self.assertFalse(rag_config.configured())
        self.settings.enable_semantic_search = 1
        with patch.dict(os.environ, {"OPENAI_API_KEY": "other"}, clear=True):
            self.assertFalse(rag_config.configured())
        with patch.dict(os.environ, {"YANDEX_API_KEY": "synthetic-key"}):
            rag_config.embed(["test"], rag_config.get_config())
        self.assertEqual(self.calls[-1][1]["authorization"], "Bearer synthetic-key")

    def test_console_reports_chat_availability_without_calling_yandex(self):
        with patch.object(console, "_can_use_console", return_value=True) as can_use, \
             patch.object(console.catalog, "options", return_value={}), \
             patch.object(console, "_tag_options", return_value=[]), \
             patch.object(console, "_add_filter_actions"):
            settings = console.options()
            self.assertEqual(settings["tags"], [])
            self.assertIs(settings["can_save_view"], True)
            self.assertIs(settings["chat_available"], True)
            self.settings.enable_semantic_search = 0
            self.assertIs(console.options()["chat_available"], False)
            self.settings.enable_semantic_search = 1
            can_use.return_value = False
            self.assertIs(console.options()["chat_available"], False)
        self.assertEqual(self.calls, [])

    def test_native_settings_supply_models_and_rag_options(self):
        frappe.conf.dinext_dms_yandex_ai_enabled = 0
        self.settings.update(
            rag_model="gpt://another-folder/yandexgpt-lite/latest",
            embedding_model="emb://another-folder/text-search-doc/latest",
            rag_chunk_size=200, rag_chunk_overlap=0, rag_context_size=4800, rag_top_k=4,
            rag_min_semantic_score=0, rag_timeout=40, chat_rate_limit_per_minute=7,
        )
        config = rag_config.get_config()
        self.load_settings.assert_called_with("Document Management Settings")
        self.assertEqual(config.folder, "another-folder")
        self.assertEqual(config.chat_model, self.settings.rag_model)
        self.assertEqual(config.document_model, self.settings.embedding_model)
        self.assertEqual(config.query_model, "emb://another-folder/text-search-query/latest")
        self.assertEqual((config.chunk_size, config.chunk_overlap, config.context_size, config.top_k),
                         (200, 0, 4800, 4))
        self.assertEqual((config.min_semantic_score, config.timeout, config.rate_limit), (0, 40, 7))

    def test_api_key_uses_the_native_password_field(self):
        self.settings.openai_compatible_api_key = "********"
        self.settings.custom_dinext_yandex_https_proxy = "http://unused.invalid"
        expected_secrets = {
            "openai_compatible_api_key": "stored-yandex-key",
            "custom_dinext_yandex_https_proxy": "http://unused.invalid",
        }
        self.settings.get_password.side_effect = lambda name, **kwargs: expected_secrets.get(name)
        config = rag_config.get_config()
        rag_config.embed(["test"], config, query=True)
        self.settings.get_password.assert_called_once_with("openai_compatible_api_key", raise_exception=False)
        self.assertEqual(self.calls[-1][1]["authorization"], "Bearer stored-yandex-key")
        self.assertNotIn("stored-yandex-key", repr(config))

    def test_rejects_unsupported_providers_endpoints_and_model_pairs(self):
        for fields in (
            {"chat_provider": "OpenAI"},
            {"embedding_provider": "Local (sentence-transformers)"},
            {"chat_endpoint": "https://ai.api.cloud.yandex.net.invalid/v1"},
            {"embedding_endpoint": "http://ai.api.cloud.yandex.net/v1"},
            {"rag_model": "gpt-5-mini"},
            {"embedding_model": "emb://other/text-search-doc/latest"},
            {"embedding_model": "emb://synthetic/text-search-query/latest"},
        ):
            with self.subTest(fields=fields), patch.dict(self.settings, fields), \
                 patch.object(frappe, "throw", side_effect=frappe.ValidationError):
                self.assertFalse(rag_config.configured())
                with self.assertRaises(frappe.ValidationError):
                    rag_config.validate_settings(self.settings)
        self.assertEqual(self.calls, [])

    def test_unconfigured_ai_does_not_block_other_settings(self):
        self.settings.chat_provider = "OpenAI"
        self.settings.has_value_changed.return_value = False
        rag_config.validate_settings(self.settings)
        self.settings.has_value_changed.return_value = True
        self.settings.enable_semantic_search = 0
        rag_config.validate_settings(self.settings)

    def test_site_hook_blocks_stock_configuration_before_credentials(self):
        with patch.object(frappe, "local", SimpleNamespace(site="synthetic")), \
             patch.object(frappe, "get_hooks", return_value=[True]), \
             patch.object(frappe, "get_single", side_effect=AssertionError), \
             patch.object(frappe, "_", side_effect=lambda x: x), \
             patch.object(frappe, "throw", side_effect=frappe.ValidationError):
            with self.assertRaises(frappe.ValidationError):
                stock.get_rag_config()

    def test_settings_schedule_managed_index_only_for_relevant_saved_changes(self):
        from dinext_dms import hooks

        enqueued = self.enterContext(patch.object(frappe, "enqueue"))
        def save(changed):
            self.settings.has_value_changed.side_effect = lambda field: field in changed
            for method in hooks.doc_events["Document Management Settings"].get("on_update", ()):
                frappe.get_attr(method)(self.settings, "on_update")

        for field in ("embedding_model", "rag_chunk_size", "rag_chunk_overlap", "enable_semantic_search"):
            with self.subTest(field=field):
                enqueued.reset_mock()
                save({field})
                self.assertEqual(enqueued.call_count, 1)
                self.assertEqual(enqueued.call_args.args, ("dinext_dms.semantic.rebuild_index",))
                self.assertTrue(enqueued.call_args.kwargs["enqueue_after_commit"])
        enqueued.reset_mock()
        save({"rag_min_semantic_score", "rag_model", "ocr_language"})
        self.settings.enable_semantic_search = 0
        save({"enable_semantic_search"})
        self.assertFalse(enqueued.called)

    def test_manual_rebuild_requires_a_system_manager(self):
        from dinext_dms import semantic

        rebuild = getattr(semantic, "enqueue_rebuild_index", None)
        self.assertTrue(callable(rebuild))
        enqueued = self.enterContext(patch.object(frappe, "enqueue"))
        with patch.object(frappe, "only_for", side_effect=frappe.PermissionError):
            with self.assertRaises(frappe.PermissionError):
                rebuild()
        self.assertFalse(enqueued.called)
        with patch.object(frappe, "only_for") as authorize:
            rebuild()
        authorize.assert_called_once_with("System Manager")
        self.assertEqual(enqueued.call_args.args, ("dinext_dms.semantic.rebuild_index",))
        self.assertTrue(enqueued.call_args.kwargs["enqueue_after_commit"])
