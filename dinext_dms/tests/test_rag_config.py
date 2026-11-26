import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import frappe
import httpx
import jwt
import numpy as np
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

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
        self.iam_handler = None
        self.proxies = []
        client = httpx.Client

        def capture(request):
            if str(request.url) == rag_config.IAM_ENDPOINT:
                return self.iam_handler(request)
            self.calls.append((str(request.url), dict(request.headers), json.loads(request.content)))
            if request.url.path.endswith("/embeddings"):
                return httpx.Response(200, json={"data": [{"index": 0, "embedding": [3.0, 4.0]}]})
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
                testcase.proxies.append(kwargs.pop("proxy"))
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

    def test_unreadable_key_path_disables_ai(self):
        os.environ.pop("YANDEX_IAM_TOKEN")
        frappe.conf.dinext_dms_yandex_service_account_key_file = str(Path.cwd() / "authorized-key.json")
        with patch.object(Path, "is_file", side_effect=PermissionError):
            self.assertFalse(rag_config.configured())

    def test_authorized_key_uses_site_proxy_and_renews_expiring_token(self):
        os.environ.pop("YANDEX_IAM_TOKEN")
        self.assertFalse(rag_config.configured())
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
        ).decode()
        path = Path(self.enterContext(TemporaryDirectory())) / "key.json"
        path.write_text(json.dumps({"id": "synthetic-key", "service_account_id": "synthetic-account",
                                    "private_key": pem}))
        proxy = "http://127.0.0.1:3128"
        frappe.conf.update(dinext_dms_yandex_service_account_key_file=str(path),
                           dinext_dms_yandex_https_proxy=proxy)
        self.enterContext(patch.object(rag_config, "_iam_tokens", {}))
        lifetimes = iter([(1, "first-iam"), (60, "renewed-iam")])

        def exchange(request):
            self.assertNotIn("authorization", request.headers)
            assertion = json.loads(request.content)["jwt"]
            self.assertEqual(jwt.get_unverified_header(assertion)["kid"], "synthetic-key")
            claims = jwt.decode(assertion, key.public_key(), algorithms=["PS256"],
                                audience=rag_config.IAM_ENDPOINT, issuer="synthetic-account")
            self.assertEqual(claims["exp"] - claims["iat"], 300)
            minutes, token = next(lifetimes)
            return httpx.Response(200, json={"iamToken": token, "expiresAt": (
                datetime.now(timezone.utc) + timedelta(minutes=minutes)
            ).isoformat()})

        self.iam_handler = exchange
        config = rag_config.get_config()
        rag_config.embed(["document"], config)
        rag_config.embed(["query"], config, query=True)
        self.assertEqual(rag_config.complete([{"role": "user", "content": "Synthetic"}], config), "Synthetic")
        self.assertEqual(self.proxies, [proxy] * 3)
        self.assertEqual([headers["authorization"] for _, headers, _ in self.calls],
                         ["Bearer first-iam", "Bearer renewed-iam", "Bearer renewed-iam"])
