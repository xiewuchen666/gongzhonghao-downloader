"""Persistent public article library and serial, resumable export queue."""
import hashlib
import html
import json
import os
import queue
import re
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from bs4 import BeautifulSoup, NavigableString
from account_history import public_url
from downloader import ArticleExporter, DownloadError, WechatDownloader, sanitize_filename

FORMATS = ('TXT', 'Markdown', 'HTML', 'PDF')
EXTENSIONS = {'TXT': '.txt', 'Markdown': '.md', 'HTML': '.html', 'PDF': '.pdf'}


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.tmp')
    with temp.open('w', encoding='utf-8') as stream:
        os.chmod(temp, 0o600)
        json.dump(value, stream, ensure_ascii=False, indent=2)
    temp.replace(path)


class LibraryStore:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.RLock()
        try:
            self.data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.data = {'version': 2, 'accounts': {}, 'articles': {}, 'settings': {}}
        for key in ('accounts', 'articles', 'settings'):
            self.data.setdefault(key, {})
        # Interrupted tasks become resumable, never silently counted as complete.
        for item in self.data['articles'].values():
            if item.get('status') in ('queued', 'downloading'):
                item['status'] = 'paused'
        self.save()

    def save(self):
        with self.lock:
            atomic_json(self.path, self.data)

    def settings(self):
        with self.lock:
            return dict(self.data['settings'])

    def set_setting(self, key, value):
        with self.lock:
            self.data['settings'][key] = value
            self.save()

    def sync_accounts(self, accounts):
        with self.lock:
            for account in accounts:
                biz = account.get('biz', '')
                if biz:
                    self.data['accounts'][biz] = {'biz': biz, 'name': account.get('nickname') or account.get('name') or '未命名公众号', 'effective': account.get('is_effective', False)}
            self.save()

    def accounts(self):
        with self.lock:
            return sorted((dict(a) for a in self.data['accounts'].values()), key=lambda a: a['name'])

    def merge(self, biz, articles):
        with self.lock:
            for source in articles:
                try:
                    url = public_url(source['url'])
                except (KeyError, DownloadError, ValueError):
                    continue
                identity = hashlib.sha256(url.encode()).hexdigest()[:24]
                old = self.data['articles'].get(identity, {})
                self.data['articles'][identity] = dict(old, id=identity, biz=biz, url=url,
                    title=str(source.get('title') or old.get('title') or '公众号文章'),
                    published=int(source.get('published') or 0), status=old.get('status', 'pending'))
            self.save()

    def add_urls(self, urls):
        self.merge('links', [{'url': url, 'title': '待解析文章', 'published': 0} for url in urls])
        identities = {hashlib.sha256(public_url(url).encode()).hexdigest()[:24] for url in urls}
        return [item for item in self.articles() if item['id'] in identities]

    def articles(self, biz=None):
        with self.lock:
            items = [dict(v) for v in self.data['articles'].values() if biz is None or v['biz'] == biz]
            for item in items:
                if item.get('status') == 'done' and not self.complete(item, item.get('formats') or []):
                    item['status'] = 'missing'
            return sorted(items, key=lambda x: x.get('published', 0), reverse=True)

    @staticmethod
    def complete(item, formats):
        outputs = item.get('outputs') or {}
        if not formats or not all(fmt in outputs and Path(outputs[fmt]).is_file() and Path(outputs[fmt]).stat().st_size > 0 for fmt in formats):
            return False
        if any(fmt in formats for fmt in ('Markdown', 'HTML')) and any(not Path(path).is_file() for path in item.get('image_files', [])):
            return False
        if '图片' in formats:
            try:
                files = json.loads(Path(outputs['图片']).read_text())
                return bool(files) and all(Path(x).is_file() for x in files)
            except (OSError, ValueError): return False
        return True

    def update(self, identity, **fields):
        with self.lock:
            self.data['articles'][identity].update(fields, updated=time.time())
            self.save()


def markdown_document(article, content):
    soup = BeautifulSoup(content, 'html.parser')
    def render(node):
        if isinstance(node, NavigableString):
            return str(node)
        name = node.name
        if name in ('script', 'style', 'iframe'):
            return ''
        children = ''.join(render(child) for child in node.children)
        if name == 'img':
            return '\n\n![' + str(node.get('alt', '')).replace(']', '') + '](' + str(node.get('src', '')) + ')\n\n'
        if name == 'br': return '\n'
        if name in ('strong', 'b'): return '**' + children + '**'
        if name in ('em', 'i'): return '*' + children + '*'
        if name == 'a' and node.get('href', '').startswith(('https://', 'http://')): return '[' + children + '](' + node['href'] + ')'
        if name in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6'): return '\n\n' + '#' * int(name[1]) + ' ' + children + '\n\n'
        if name == 'li': return '\n- ' + children.strip()
        if name in ('p', 'section', 'div', 'blockquote', 'ul', 'ol', 'tr'): return '\n\n' + children + '\n\n'
        return children
    body = re.sub(r'\n[ \t]+', '\n', ''.join(render(n) for n in soup.children))
    body = re.sub(r'\n{3,}', '\n\n', body).strip()
    meta = ' | '.join(str(article.get(k) or '') for k in ('account_name', 'publish_time')).strip(' |')
    return '# ' + article['title'] + '\n\n' + meta + '\n\n' + body + '\n'


