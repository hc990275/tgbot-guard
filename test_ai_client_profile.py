"""Offline tests for header-only compatibility profiles and secret-safe views."""
import tempfile
from pathlib import Path
import unittest

from ai_client_profile import ClientProfiles, public_provider, validate_profile


class ClientProfileTests(unittest.TestCase):
    def test_profiles_validate_and_unknown_values_reject(self):
        for profile in ('none', 'opencode', 'codex', 'claude'):
            self.assertEqual(validate_profile(profile), profile)
        self.assertEqual(validate_profile('inherit', inherit=True), 'inherit')
        for profile in ('inherit', 'unknown', None):
            with self.assertRaises(ValueError):
                validate_profile(profile)

    def test_none_profile_preserves_original_headers(self):
        with tempfile.TemporaryDirectory(dir='/tmp/opencode' if Path('/tmp/opencode').is_dir() else None) as root:
            profiles = ClientProfiles(root)
            original = {'Authorization': 'Bearer fictional', 'User-Agent': 'test-agent', 'X-Other': 'keep'}
            self.assertEqual(profiles.headers(original, {'ua_profile': 'none'}), original)

    def test_profile_only_replaces_its_own_headers_and_session_id_is_stable(self):
        with tempfile.TemporaryDirectory(dir='/tmp/opencode' if Path('/tmp/opencode').is_dir() else None) as root:
            profiles = ClientProfiles(root)
            original = {'Authorization': 'Bearer fictional', 'User-Agent': 'old', 'x-session-id': 'old', 'X-Other': 'keep'}
            provider = {'ua_profile': 'opencode'}
            first = profiles.headers(original, provider, session='synthetic-session')
            second = profiles.headers(original, provider, session='synthetic-session')
            self.assertEqual(first, second)
            self.assertEqual(first['Authorization'], 'Bearer fictional')
            self.assertEqual(first['X-Other'], 'keep')
            self.assertEqual(first['x-session-affinity'], first['X-Session-Id'])
            self.assertNotEqual(first['X-Session-Id'], 'old')

    def test_codex_stream_header_and_public_provider_redacts_api_key(self):
        with tempfile.TemporaryDirectory(dir='/tmp/opencode' if Path('/tmp/opencode').is_dir() else None) as root:
            profiles = ClientProfiles(root)
            headers = profiles.headers({'Accept': 'application/json'}, {'ua_profile': 'codex'}, stream=True)
            self.assertEqual(headers['Accept'], 'text/event-stream')
            self.assertEqual(headers['originator'], 'codex_cli_rs')
        public = public_provider({'id': 'fixture', 'api_key': 'fictional-secret', 'model': 'fixture-model'})
        self.assertNotIn('api_key', public)
        self.assertNotIn('fictional-secret', repr(public))
        self.assertTrue(public['has_api_key'])


if __name__ == '__main__':
    unittest.main()
