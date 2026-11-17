import unittest

from dinext_dms.identity import fingerprint, operation_key


class RevisionIdentityTest(unittest.TestCase):
    def test_same_file_with_changed_material_metadata_is_a_new_decision(self):
        original = {"sha256": "f" * 64, "title": "Agreement", "document_number": "A-1"}
        self.assertNotEqual(fingerprint(original), fingerprint({**original, "document_number": "A-2"}))
        self.assertEqual(fingerprint(original), fingerprint(dict(reversed(list(original.items())))))

    def test_operation_retry_cannot_claim_another_actors_key(self):
        self.assertEqual(
            operation_key("author", "ingest", "request-1"), operation_key("author", "ingest", "request-1")
        )
        self.assertNotEqual(
            operation_key("author", "ingest", "request-1"), operation_key("other", "ingest", "request-1")
        )
        self.assertNotEqual(
            operation_key("author", "ingest", "request-1"), operation_key("author", "register", "request-1")
        )
