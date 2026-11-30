"""Validate outbound provider settings before starting a production process."""
import os

from backend.services.feed_http import MCTS_FEEDS


def validate_provider_configuration(*, walking=True):
    mode = os.getenv('AYO_PROVIDER_MODE', 'direct')
    if mode == 'staging-relays':
        return
    if mode != 'direct':
        raise RuntimeError('AYO_PROVIDER_MODE must be direct or staging-relays')

    for flag in ('AYO_MCTS_RELAY', 'AYO_WALKING_RELAY'):
        if os.getenv(flag, '0') != '0':
            raise RuntimeError(f'{flag} must be unset or 0 in direct mode')
    if os.getenv('AYO_WALKING_KEY_FILE'):
        raise RuntimeError('AYO_WALKING_KEY_FILE is for staging relays only')

    for name, feed in (('VEHICLES_URL', 'vehicles'), ('TRIP_UPDATES_URL', 'trips'), ('ALERTS_URL', 'alerts')):
        expected = MCTS_FEEDS[feed]
        if os.getenv(name, expected) != expected:
            raise RuntimeError(f'{name} must be unset or match the official MCTS {feed} URL')

    if walking:
        enabled = os.getenv('AYO_WALKING_ENABLED', '0')
        if enabled not in ('0', '1'):
            raise RuntimeError('AYO_WALKING_ENABLED must be 0 or 1')
        key = os.getenv('GEOAPIFY_API_KEY', '')
        if key and ('replace-with' in key.lower() or any(char.isspace() for char in key)):
            raise RuntimeError('GEOAPIFY_API_KEY must be a valid server-side key')
        if enabled == '1' and not key:
            raise RuntimeError('GEOAPIFY_API_KEY is required when AYO_WALKING_ENABLED=1')
