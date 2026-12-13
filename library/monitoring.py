"""Allowlist Sentry fields rather than transmitting arbitrary request/user data."""
import re


def scrub_event(event, hint):
    result = {key: value for key, value in event.items() if key in {
        'event_id', 'timestamp', 'platform', 'level', 'environment', 'release', 'sdk', 'exception', 'fingerprint'
    }}
    result.pop('fingerprint', None)
    errors = result.get('exception', {}).get('values', [])
    sanitized = []
    for error in errors:
        frames = error.get('stacktrace', {}).get('frames', [])
        sanitized.append({'type': re.sub(r'[^\w.]', '', str(error.get('type', 'Error')))[:100],
                          'value': 'Exception message redacted',
                          'stacktrace': {'frames': [{key: frame[key] for key in ('module', 'function', 'filename', 'lineno', 'in_app') if key in frame} for frame in frames]}})
    if not sanitized:
        return None
    result['exception'] = {'values': sanitized}
    return result
