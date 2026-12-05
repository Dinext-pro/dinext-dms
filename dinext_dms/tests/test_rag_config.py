import json
import os
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import frappe
import numpy as np
from document_management.frappe_document_management.rag import config as stock
from openai import DefaultHttpxClient

from dinext_dms import console, rag_config, semantic


class TestAIEndpointNetworkPolicy(TestCase):
    def test_all_addresses_are_checked_and_only_checked_addresses_are_used(self):
        def resolve(*addresses):
            return [(0, 0, 0, "", (address, 443)) for address in addresses]

        public = rag_config.Config(endpoint="https://provider.invalid/v1")
        internal = rag_config.Config(endpoint="https://provider.invalid/v1", allow_internal=True)
        with patch.object(rag_config.socket, "getaddrinfo", return_value=resolve("8.8.4.4", "9.9.9.9")) as dns:
            self.assertEqual(rag_config._authorized_peer(public), "8.8.4.4")
            dns.assert_called_once_with("provider.invalid", 443, type=rag_config.socket.SOCK_STREAM)
        with patch.object(rag_config.socket, "getaddrinfo", return_value=resolve("8.8.4.4", "10.0.0.1")):
            with self.assertRaises(ValueError):
                rag_config._authorized_peer(public)
            self.assertEqual(rag_config._authorized_peer(internal), "8.8.4.4")
        for address in ("169.254.169.254", "::", "::ffff:169.254.1.1", "ff02::1"):
            with self.subTest(address=address), patch.object(
                rag_config.socket, "getaddrinfo", return_value=resolve(address)
            ):
                with self.assertRaises(ValueError):
                    rag_config._authorized_peer(internal)


