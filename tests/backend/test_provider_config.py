import os
import unittest
from unittest.mock import patch

from backend.provider_config import validate_provider_configuration
from backend.services.feed_http import MCTS_FEEDS


class ProviderConfigurationTests(unittest.TestCase):
    def test_direct_defaults_and_explicit_official_urls(self):
        with patch.dict(os.environ, {}, clear=True):
            validate_provider_configuration()
        with patch.dict(os.environ, {
            'VEHICLES_URL': MCTS_FEEDS['vehicles'],
            'TRIP_UPDATES_URL': MCTS_FEEDS['trips'],
            'ALERTS_URL': MCTS_FEEDS['alerts'],
            'AYO_WALKING_ENABLED': '1',
            'GEOAPIFY_API_KEY': 'synthetic-test-key',
        }, clear=True):
            validate_provider_configuration()

    def test_direct_rejects_staging_and_disallowed_feed_values(self):
        for name, value in (
            ('AYO_PROVIDER_MODE', 'unrecognized'),
            ('AYO_MCTS_RELAY', '1'),
            ('AYO_WALKING_RELAY', '1'),
            ('AYO_WALKING_KEY_FILE', '/run/secrets/ayo/routing.key'),
            ('VEHICLES_URL', ''),
            ('TRIP_UPDATES_URL', 'http://mcts:8083/feeds/trips'),
            ('ALERTS_URL', 'https://example.invalid/alerts'),
        ):
            with self.subTest(name=name), patch.dict(os.environ, {name: value}, clear=True):
                with self.assertRaisesRegex(RuntimeError, name):
                    validate_provider_configuration(walking=False)

    def test_walking_requires_a_key_but_geocoding_is_independent(self):
        with patch.dict(os.environ, {'AYO_WALKING_ENABLED': '1'}, clear=True):
            with self.assertRaisesRegex(RuntimeError, 'GEOAPIFY_API_KEY'):
                validate_provider_configuration()
            validate_provider_configuration(walking=False)
        with patch.dict(os.environ, {'GEOAPIFY_API_KEY': 'synthetic-test-key'}, clear=True):
            validate_provider_configuration()

    def test_invalid_credentials_are_not_in_the_error(self):
        key = 'replace-with-secret-sentinel'
        with patch.dict(os.environ, {'GEOAPIFY_API_KEY': key}, clear=True):
            with self.assertRaisesRegex(RuntimeError, 'GEOAPIFY_API_KEY') as error:
                validate_provider_configuration()
            self.assertNotIn(key, str(error.exception))
        with patch.dict(os.environ, {'AYO_WALKING_ENABLED': 'true'}, clear=True):
            with self.assertRaisesRegex(RuntimeError, 'AYO_WALKING_ENABLED'):
                validate_provider_configuration()

    def test_explicit_staging_mode_preserves_relay_settings(self):
        with patch.dict(os.environ, {
            'AYO_PROVIDER_MODE': 'staging-relays',
            'AYO_MCTS_RELAY': '1',
            'AYO_WALKING_RELAY': '1',
            'VEHICLES_URL': '',
            'GEOAPIFY_API_KEY': '',
            'AYO_WALKING_ENABLED': '1',
        }, clear=True):
            validate_provider_configuration()
