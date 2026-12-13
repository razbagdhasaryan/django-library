import unittest
from library.monitoring import scrub_event


class MonitoringTests(unittest.TestCase):
    def test_sensitive_fields_are_not_forwarded(self):
        event = {'request': {'url': '/private?secret=abc', 'headers': {'Authorization': 'token'}},
                 'user': {'email': 'private@example.test'}, 'extra': {'secret': 'abc'},
                 'exception': {'values': [{'type': 'ValueError', 'value': 'private@example.test',
                                           'stacktrace': {'frames': [{'function': 'work', 'lineno': 5, 'vars': {'token': 'abc'}, 'context_line': 'password'}]}}]}}
        result = scrub_event(event, {})
        serialized = str(result)
        for value in ['private@example.test', 'secret=abc', 'Authorization', 'token', 'password']:
            self.assertNotIn(value, serialized)
        self.assertIn('ValueError', serialized)
        self.assertIn('work', serialized)

    def test_nonexception_dropped(self):
        self.assertIsNone(scrub_event({'message': 'private'}, {}))
