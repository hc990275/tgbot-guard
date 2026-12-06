""".env configuration; JSON files hold learning samples and runtime state only."""
import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
from urllib.parse import urlsplit

from ad_rules import load_rules, validate_rules, load_policy, validate_policy

DEFAULT_WHITELIST = []
DEFAULT_KEYWORDS = []

FIELDS = {
    'promo_links_enabled': ('PROMO_LINKS_ENABLED', False, bool),
    'promo_links': ('PROMO_LINKS', [], list),
    'bot_token': ('BOT_TOKEN', '', str),
    'ai_api_key': ('AI_API_KEY', '', str),
    'ai_base_url': ('AI_BASE_URL', 'https://api.995677.xyz/v1', str),
    'ai_model': ('AI_MODEL', 'gemini-3.8-flash-medium', str),
    'admin_tg_id': ('ADMIN_TG_ID', 5153827615, int),
    'web_password': ('ADMIN_PASSWORD', '', str),
    'web_secret': ('WEB_SECRET', '', str),
    'port': ('SERVER_PORT', 8080, int),
    'public_url': ('PUBLIC_URL', '', str),
    'mute_seconds': ('MUTE_SECONDS', 300, int),
    'challenge_timeout': ('CHALLENGE_TIMEOUT_SECONDS', 120, int),
    'god_sync_interval': ('GOD_SYNC_INTERVAL', 360, int),
    'notice_ttl': ('NOTICE_TTL', 30, int),
    'profile_ttl': ('PROFILE_TTL', 21600, int),
    'allow_member_forwards': ('ALLOW_MEMBER_FORWARDS', True, bool),
    'block_non_member_forwards': ('BLOCK_NON_MEMBER_FORWARDS', True, bool),
    'delete_forwards': ('DELETE_FORWARDS', False, bool),
    'allow_pure_sticker': ('ALLOW_PURE_STICKER', False, bool),
    'image_review': ('IMAGE_REVIEW', True, bool),
    'image_review_per_minute': ('IMAGE_REVIEW_PER_MINUTE', 20, int),
    'log_channel': ('LOG_CHANNEL', '@s5ggjqr', str),
    'check_avatar': ('CHECK_AVATAR', True, bool),
    'ai_timeout': ('AI_TIMEOUT', 20, int),
    'ai_retries': ('AI_RETRIES', 1, int),
    'log_enabled': ('LOG_ENABLED', False, bool),
    'reload_seconds': ('ENV_RELOAD_SECONDS', 2, int),
    'keywords': ('AD_KEYWORDS', DEFAULT_KEYWORDS, list),
    'whitelist_keywords': ('WHITELIST_KEYWORDS', DEFAULT_WHITELIST, list),
    'trusted': ('TRUSTED_USERS', [], list),
}