class TestAIConnections(TestCase):
    def setUp(self):
        self.settings = frappe._dict(
            enable_semantic_search=1,
            chat_provider="OpenAI Compatible",
            embedding_provider="OpenAI Compatible",
            chat_endpoint="https://answers.invalid/service/v1/",
            embedding_endpoint="https://vectors.invalid/api/",
            rag_model="model/chat-2026",
            embedding_model="model/document",
            openai_compatible_api_key="********",
            custom_dinext_ai_options=json.dumps({
                "query_embedding_model": "model/question",
                "chat_headers": {"X-Chat-Route": "answers"},
                "embedding_headers": {"X-Embedding-Route": "vectors"},
            }),
        )
        self.settings.get_password = lambda name, **kwargs: "synthetic-key"
        self.enterContext(patch.object(frappe, "get_cached_doc", return_value=self.settings))
        self.enterContext(patch.object(rag_config, "_", side_effect=lambda message: message))
        self.enterContext(patch.object(semantic, "_", side_effect=lambda message: message))
        self.enterContext(patch.object(rag_config, "_authorized_peer", side_effect=lambda cfg: (
            "8.8.4.4" if cfg.endpoint.startswith("https://answers.invalid") else "9.9.9.9"
        )))
        self.enterContext(patch.dict(os.environ, {
            "OPENAI_BASE_URL": "https://ambient.invalid/v1",
            "OPENAI_API_KEY": "ambient-key",
            "OPENAI_ORG_ID": "ambient-org",
            "OPENAI_PROJECT_ID": "ambient-project",
            "OPENAI_CUSTOM_HEADERS": "Authorization: Bearer ambient\nX-Ambient: private",
            "HTTPS_PROXY": "http://ambient.invalid",
        }, clear=True))
        self.calls = []
        self.peers = []
        self.redirect = False

        # Use the transport types chosen by the installed SDK (httpx with v2, httpx2 with v3).
        from importlib import import_module

        http = import_module(DefaultHttpxClient.__mro__[1].__module__.split(".")[0])
        testcase = self

        class SyntheticClient(DefaultHttpxClient):
            def __init__(self, **kwargs):
                testcase.assertIs(kwargs["trust_env"], False)
                testcase.assertIs(kwargs["follow_redirects"], False)
                super().__init__(transport=http.MockTransport(testcase.capture), **kwargs)

        self.enterContext(patch("openai.DefaultHttpxClient", SyntheticClient))
        self.http = http

    def capture(self, request):
        hostname = request.headers["host"]
        self.peers.append((request.url.host, request.extensions.get("sni_hostname")))
        self.calls.append((str(request.url.copy_with(host=hostname)), dict(request.headers), json.loads(request.content)))
        if self.redirect:
            return self.http.Response(307, headers={"location": "https://redirect.invalid/v1"})
        if request.url.path.endswith("/embeddings"):
            return self.http.Response(200, json={"data": [{"index": 0, "embedding": [3.0, 4.0]}]})
        if self.calls[-1][2]["stream"]:
            return self.http.Response(200, text=(
                'data: {"choices": [{"index": 0, "delta": {"content": "Synthetic"}}]}\n\n'
                "data: [DONE]\n\n"
            ), headers={"Content-Type": "text/event-stream"})
        return self.http.Response(200, json={"choices": [{
            "index": 0, "finish_reason": "stop",
            "message": {"role": "assistant", "content": '{"tag_1": true}'},
        }]})

    def test_independent_urls_models_and_headers_reach_two_services(self):
        vectors = rag_config.embed(["first", "second line"], rag_config.get_config())
        np.testing.assert_allclose(vectors, [[0.6, 0.8], [0.6, 0.8]], rtol=1e-5)
        rag_config.embed(["question"], rag_config.get_config(), query=True)
        result = rag_config.complete([{"role": "user", "content": "Synthetic"}], rag_config.get_chat_config())
        self.assertEqual(result, "Synthetic")
        self.assertEqual(self.peers, [("9.9.9.9", "vectors.invalid")] * 3 + [("8.8.4.4", "answers.invalid")])
        self.assertEqual([url for url, _, _ in self.calls], [
            "https://vectors.invalid/api/embeddings", "https://vectors.invalid/api/embeddings",
            "https://vectors.invalid/api/embeddings", "https://answers.invalid/service/v1/chat/completions",
        ])
        self.assertEqual([data["model"] for _, _, data in self.calls],
                         ["model/document", "model/document", "model/question", "model/chat-2026"])
        for _, headers, data in self.calls[:3]:
            self.assertEqual(headers["x-embedding-route"], "vectors")
            self.assertNotIn("x-chat-route", headers)
            self.assertIsInstance(data["input"], str)
        self.assertEqual(self.calls[-1][1]["x-chat-route"], "answers")
        self.assertNotIn("x-embedding-route", self.calls[-1][1])
        for _, headers, _ in self.calls:
            self.assertEqual(headers["authorization"], "Bearer synthetic-key")
            self.assertTrue({"x-ambient", "openai-organization", "openai-project"}.isdisjoint(headers))

    def test_chat_can_classify_with_text_json_when_semantic_search_is_off(self):
        self.settings.enable_semantic_search = 0
        self.settings.custom_dinext_ai_options = '{"chat_json_mode":"text"}'
        schema = {"name": "test", "schema": {"type": "object", "properties": {"tag_1": {"type": "boolean"}}}}
        result = rag_config.complete_json([{"role": "user", "content": "Synthetic document"}],
                                          rag_config.get_chat_config(), schema=schema, max_tokens=128)
        self.assertEqual(result, {"tag_1": True})
        self.assertNotIn("response_format", self.calls[-1][2])
        self.assertIn("tag_1", str(self.calls[-1][2]["messages"]))
        self.assertTrue(rag_config.chat_configured())
        self.assertFalse(rag_config.configured())

    def test_embeddings_work_when_chat_is_unconfigured(self):
        self.settings.chat_provider = "OpenAI"
        self.settings.custom_dinext_ai_options = '{}'
        self.assertFalse(rag_config.chat_configured())
        self.assertTrue(rag_config.configured())
        rag_config.embed(["question"], rag_config.get_config(), query=True)
        self.assertEqual(self.calls[0][2]["model"], "model/document")

    def test_redirect_is_unfollowed(self):
        self.redirect = True
        with self.assertRaises(RuntimeError):
            rag_config.complete([{"role": "user", "content": "Synthetic"}], rag_config.get_chat_config())
        self.assertEqual([call[0] for call in self.calls], ["https://answers.invalid/service/v1/chat/completions"])

    def test_revoked_access_prevents_egress(self):
        def authorize():
            if self.calls:
                raise frappe.PermissionError

        with self.assertRaises(frappe.PermissionError):
            rag_config.embed(["available", "revoked"], rag_config.get_config(), before_send=authorize)
        with self.assertRaises(frappe.PermissionError):
            rag_config.complete([{"role": "user", "content": "Private"}],
                                rag_config.get_chat_config(), before_send=authorize)
        self.assertEqual([call[2]["input"] for call in self.calls], ["available"])

    def test_missing_password_is_never_taken_from_process_environment(self):
        self.settings.openai_compatible_api_key = None
        self.assertFalse(rag_config.chat_configured())
        self.assertFalse(rag_config.configured())
        self.assertEqual(self.calls, [])

    def test_invalid_urls_and_headers_do_not_reach_transport(self):
        for url in (
            "https://user:password@answers.invalid/v1", "https://answers.invalid/v1?key=secret",
            "https://answers.invalid/v1#fragment", "http://answers.invalid", "file:///tmp/answers",
            "https://answers.invalid/a/../v1", r"https://answers.invalid\@other.invalid/v1",
        ):
            with self.subTest(url=url), patch.dict(self.settings, {"chat_endpoint": url}):
                self.assertFalse(rag_config.chat_configured())
        for options in (
            '["chat_headers"]', '{"chat_headers":{"Authorization":"secret"}}',
            '{"chat_headers":{"x-api-key":"secret"}}', '{"chat_headers":{"Host":"other.invalid"}}',
            '{"chat_headers":{"x-route":"first\\nsecond"}}', '{"chat_headers":{"x-route":150}}',
        ):
            with self.subTest(options=options), patch.dict(self.settings, {"custom_dinext_ai_options": options}):
                self.settings.has_value_changed = lambda name: name == "custom_dinext_ai_options"
                with patch.object(frappe, "throw", side_effect=frappe.ValidationError):
                    with self.assertRaises(frappe.ValidationError):
                        rag_config.validate_settings(self.settings)
        self.assertEqual(self.calls, [])

    def test_console_chat_is_available_independently_without_contacting_its_service(self):
        self.settings.enable_semantic_search = 0
        with patch.object(console, "_can_use_console", return_value=True) as can_use, \
             patch.object(console.catalog, "options", return_value={}), \
             patch.object(console, "_tag_options", return_value=[]), \
             patch.object(console, "_add_filter_actions"):
            self.assertIs(console.options()["chat_available"], True)
            can_use.return_value = False
            self.assertIs(console.options()["chat_available"], False)
        self.assertEqual(self.calls, [])

    def test_rebuilds_only_for_changes_affecting_embeddings(self):
        previous = frappe._dict(self.settings.copy())
        self.settings.get_doc_before_save = lambda: previous
        self.settings.has_value_changed = lambda name: self.settings.get(name) != previous.get(name)
        updates = (
            ({"chat_endpoint": "https://new-answers.invalid/v1"}, False),
            ({"rag_min_semantic_score": 0.8}, False),
            ({"embedding_endpoint": "https://new-vectors.invalid/v1"}, True),
            ({"rag_chunk_overlap": 7}, True),
            ({"custom_dinext_ai_options": self.settings.custom_dinext_ai_options + " "}, False),
            ({"custom_dinext_ai_options": self.settings.custom_dinext_ai_options.replace("answers", "blue")}, False),
            ({"custom_dinext_ai_options": self.settings.custom_dinext_ai_options.replace("vectors", "green")}, True),
            ({"custom_dinext_ai_options": self.settings.custom_dinext_ai_options.replace("model/question", "ranker")}, True),
            ({"enable_semantic_search": 0}, False),
        )
        signature = semantic._signature(rag_config.get_config())
        for fields, changed in updates:
            with self.subTest(fields=fields), patch.dict(self.settings, fields), patch.object(frappe, "enqueue") as enqueue:
                rag_config.rebuild_after_settings_change(self.settings)
                self.assertEqual(enqueue.called, changed)
                if changed:
                    self.assertNotEqual(semantic._signature(rag_config.get_config()), signature)
                    self.assertEqual(enqueue.call_args.args, ("dinext_dms.semantic.rebuild_index",))
                    self.assertTrue(enqueue.call_args.kwargs["enqueue_after_commit"])

    def test_health_uses_managed_index_and_never_returns_credentials(self):
        self.settings.enable_semantic_search = 0
        with patch.object(frappe, "only_for") as only_for, \
             patch("document_management.search.tantivy_backend.index_exists", return_value=True):
            status = rag_config.check_system_health()
        only_for.assert_called_once_with("System Manager")
        self.assertTrue(status["endpoints"]["chat"]["ok"])
        self.assertFalse(status["endpoints"]["embedding"]["ok"])
        self.assertFalse(status["rag_index"]["valid"])
        self.assertTrue(status["tantivy_ready"])
        self.assertIn("tesseract", status["binaries"])
        self.assertNotIn("synthetic-key", json.dumps(status))
        self.assertNotIn("chat_headers", json.dumps(status))
        self.assertEqual(self.calls, [])

    def test_health_reports_outbound_endpoint_policy_errors_without_raw_details(self):
        self.settings.enable_semantic_search = 0
        with patch.object(frappe, "only_for"), \
             patch("document_management.search.tantivy_backend.index_exists", return_value=True), \
             patch.object(rag_config, "_authorized_peer", side_effect=ValueError("synthetic internal address")):
            status = rag_config.check_system_health()
        self.assertFalse(status["endpoints"]["chat"]["ok"])
        self.assertNotIn("synthetic internal address", json.dumps(status))
        self.assertEqual(self.calls, [])

    def test_site_hook_blocks_stock_configuration_before_credentials(self):
        with patch.object(frappe, "local", SimpleNamespace(site="synthetic")), \
             patch.object(frappe, "get_hooks", return_value=[True]), \
             patch.object(frappe, "get_single", side_effect=AssertionError), \
             patch.object(frappe, "_", side_effect=lambda x: x), \
             patch.object(frappe, "throw", side_effect=frappe.ValidationError):
            with self.assertRaises(frappe.ValidationError):
                stock.get_rag_config()
