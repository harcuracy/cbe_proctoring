"""Runtime updates must preserve administrator access and encrypted evidence."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from update_knowledge_secret import merge
from knowledge_runtime import RUNTIME_DEFAULTS


class KnowledgeSecretTests(unittest.TestCase):
    def setUp(self):
        self.existing = {'PROCTOR_API_KEY': 'admin-test-key', 'DATA_ENCRYPTION_KEYS': 'existing-key-ring',
            'OPENAI_API_KEY': 'old-provider-key', 'VLM_ENABLED': 'true', 'EXAM_GENERATION_ENABLED': 'true'}
        self.source = {'COURSE_KNOWLEDGE_ENABLED': 'true', 'COURSE_PDF_UPLOAD_ENABLED': 'true',
            'QDRANT_URL': 'https://vectors.example', 'QDRANT_API_KEY': 'vector-test-key', 'QDRANT_COLLECTION': 'courses',
            'RAG_EMBEDDING_MODEL': 'gemini-embedding-001', 'RAG_EMBEDDING_API_KEY': 'gemini-test-key',
            'RAG_EMBEDDING_BASE_URL': 'https://generativelanguage.googleapis.com/v1beta/openai',
            'VLM_PROVIDER': 'gemini', 'VLM_MODEL': 'gemini-test-model', 'GEMINI_API_KEY': 'gemini-test-key'}

    def test_provider_selection_is_explicit_and_preserves_encryption_and_admin_keys(self):
        values = merge(self.existing, self.source)
        self.assertEqual(values['VLM_PROVIDER'], 'openai')
        self.assertEqual(values['GEMINI_API_KEY'], '')
        values = merge(self.existing, self.source, include_provider=True)
        self.assertEqual(values['VLM_PROVIDER'], 'gemini')
        self.assertEqual(values['GEMINI_API_KEY'], 'gemini-test-key')
        self.assertTrue(set(RUNTIME_DEFAULTS).issubset(values))
        for name, value in self.existing.items():
            self.assertEqual(values[name], value)

    def test_invalid_configuration_is_rejected_before_secret_write(self):
        for overrides in ({'QDRANT_API_KEY': ''}, {'QDRANT_URL': 'http://vectors.example'},
                {'RAG_EMBEDDING_DIMENSIONS': '0'}, {'COURSE_PDF_UPLOAD_ENABLED': 'yes'},
                {'COURSE_TEXT_INGESTION_ENABLED': 'yes'}, {'GEMINI_API_KEY': ''}):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                merge(self.existing, {**self.source, **overrides}, include_provider=True)