def atomic_write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, str):
        text = text.encode('utf-8', errors='replace').decode('utf-8', errors='replace')
    fd, temp = tempfile.mkstemp(prefix='.' + path.name, dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', errors='replace') as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.chmod(temp, 0o600)
        except Exception:
            pass
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            try:
                os.unlink(temp)
            except Exception:
                pass


def read_env(text):
    result = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#'): continue
        if line.startswith('export '): line = line[7:].lstrip()
        if '=' not in line: raise ValueError('env format')
        key, value = line.split('=', 1)
        key, value = key.strip(), value.strip()
        if not key.replace('_', '').isalnum(): raise ValueError('env key')
        if value.startswith('"'):
            try:
                value = json.loads(value)
            except Exception:
                value = value.strip('"')
        elif value.startswith("'"):
            if not value.endswith("'"): raise ValueError('env quote')
            value = value[1:-1]
        else:
            value = value.split(' #', 1)[0].rstrip()
        if not isinstance(value, str): raise ValueError('env string')
        result[key] = value
    return result


def convert(value, typ):
    if typ is str: return str(value).strip()
    if typ is bool:
        if isinstance(value, bool): return value
        s = str(value).lower()
        if s not in ('true','false','1','0','yes','no','on','off'):
            raise ValueError('boolean')
        return s in ('true','1','yes','on')
    if typ is list:
        if isinstance(value, list): return value
        if not value: return []
        try:
            obj = json.loads(value)
            if not isinstance(obj, list): return []
            return obj
        except Exception:
            return []
    return typ(value)


def api_root(url):
    url = url.rstrip('/')
    for suffix in ('/chat/completions', '/responses', '/models'):
        if url.endswith(suffix): url = url[:-len(suffix)]
    return url


class EnvSettings:
    def __init__(self, root):
        self.root = Path(root)
        self.path = self.root / '.env'
        self.db = self.root / 'ad_library.json'
        self.signature = None
        self.current = {}

    def load(self):
        text = self.path.read_text('utf-8') if self.path.exists() else ''
        raw = read_env(text) if text else {}
        result = {}
        for field, (key, default, typ) in FIELDS.items():
            value = os.environ.get(key, raw.get(key, default)) if key == 'SERVER_PORT' else raw.get(key, os.environ.get(key, default))
            result[field] = convert(value, typ)
            
        # 兼容读取 bot_config.json 兜底
        bcfg_path = self.root / 'bot_config.json'
        bcfg = {}
        if bcfg_path.exists():
            try:
                bcfg = json.loads(bcfg_path.read_text('utf-8'))
            except Exception:
                bcfg = {}
                
        # AI 模型与凭据强互补兜底：若 .env 缺失或为空，优先从 bot_config.json 继承
        if (not raw.get('AI_MODEL') or not str(result.get('ai_model', '')).strip()) and bcfg.get('ai_model'):
            result['ai_model'] = str(bcfg['ai_model']).strip()
        if not result.get('ai_model'):
            result['ai_model'] = 'gemini-3.8-flash-medium'
            
        if (not raw.get('BOT_TOKEN') or not str(result.get('bot_token', '')).strip()) and bcfg.get('bot_token'):
            result['bot_token'] = str(bcfg['bot_token']).strip()
        if (not raw.get('AI_API_KEY') or not str(result.get('ai_api_key', '')).strip()) and bcfg.get('ai_api_key'):
            result['ai_api_key'] = str(bcfg['ai_api_key']).strip()
        if (not raw.get('AI_BASE_URL') or not str(result.get('ai_base_url', '')).strip()) and bcfg.get('ai_base_url'):
            result['ai_base_url'] = str(bcfg['ai_base_url']).strip()
        if (not raw.get('ADMIN_TG_ID') or not result.get('admin_tg_id')) and bcfg.get('admin_tg_id'):
            try:
                result['admin_tg_id'] = int(bcfg['admin_tg_id'])
            except Exception:
                pass

        # 保留多服务商管理池与主用 ID，避免启动或 .env 热重载时丢失
        providers = bcfg.get('ai_providers')
        if isinstance(providers, list):
            result['ai_providers'] = copy.deepcopy(providers)
        else:
            result['ai_providers'] = []
        active_pid = str(bcfg.get('active_provider_id') or '').strip()
        if not active_pid and result['ai_providers']:
            active_pid = str(result['ai_providers'][0].get('id') or '').strip()
        result['active_provider_id'] = active_pid or 'cpa'
        order = bcfg.get('ai_fallback_order', [])
        result['ai_fallback_order'] = list(order) if isinstance(order, list) else []

        for field in ('port', 'mute_seconds', 'challenge_timeout', 'notice_ttl', 'profile_ttl', 'ai_timeout', 'reload_seconds'):
            if result.get(field, 1) < 1: raise ValueError('positive parameter')
        if result['port'] > 65535 or result['ai_retries'] not in range(4): raise ValueError('range')
        result['ai_base_url'] = api_root(result['ai_base_url'])
        result['web_secret'] = result['web_secret'] or __import__('secrets').token_hex(32)
        url = urlsplit(result['ai_base_url'])
        if url.scheme not in ('https','http') or not url.hostname or url.username or url.password:
            raise ValueError('AI URL')
        if result['public_url']:
            pub = urlsplit(result['public_url'])
            if pub.scheme not in ('http','https') or not pub.hostname or pub.username or pub.password:
                raise ValueError('public URL')
        # 过滤并清洗违规短语库
        raw_kw = [str(s).strip() for s in result.get('keywords', []) if isinstance(s, str) and len(str(s).strip()) >= 2]
        result['keywords'] = raw_kw
            
        # 信任名单双向合并
        env_trusted = [int(i) for i in result.get('trusted', []) if str(i).isdigit()]
        file_trusted = []
        trusted_file = self.root / 'trusted.json'
        if trusted_file.exists():
            try:
                stored = json.loads(trusted_file.read_text('utf-8'))
                if isinstance(stored, list):
                    file_trusted = [int(i) for i in stored if str(i).isdigit()]
            except Exception:
                pass
        result['trusted'] = list(dict.fromkeys(env_trusted + file_trusted))

        # An existing JSON library is authoritative, including an intentionally empty list.
        ad_kw_file = self.root / 'ad_keywords.json'
        if ad_kw_file.exists():
            stored = json.loads(ad_kw_file.read_text('utf-8'))
            if not isinstance(stored, list):
                raise ValueError('广告词库必须是列表')
            result['keywords'] = list(dict.fromkeys(k.strip() for k in stored
                                                  if isinstance(k, str) and len(k.strip()) >= 2))
        else:
            result['keywords'] = list(dict.fromkeys(raw_kw))
        result['ad_rules'] = load_rules(self.root)
        result['ad_policy'] = load_policy(self.root)

        whitelist_file = self.root / 'whitelist_keywords.json'
        if whitelist_file.exists():
            stored = json.loads(whitelist_file.read_text('utf-8'))
            if not isinstance(stored, list):
                raise ValueError('白名单词库必须是列表')
            result['whitelist_keywords'] = [v.strip() for v in stored if isinstance(v, str) and v.strip()]

        # 违规昵称库与简介库加载
        name_kw = []
        name_kw_file = self.root / 'name_keywords.json'
        if name_kw_file.exists():
            try:
                stored = json.loads(name_kw_file.read_text('utf-8'))
                if isinstance(stored, list):
                    name_kw = [str(k).strip() for k in stored if str(k).strip()]
            except Exception:
                pass
        result['name_keywords'] = name_kw

        bio_kw = []
        bio_kw_file = self.root / 'bio_keywords.json'
        if bio_kw_file.exists():
            try:
                stored = json.loads(bio_kw_file.read_text('utf-8'))
                if isinstance(stored, list):
                    bio_kw = [str(k).strip() for k in stored if str(k).strip()]
            except Exception:
                pass
        result['bio_keywords'] = bio_kw

        # AI 学习沉淀库
        phrases = []
        if self.db.exists():
            try:
                db_data = json.loads(self.db.read_text('utf-8'))
                if isinstance(db_data, dict):
                    phrases = [str(p).strip() for p in db_data.get('phrases', []) if str(p).strip()]
            except Exception:
                phrases = []
        result['phrases'] = phrases
        
        self.current = result
        self.signature = hashlib.sha256(text.encode()).hexdigest()
        return copy.deepcopy(result)

    def changed(self):
        text = self.path.read_text('utf-8') if self.path.exists() else ''
        return hashlib.sha256(text.encode()).hexdigest() != self.signature

    def save(self, cfg):
        if 'ad_policy' in cfg:
            validated_policy = validate_policy(cfg['ad_policy'])
        if 'ad_rules' in cfg:
            validated_rules = validate_rules(cfg['ad_rules'])
        lines = ['# Telegram moderation configuration. Keep this file private.',
                 '# File edits reload automatically; Pterodactyl SERVER_PORT has priority.']
        for field, (key, default, typ) in FIELDS.items():
            value = cfg.get(field, default)
            if typ is list: value = json.dumps(value, ensure_ascii=False)
            elif typ is bool: value = 'true' if value else 'false'
            else: value = str(value)
            lines.append(key + '=' + json.dumps(value, ensure_ascii=False))
            
        # Validate before replacing the current file
        for field, (_, _, typ) in FIELDS.items():
            convert(cfg.get(field, FIELDS[field][1]), typ)
            
        if 'ad_policy' in cfg:
            atomic_write(self.root / 'ad_policy.json', json.dumps(validated_policy, ensure_ascii=False, indent=2))
        if 'ad_rules' in cfg:
            atomic_write(self.root / 'ad_rules.json', json.dumps(validated_rules, ensure_ascii=False, indent=2))
        atomic_write(self.path, '\n'.join(lines) + '\n')
        
        if 'phrases' in cfg:
            atomic_write(self.db, json.dumps({'phrases': cfg.get('phrases', [])}, ensure_ascii=False, indent=2))
            
        # 同步持久化违规短语库、白名单与信任名单
        atomic_write(self.root / 'ad_keywords.json', json.dumps(cfg.get('keywords', []), ensure_ascii=False, indent=2))
        atomic_write(self.root / 'whitelist_keywords.json', json.dumps(cfg.get('whitelist_keywords', []), ensure_ascii=False, indent=2))
        atomic_write(self.root / 'trusted.json', json.dumps(cfg.get('trusted', []), ensure_ascii=False, indent=2))
        if 'name_keywords' in cfg:
            atomic_write(self.root / 'name_keywords.json', json.dumps(cfg.get('name_keywords', []), ensure_ascii=False, indent=2))
        if 'bio_keywords' in cfg:
            atomic_write(self.root / 'bio_keywords.json', json.dumps(cfg.get('bio_keywords', []), ensure_ascii=False, indent=2))
        
        # 同步持久化 bot_config.json
        bcfg_path = self.root / 'bot_config.json'
        try:
            bcfg = {}
            if bcfg_path.exists():
                try:
                    bcfg = json.loads(bcfg_path.read_text('utf-8'))
                except Exception:
                    bcfg = {}
            bcfg['bot_token'] = cfg.get('bot_token', bcfg.get('bot_token', ''))
            bcfg['ai_api_key'] = cfg.get('ai_api_key', bcfg.get('ai_api_key', ''))
            bcfg['ai_base_url'] = cfg.get('ai_base_url', bcfg.get('ai_base_url', 'https://api.995677.xyz/v1'))
            bcfg['ai_model'] = cfg.get('ai_model', bcfg.get('ai_model', 'gemini-3.8-flash-medium'))
            bcfg['admin_tg_id'] = cfg.get('admin_tg_id', bcfg.get('admin_tg_id', 5153827615))
            if isinstance(cfg.get('ai_providers'), list) and cfg.get('ai_providers'):
                bcfg['ai_providers'] = cfg['ai_providers']
            if cfg.get('active_provider_id'):
                bcfg['active_provider_id'] = cfg['active_provider_id']
            if 'ai_fallback_order' in cfg:
                bcfg['ai_fallback_order'] = cfg['ai_fallback_order']
            atomic_write(bcfg_path, json.dumps(bcfg, ensure_ascii=False, indent=2))
        except Exception:
            raise  # Report persistence failures instead of claiming settings were saved.
            
        self.current = copy.deepcopy(cfg)
        self.signature = hashlib.sha256(self.path.read_bytes()).hexdigest()
