"""Ordered provider selection with bounded, process-local failure cooldowns."""
import time
from urllib.parse import urlsplit


def validate_order(order, providers):
    if not isinstance(order, list) or not 1 <= len(order) <= 3:
        raise ValueError('请选择主用及最多两个备用服务商')
    if any(not isinstance(pid, str) for pid in order) or len(set(order)) != len(order):
        raise ValueError('服务商不能重复')
    by_id = {p.get('id'): p for p in providers}
    for pid in order:
        p = by_id.get(pid, {})
        url = urlsplit(p.get('base_url', ''))
        if not p.get('api_key') or not p.get('model') or url.scheme not in ('https', 'http') or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError('所选服务商不存在或缺少有效地址、密钥、模型，请先保存服务商配置')
    return list(order)


class Failover:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.cooldowns = {}

    def candidates(self, config):
        providers = {p.get('id'): dict(p) for p in config.get('ai_providers', [])}
        active = config.get('active_provider_id', '')
        primary = dict(providers.get(active, {}))
        primary.update(id=active or 'primary', base_url=config.get('ai_base_url', ''),
                       api_key=config.get('ai_api_key', ''), model=config.get('ai_model', ''))
        chain = [primary]
        for pid in config.get('ai_fallback_order', []):
            if pid != active and pid in providers and len(chain) < 3:
                if not any(p['id'] == pid for p in chain):
                    chain.append(providers[pid])
        chain = [p for p in chain if all(p.get(k) for k in ('base_url', 'api_key', 'model'))]
        ready = [p for p in chain if self.cooldowns.get(p['id'], 0) <= self.clock()]
        # If every provider is cooling down, probe only the first due for recovery.
        return ready or sorted(chain, key=lambda p: self.cooldowns.get(p['id'], 0))[:1]

    def failed(self, provider):
        self.cooldowns[provider['id']] = self.clock() + 60

    def succeeded(self, provider):
        self.cooldowns.pop(provider['id'], None)
