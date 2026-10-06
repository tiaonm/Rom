"""Standalone V2 public search: explicit consent, fixed providers, bounded IO, evidence.

No dependency on a V1 server, browser automation, cloud model, or shell runner.
Search permission never enables network access inside a coding sandbox.
"""
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import threading
import time
from urllib.parse import urlencode, urlsplit
import xml.etree.ElementTree as ET

import requests

PROVIDERS = {
    'bing': ('Bing 新闻', 'https://www.bing.com/news/search'),
    'google': ('Google 新闻', 'https://news.google.com/rss/search'),
}
MAX_RESPONSE_BYTES = 1024 * 1024

class SearchDenied(ValueError):
    pass

def public_link(value):
    try:
        url = urlsplit(value)
        if url.scheme != 'https' or not url.hostname or url.username or url.password:
            return False
        if url.hostname.lower() == 'localhost' or url.hostname.lower().endswith(('.localhost', '.local')):
            return False
        try:
            return ipaddress.ip_address(url.hostname).is_global
        except ValueError:
            return '.' in url.hostname
    except ValueError:
        return False

class NetworkSearchService:
    def __init__(self, root_provider, *, clock=time.time, transport=None):
        self.root_provider = root_provider
        self.clock = clock
        self.boot_time = clock()
        self.transport = transport
        self.permissions = {}
        self.lock = threading.RLock()

    def status(self, session_id):
        with self.lock:
            permission = self.permissions.get(session_id)
            if permission and permission['expires_at'] > self.clock():
                return {'granted': True, **permission}
            self.permissions.pop(session_id, None)
            return {'granted': False, 'provider': None, 'expires_at': None}

    def grant(self, session_id, provider, confirmed):
        if confirmed is not True or provider not in PROVIDERS:
            raise SearchDenied('请明确确认搜索服务与关键词外发；授权仅作用于公开搜索')
        with self.lock:
            self.permissions[session_id] = {'provider': provider, 'expires_at': self.clock() + 900}
            return self.status(session_id)

    def revoke(self, session_id):
        with self.lock:
            self.permissions.pop(session_id, None)
            return self.status(session_id)

    def _path(self, request_id):
        if not re.fullmatch(r'[a-f0-9]{32}', request_id):
            raise SearchDenied('搜索请求标识无效')
        return Path(self.root_provider()) / (request_id + '.json')

    def _save(self, record):
        path = self._path(record['task_id'])
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(record, ensure_ascii=False), encoding='utf-8')
        temporary.replace(path)

    def _fetch(self, url):
        if self.transport:
            return self.transport(url)
        # Providers are fixed. Redirects and environment credentials are never forwarded.
        with requests.Session() as session:
            session.trust_env = False
            with session.get(url, timeout=(3, 8), allow_redirects=False, stream=True,
                             headers={'User-Agent': 'XingShu-V2-PublicSearch/1.0'}) as response:
                if response.status_code != 200:
                    raise RuntimeError(f'搜索源返回 HTTP {response.status_code}')
                chunks = []; size = 0; started = time.monotonic()
                for chunk in response.iter_content(16384):
                    size += len(chunk)
                    if size > MAX_RESPONSE_BYTES or time.monotonic() - started > 12:
                        raise RuntimeError('搜索响应超出大小或时间预算')
                    chunks.append(chunk)
                return b''.join(chunks)

    def search(self, session_id, *, query, provider, confirmed, request_id):
        query = query.strip()
        if confirmed is not True or not (1 <= len(query) <= 300) or provider not in PROVIDERS:
            raise SearchDenied('请确认 1–300 字的搜索关键词和搜索源')
        binding = hashlib.sha256(json.dumps([session_id, query, provider]).encode()).hexdigest()
        with self.lock:
            permission = self.status(session_id)
            if not permission['granted'] or permission['provider'] != provider:
                raise SearchDenied('公开搜索尚未授权、授权已过期或搜索源已改变，请重新确认')
            path = self._path(request_id)
            if path.exists():
                previous = json.loads(path.read_text(encoding='utf-8'))
                if previous['binding'] != binding:
                    raise SearchDenied('同一请求标识不能更改搜索范围')
                if previous['status'] == 'running':
                    raise SearchDenied('该搜索请求已提交，不会重复联网；请查看执行记录')
                return {k: v for k, v in previous.items() if k != 'binding'}
            record = {'task_id': request_id, 'tool': 'network.public_search', 'provider': provider,
                      'status': 'running', 'started_at': self.clock(), 'finished_at': None,
                      'binding': binding, 'query_sha256': hashlib.sha256(query.encode()).hexdigest(),
                      'items': [], 'message': '正在向已确认的搜索服务发送关键词', 'verified': False}
            self._save(record)  # No outbound request if evidence cannot be persisted.
        name, base = PROVIDERS[provider]
        parameters = {'q': query, 'format': 'rss', 'mkt': 'zh-CN'} if provider == 'bing' else {
            'q': query, 'hl': 'zh-CN', 'gl': 'CN', 'ceid': 'CN:zh-Hans'}
        try:
            raw = self._fetch(base + '?' + urlencode(parameters))
            if len(raw) > MAX_RESPONSE_BYTES or re.search(br'<!\s*(DOCTYPE|ENTITY)', raw, re.I):
                raise RuntimeError('搜索返回内容不符合 XML 安全约束')
            tree = ET.fromstring(raw)
            seen = set()
            for item in tree.findall('./channel/item'):
                link = (item.findtext('link') or '').strip()
                title = (item.findtext('title') or '').strip()
                if not public_link(link) or not title or link in seen:
                    continue
                seen.add(link)
                record['items'].append({'title': title[:500], 'link': link[:2048],
                    'source': (item.findtext('source') or name)[:200],
                    'published': (item.findtext('pubDate') or '未提供发布时间')[:100]})
                if len(record['items']) == 10: break
            record.update(status='completed' if record['items'] else 'no_results',
                          message=f'已读取 {len(record["items"])} 条来源结果；未验证新闻事实或打开网页',
                          response_sha256=hashlib.sha256(raw).hexdigest(), verified=True)
        except Exception as exc:
            # Never turn an exception or cached old task into successful search evidence.
            record.update(status='failed', message='搜索源不可用或返回内容无效：' + type(exc).__name__,
                          error_type=type(exc).__name__)
        record['finished_at'] = self.clock()
        with self.lock:
            self._save(record)
        return {k: v for k, v in record.items() if k != 'binding'}

    def recent_records(self, limit=100):
        root = Path(self.root_provider())
        if not root.exists(): return []
        paths = sorted(root.glob('*.json'), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
        records = [json.loads(path.read_text(encoding='utf-8')) for path in paths]
        for record in records:
            if record['status'] == 'running' and record['started_at'] < self.boot_time:
                record.update(status='interrupted', message='后端已重启；旧搜索未重放，结果未知')
        return records
