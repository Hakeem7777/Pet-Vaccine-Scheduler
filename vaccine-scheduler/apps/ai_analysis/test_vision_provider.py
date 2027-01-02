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


class VaccineMatchingResponseTests(TestCase):
    """Regression coverage for Gemini returning structured chat content."""

    def setUp(self):
        from apps.ai_analysis.views import VaccineMatcherAI
        self.matcher = VaccineMatcherAI()
        self.matcher._cache.clear()
        self.addCleanup(self.matcher._cache.clear)

    def match(self, content):
        from types import SimpleNamespace
        from apps.ai_analysis import views
        vaccine = SimpleNamespace(vaccine_id="rabies", name="Rabies")
        with patch.object(views, "Vaccine") as model, patch.object(views, "get_llm") as llm:
            model.objects.filter.return_value.values.return_value = [
                {"vaccine_id": "rabies", "name": "Rabies"}
            ]
            model.objects.get.return_value = vaccine
            llm.return_value.invoke.return_value = SimpleNamespace(content=content)
            result = self.matcher.match_vaccine("Rabies")
            if result is None:
                model.objects.get.assert_not_called()
            else:
                model.objects.get.assert_called_once_with(vaccine_id="rabies", is_active=True)
            return result

    def test_string_response(self):
        self.assertEqual(self.match("rabies").vaccine_id, "rabies")

    def test_structured_response_ignores_reasoning(self):
        result = self.match([
            {"type": "reasoning", "reasoning": "ignore"},
            {"type": "text", "text": "wrong", "thought": True},
            {"type": "text", "text": "rabies"},
        ])
        self.assertEqual(result.vaccine_id, "rabies")

    def test_no_match_is_not_a_vaccination(self):
        self.assertIsNone(self.match([{"type": "text", "text": "NONE"}]))

    def test_empty_or_non_text_response_never_matches_first_vaccine(self):
        for content in ([], [{"type": "reasoning", "reasoning": "ignore"}],
                        [{"type": "text", "text": None}], "", None):
            with self.subTest(content=content):
                self.assertIsNone(self.match(content))
