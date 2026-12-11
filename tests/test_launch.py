import os
import unittest
from unittest.mock import patch

from launcher import azure_mapping


class MappingLaunchTests(unittest.TestCase):
    def test_existing_key_does_not_enable_live_mapping(self):
        with patch.dict(os.environ, {'AZURE_OPENAI_API_KEY': 'dummy'}, clear=True):
            azure_mapping()
            self.assertNotIn('CLAUSEWORK_LIVE_LLM', os.environ)

    def test_explicit_opt_in_pins_resource_and_deployment(self):
        with patch.dict(os.environ, {'CLAUSEWORK_AZURE_MAPPING': '1', 'AZURE_OPENAI_API_KEY': 'dummy',
                                     'CLAUSEWORK_LLM_URL': 'https://invalid.example/'}, clear=True):
            azure_mapping()
            self.assertEqual(os.environ['CLAUSEWORK_LLM_URL'], 'https://aipulseevalleaderboard.openai.azure.com/openai/v1/chat/completions')
            self.assertEqual(os.environ['CLAUSEWORK_LLM_MODEL'], 'gpt-5.6-sol')
            self.assertEqual(os.environ['CLAUSEWORK_LIVE_LLM'], '1')
            self.assertEqual(os.environ['CLAUSEWORK_LIVE_EVAL'], '1')

    def test_explicit_evaluator_opt_out_is_preserved(self):
        with patch.dict(os.environ, {'CLAUSEWORK_AZURE_MAPPING': '1', 'AZURE_OPENAI_API_KEY': 'dummy',
                                     'CLAUSEWORK_LIVE_EVAL': '0'}, clear=True):
            azure_mapping()
            self.assertEqual(os.environ['CLAUSEWORK_LIVE_EVAL'], '0')

    def test_missing_key_stops_before_enabling_live_mode(self):
        with patch.dict(os.environ, {'CLAUSEWORK_AZURE_MAPPING': '1'}, clear=True):
            with self.assertRaises(SystemExit):
                azure_mapping()
            self.assertNotIn('CLAUSEWORK_LIVE_LLM', os.environ)
