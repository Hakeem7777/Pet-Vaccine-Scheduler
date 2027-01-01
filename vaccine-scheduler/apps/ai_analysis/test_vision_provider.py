"""Focused document-extraction model and content-block regression tests."""
from unittest import TestCase
from unittest.mock import patch

from core.llm_providers import LLMProviderFactory
from apps.ai_analysis.document_extraction import DocumentExtractionService


class VisionProviderTests(TestCase):
    @patch("core.llm_providers.LLM_VISION_MODEL", "")
    @patch.object(LLMProviderFactory, "_create_gemini_llm")
    def test_gemini_uses_supported_default(self, create):
        LLMProviderFactory.get_vision_llm(provider="gemini")
        create.assert_called_once_with("gemini-3.6-flash", 0.1)

    @patch("core.llm_providers.LLM_VISION_MODEL", "gemini-3.5-flash-lite")
    @patch.object(LLMProviderFactory, "_create_gemini_llm")
    def test_vision_override_is_independent_of_chat(self, create):
        LLMProviderFactory.get_vision_llm(provider="gemini")
        create.assert_called_once_with("gemini-3.5-flash-lite", 0.1)

    @patch("core.llm_providers.LLM_VISION_MODEL", "")
    @patch.object(LLMProviderFactory, "_create_openai_llm")
    def test_openai_default_is_unchanged(self, create):
        LLMProviderFactory.get_vision_llm(provider="openai")
        create.assert_called_once_with("gpt-4o-2024-08-06", 0.1)

    @patch("core.llm_providers.LLM_VISION_MODEL", "gemini-3.6-flash")
    @patch.object(LLMProviderFactory, "_create_openai_llm")
    def test_wrong_provider_rejected(self, create):
        with self.assertRaises(ValueError):
            LLMProviderFactory.get_vision_llm(provider="openai")
        create.assert_not_called()

    def test_extracts_only_text_from_content_blocks(self):
        data = DocumentExtractionService()._parse_response([
            {"type": "reasoning", "reasoning": "ignored"},
            {"type": "text", "text": "ignored", "thought": True},
            {"type": "text", "text": '{"dog_info": {"name": "QA Dog"}}'},
        ])
        self.assertEqual(data, {"dog_info": {"name": "QA Dog"}})

    def test_existing_string_response(self):
        self.assertEqual(DocumentExtractionService()._parse_response('{"vaccinations": []}'),
                         {"vaccinations": []})
