"""LLM-only client compatibility headers; no body or protocol rewriting."""
import hashlib
import hmac
import json
import secrets
from pathlib import Path

PROFILES = ('none', 'opencode', 'codex', 'claude')


def validate_profile(value, inherit=False):
    if value not in PROFILES and not (inherit and value == 'inherit'):
        raise ValueError('未知 UA profile')
    return value


class ClientProfiles:
    def __init__(self, root):
        self.path = Path(root) / 'ai_client_profile.json'
        self.state = None

    def load(self):
        if self.state is None:
            if self.path.exists():
                self.state = json.loads(self.path.read_text())
            else:
                self.state = {'profile': 'none', 'seed': secrets.token_hex(32)}
                self.save('none')
        validate_profile(self.state['profile'])
        return self.state

    def save(self, profile):
        from env_config import atomic_write
        validate_profile(profile)
        state = dict(self.load()) if self.state is None else dict(self.state)
        state['profile'] = profile
        atomic_write(self.path, json.dumps(state))
        self.state = state

    def headers(self, original, provider=None, session='default', stream=False):
        state = self.load()
        profile = (provider or {}).get('ua_profile', 'inherit')
        validate_profile(profile, inherit=True)
        if profile == 'inherit':
            profile = state['profile']
        if profile == 'none':
            return dict(original)
        added = {}
        if profile == 'opencode':
            sid = 'ses_' + hmac.new(bytes.fromhex(state['seed']), str(session).encode(), hashlib.sha256).hexdigest()
            added = {'User-Agent': 'opencode/1.19.5', 'x-opencode-session-id': sid,
                     'x-session-affinity': sid, 'X-Session-Id': sid}
        elif profile == 'codex':
            added = {'User-Agent': 'codex_cli_rs/0.20.0 (Ubuntu 22.04; x86_64) vscode',
                     'originator': 'codex_cli_rs', 'OpenAI-Beta': 'responses=experimental'}
            if stream:
                added['Accept'] = 'text/event-stream'
        else:
            # This application uses OpenAI chat/completions, not Anthropic Messages.
            added = {'User-Agent': 'claude-cli/2.0.0 (external, cli)'}
        replaced = {k.lower() for k in added}
        return {**{k: v for k, v in original.items() if k.lower() not in replaced}, **added}


def public_provider(provider):
    return {**{k: v for k, v in provider.items() if k != 'api_key'},
            'has_api_key': bool(provider.get('api_key'))}