class DownloadQueue:
    def __init__(self, store, output_dir, notify=lambda: None, log=lambda text: None, engine=None, client_factory=WechatDownloader):
        self.store, self.output_dir, self.notify, self.log = store, Path(output_dir), notify, log
        self.engine, self.client_factory = engine, client_factory
        self.pending = queue.Queue()
        self.active_ids = set()
        self.lock = threading.Lock()
        self.paused = threading.Event()
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._work, daemon=True, name='article-exports')
        self.thread.start()

    def enqueue(self, items, formats):
        formats = [fmt for fmt in (*FORMATS, '图片') if fmt in formats]
        if not formats: raise DownloadError('请至少选择一种保存格式。')
        added = skipped = 0
        with self.lock:
            for item in items:
                if item['id'] in self.active_ids or self.store.complete(item, formats):
                    skipped += 1
                    continue
                self.active_ids.add(item['id'])
                self.store.update(item['id'], status='queued', error='', requested_formats=formats)
                self.pending.put((dict(item), formats, self.output_dir))
                added += 1
        self.notify()
        return added, skipped

    def _work(self):
        while not self.stopped.is_set():
            try: job = self.pending.get(timeout=.2)
            except queue.Empty: continue
            item, formats, output = job
            while self.paused.is_set() and not self.stopped.wait(.2): pass
            if self.stopped.is_set():
                self.store.update(item['id'], status='paused')
                self.pending.task_done()
                break
            self.store.update(item['id'], status='downloading', error='')
            self.notify()
            try:
                changes = self.export(item, formats, output)
                self.store.update(item['id'], status='done', error='', **changes)
                self.log('已保存：' + changes['title'])
            except Exception as exc:
                from account_history import redact
                reason = redact(str(exc)) if isinstance(exc, DownloadError) else '下载未完成，请检查网络连接后重试。'
                self.store.update(item['id'], status='failed', error=reason)
                self.log('下载失败：' + item['title'] + ' · ' + reason)
            finally:
                with self.lock: self.active_ids.discard(item['id'])
                self.pending.task_done()
                self.notify()
            self.stopped.wait(1)

    def export(self, item, formats, output):
        client = self.client_factory()
        exporter = ArticleExporter(log=lambda message: None)
        try:
            url = item['url']
            if self.engine:
                url = self.engine.authenticate(client, item.get('biz'), url)
            article = client.parse_article(item['url'], client.fetch_article(url))
            if article.get('unsupported_media'):
                raise DownloadError('这篇包含暂未支持的音视频内容，未计作完整下载。')
            account = next((a['name'] for a in self.store.accounts() if a['biz'] == item.get('biz')), article.get('account_name') or '链接下载')
            directory = output / sanitize_filename(account) / (sanitize_filename(article['title']) + '-' + item['id'][:8])
            directory.mkdir(parents=True, exist_ok=True)
            outputs = dict(item.get('outputs') or {})
            need_assets = any(fmt in formats for fmt in ('Markdown', 'HTML', 'PDF', '图片'))
            content = article['content_html']
            if need_assets:
                images = directory / 'images'
                images.mkdir(exist_ok=True)
                localized = exporter.download_article_images(client, item['url'], article, images)
                if len(localized) != len(article['image_items']):
                    raise DownloadError('部分图片未能保存，请重试；本篇未计作完整下载。')
                content = exporter.replace_html_image_sources(item['url'], content, localized)
            basename = sanitize_filename(article['title'])
            for fmt in formats:
                if fmt == '图片':
                    if not article['image_items']:
                        raise DownloadError('这篇文章没有可下载的图片。')
                    manifest = directory / '图片清单.json'
                    atomic_json(manifest, [str(directory / file) for file in localized.values()])
                    outputs[fmt] = str(manifest)
                    continue
                target = directory / (basename + EXTENSIONS[fmt])
                if fmt == 'PDF':
                    absolute = exporter.make_html_image_sources_absolute(content, directory)
                    exporter.export_pdf_from_html(exporter.build_pdf_html(dict(article, css_links=[], styles=[]), absolute), target)
                else:
                    if fmt == 'TXT':
                        result = exporter.build_plain_text(article, allow_image_only=len(formats) > 1 and need_assets).replace('正文.html', 'HTML 文件')
                    elif fmt == 'Markdown':
                        result = markdown_document(article, content)
                    else:
                        result = exporter.build_pdf_html(dict(article, css_links=[], styles=[]), content)
                        policy = '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src \'self\' data:; style-src \'unsafe-inline\';">'
                        result = result.replace('<meta charset="utf-8">', '<meta charset="utf-8">' + policy)
                    temp = target.with_suffix(target.suffix + '.tmp')
                    temp.write_text(result, encoding='utf-8')
                    temp.replace(target)
                outputs[fmt] = str(target)
            changes = {'title': article['title'], 'outputs': outputs, 'formats': sorted(outputs), 'directory': str(directory)}
            if need_assets:
                changes.update(image_count=len(article['image_items']), image_files=[str(directory / file) for file in localized.values()])
            return changes
        finally:
            client.session.close()

    @property
    def busy(self):
        with self.lock: return bool(self.active_ids)

    def close(self):
        self.stopped.set()
        # Leave current export enough time to finish before closing the app.
        self.thread.join(timeout=100)
        if self.thread.is_alive():
            raise DownloadError('当前文章仍在收尾，请稍候再退出。')
        with self.lock:
            for identity in self.active_ids:
                self.store.update(identity, status='paused')
            self.active_ids.clear()
