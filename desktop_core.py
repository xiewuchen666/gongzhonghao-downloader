"""Persistent public article library and serial, resumable export queue."""
import hashlib
import html
import json
import os
import queue
import re
import stat
import threading
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup, NavigableString
from account_history import SHANGHAI_TZ, public_url
from downloader import (
    ArticleExporter, DownloadError, WechatDownloader, article_directory_name,
    content_kind_from_show_type, format_article_stats, format_publish_time, sanitize_filename,
)

FORMATS = ('TXT', 'Markdown', 'HTML', 'PDF')
COMMENT_FORMATS = ('留言MD', '留言Excel')
ALL_FORMATS = (*FORMATS, '图片', *COMMENT_FORMATS)
EXTENSIONS = {
    'TXT': '.txt',
    'Markdown': '.md',
    'HTML': '.html',
    'PDF': '.pdf',
    '留言MD': '留言.md',
    '留言Excel': '留言.xlsx',
}


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.tmp')
    with temp.open('w', encoding='utf-8') as stream:
        if os.name != 'nt':
            os.chmod(temp, 0o600)
        json.dump(value, stream, ensure_ascii=False, indent=2)
    temp.replace(path)


class LibraryStore:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.RLock()
        self._write_lock = threading.RLock()
        try:
            self.data = json.loads(self.path.read_text(encoding='utf-8'))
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
        # Serialize writes while allowing UI readers to copy the in-memory index.
        with self._write_lock:
            self._write_pending = True
            atomic_json(self.path, self.data)
            self._write_pending = False

    def settings(self):
        with self.lock:
            return dict(self.data['settings'])

    def set_setting(self, key, value):
        with self._write_lock:
            with self.lock:
                self.data['settings'][key] = value
            self.save()

    def sync_accounts(self, accounts):
        with self._write_lock:
            changed = False
            with self.lock:
                for account in accounts:
                    biz = account.get('biz', '')
                    if not biz:
                        continue
                    entry = {
                        'biz': biz,
                        'name': account.get('nickname') or account.get('name') or '未命名公众号',
                        'effective': account.get('is_effective', False),
                    }
                    if self.data['accounts'].get(biz) != entry:
                        self.data['accounts'][biz] = entry
                        changed = True
            if changed or self._write_pending:
                self.save()

    def accounts(self):
        with self.lock:
            return sorted((dict(a) for a in self.data['accounts'].values()), key=lambda a: a['name'])

    def article_counts(self) -> Counter[str]:
        with self.lock:
            return Counter(item['biz'] for item in self.data['articles'].values())

    def delete_account(self, biz, remove_articles=True):
        """从本地文章库移除公众号及其文章索引（保留磁盘上已下载的文件）。"""
        self.delete_accounts([biz], remove_articles=remove_articles)

    def delete_accounts(self, bizs, remove_articles=True):
        """批量从本地文章库移除多个公众号及其文章索引（仅写盘一次，保留磁盘文件）。"""
        targets = {str(b) for b in (bizs or ()) if b}
        if not targets:
            return
        with self._write_lock:
            with self.lock:
                for biz in targets:
                    self.data['accounts'].pop(biz, None)
                if remove_articles:
                    self.data['articles'] = {
                        aid: item for aid, item in self.data['articles'].items() if item.get('biz') not in targets
                    }
                if self.data['settings'].get('selected_biz') in targets:
                    self.data['settings'].pop('selected_biz', None)
            self.save()

    def merge(self, biz, articles):
        with self._write_lock:
            changed = False
            with self.lock:
                for source in articles:
                    try:
                        url = public_url(source['url'])
                    except (KeyError, DownloadError, ValueError):
                        continue
                    identity = hashlib.sha256(url.encode()).hexdigest()[:24]
                    old = self.data['articles'].get(identity, {})
                    old_biz = old.get('biz')
                    effective_biz = old_biz if (biz == 'links' and old_biz and old_biz != 'links') else biz
                    raw_title = str(source.get('title') or '').strip()
                    old_title = str(old.get('title') or '').strip()
                    if raw_title and not (raw_title == '待解析文章' and old_title and old_title != '待解析文章'):
                        title = raw_title
                    else:
                        title = old_title or raw_title or '公众号文章'
                    published = int(source.get('published') or 0) or int(old.get('published') or 0)
                    entry = dict(
                        old,
                        id=identity,
                        biz=effective_biz,
                        url=url,
                        title=title,
                        published=published,
                        status=old.get('status', 'pending'),
                    )
                    content_kind = content_kind_from_show_type(source.get('item_show_type'))
                    if content_kind:
                        entry['content_kind'] = content_kind
                    if entry != old:
                        self.data['articles'][identity] = entry
                        changed = True
            if changed or self._write_pending:
                self.save()

    def add_urls(self, urls):
        urls = [public_url(url) for url in urls]
        self.merge('links', [{'url': url, 'title': '待解析文章', 'published': 0} for url in urls])
        identities = dict.fromkeys(hashlib.sha256(url.encode()).hexdigest()[:24] for url in urls)
        with self.lock:
            items = [
                dict(self.data['articles'][identity], link_download=True)
                for identity in identities if identity in self.data['articles']
            ]
        return self._verify_articles(items)

    def articles(self, biz=None, *, downloads_only=False):
        with self.lock:
            items = [
                dict(item) for item in self.data['articles'].values()
                if (biz is None or item['biz'] == biz) and (not downloads_only or item.get('requested_formats'))
            ]
        return self._verify_articles(items)

    def _verify_articles(self, items):
        for item in items:
            if item.get('status') == 'done' and not self.complete(item, item.get('formats') or []):
                item['status'] = 'missing'
        return sorted(items, key=lambda item: item.get('published', 0), reverse=True)

    def active_download_count(self):
        with self.lock:
            return sum(
                bool(item.get('requested_formats')) and item['status'] in ('queued', 'downloading')
                for item in self.data['articles'].values()
            )

    @staticmethod
    def complete(item, formats, include_stats=False, output_dir=None):
        outputs = item.get('outputs') or {}
        if not formats:
            return False
        try:
            for fmt in formats:
                if fmt not in outputs:
                    return False
                metadata = Path(outputs[fmt]).stat()
                if not stat.S_ISREG(metadata.st_mode) or not metadata.st_size:
                    return False
        except OSError:
            return False
        if output_dir is not None:
            try:
                base = Path(output_dir).resolve()
                if any(base not in Path(outputs[fmt]).resolve().parents for fmt in formats):
                    return False
            except OSError:
                return False
        if include_stats and not item.get('stats'):
            return False
        if any(fmt in formats for fmt in ('Markdown', 'HTML')) and any(
            not Path(path).is_file() for path in item.get('image_files', [])
        ):
            return False
        if '图片' in formats:
            try:
                files = json.loads(Path(outputs['图片']).read_text(encoding='utf-8'))
                return bool(files) and all(Path(x).is_file() for x in files)
            except (OSError, ValueError):
                return False
        return True

    def has_article(self, identity) -> bool:
        with self.lock:
            return identity in self.data['articles']

    def directory_owner(self, directory: Path) -> str | None:
        """从本地文章库查询某个目录当前归属的文章 ID，无需在文章目录下写隐藏 JSON。"""
        target = str(Path(directory).resolve()).lower()
        with self.lock:
            directories = [(item_id, item['directory']) for item_id, item in self.data['articles'].items() if item.get('directory')]
        for item_id, recorded in directories:
            if str(Path(recorded).resolve()).lower() == target:
                return item_id
        return None

    def update(self, identity, **fields):
        return bool(self.update_many([identity], **fields))

    def update_many(self, identities, **fields):
        if not identities:
            return []
        with self._write_lock:
            with self.lock:
                articles = self.data['articles']
                previous = {identity: articles[identity] for identity in identities if identity in articles}
                for identity, entry in previous.items():
                    articles[identity] = {**entry, **fields, 'updated': time.time()}
            if previous:
                try:
                    self.save()
                except Exception:
                    with self.lock:
                        articles.update(previous)
                    raise
            return list(previous)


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
        if name == 'br':
            return '\n'
        if name in ('strong', 'b'):
            return '**' + children + '**'
        if name in ('em', 'i'):
            return '*' + children + '*'
        if name == 'a' and node.get('href', '').startswith(('https://', 'http://')):
            return '[' + children + '](' + node['href'] + ')'
        if name in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
            return '\n\n' + '#' * int(name[1]) + ' ' + children + '\n\n'
        if name == 'li':
            return '\n- ' + children.strip()
        if name in ('p', 'section', 'div', 'blockquote', 'ul', 'ol', 'tr'):
            return '\n\n' + children + '\n\n'
        return children

    body = re.sub(r'\n[ \t]+', '\n', ''.join(render(n) for n in soup.children))
    body = re.sub(r'\n{3,}', '\n\n', body).strip()
    meta_parts = [
        str(article.get('account_name') or '').strip(),
        format_publish_time(article.get('publish_time')),
    ]
    meta = '-'.join(p for p in meta_parts if p)
    article_url = str(article.get('article_url') or '').strip()
    stats_line = format_article_stats(article.get('stats'))
    header_parts = ['# ' + article['title']]
    if meta:
        header_parts.append(meta)
    if article_url:
        header_parts.append('链接：' + article_url)
    if stats_line:
        header_parts.append(stats_line)
    header_parts.append(body)
    return '\n\n'.join(header_parts) + '\n'


def _format_comment_time(timestamp: int) -> str:
    try:
        ts = int(timestamp or 0)
        if ts <= 0:
            return ''
        return datetime.fromtimestamp(ts, SHANGHAI_TZ).strftime('%Y-%m-%d %H:%M')
    except (TypeError, ValueError, OSError):
        return ''


def comments_markdown(article: dict, comments_data: dict) -> str:
    """将精选留言（含点赞数与回复）渲染为独立的 Markdown 文件。"""
    title = article.get('title') or '公众号文章'
    meta_parts = [
        str(article.get('account_name') or '').strip(),
        format_publish_time(article.get('publish_time')),
    ]
    meta = '-'.join(p for p in meta_parts if p)
    article_url = str(article.get('article_url') or '').strip()
    comments = comments_data.get('comments') or []
    enabled = comments_data.get('enabled', True)
    total = int(comments_data.get('total') or len(comments))

    lines = [f'# {title} - 精选留言']
    if meta:
        lines.append(f'\n{meta}')
    if article_url:
        lines.append(f'\n链接：{article_url}')
    if not enabled:
        lines.append('\n> 该文章未开启留言功能。\n')
        return '\n'.join(lines)
    lines.append(f'\n精选留言总数：{total}（已保存 {len(comments)} 条）\n')
    if not comments:
        lines.append('> 暂无精选留言。\n')
        return '\n'.join(lines)

    for index, item in enumerate(comments, start=1):
        prefix = '【置顶】' if item.get('is_top') else ''
        nick = item.get('nick_name') or '匿名用户'
        likes = int(item.get('like_num') or 0)
        time_str = _format_comment_time(item.get('create_time'))
        ip = item.get('ip_wording') or ''
        detail = ' · '.join(p for p in (time_str, ip, f'👍 {likes}') if p)
        lines.append(f'### {index}. {prefix}{nick}')
        lines.append(f'*{detail}*\n')
        lines.append(str(item.get('content') or '').strip())
        for reply in item.get('replies') or []:
            rep_author = '作者回复' if reply.get('is_from_author') else (reply.get('nick_name') or '回复')
            rep_likes = int(reply.get('like_num') or 0)
            rep_time = _format_comment_time(reply.get('create_time'))
            rep_meta = ' · '.join(p for p in (rep_time, f'👍 {rep_likes}') if p)
            rep_text = str(reply.get('content') or '').strip().replace('\n', '\n> ')
            lines.append(f'\n> **{rep_author}**（{rep_meta}）：{rep_text}')
        lines.append('\n---\n')
    return '\n'.join(lines).rstrip() + '\n'


_XML_ILLEGAL_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f]')


def _clean_excel_text(value) -> str:
    """移除 Excel/XML 1.0 不允许的控制字符，避免 openpyxl 抛出 IllegalCharacterError。"""
    return _XML_ILLEGAL_RE.sub('', str(value or '')).strip()


def write_comments_excel(target: Path, article: dict, comments_data: dict):
    """将精选留言（含点赞数、回复及回复点赞数）导出为标准 .xlsx 文件。"""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = '精选留言'

    headers = ['序号', '置顶', '留言昵称', '留言内容', '点赞数', '留言时间', 'IP属地', '作者/回复内容', '回复点赞数', '回复时间']
    ws.append(headers)

    header_font = Font(bold=True, color='1E2923')
    header_fill = PatternFill(start_color='E4F0DD', end_color='E4F0DD', fill_type='solid')
    for cell in ws[1]:
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal='center', vertical='center')

    comments = comments_data.get('comments') or []
    enabled = comments_data.get('enabled', True)
    if not comments:
        note = '该文章未开启留言功能' if not enabled else '暂无精选留言'
        ws.append(['', '', '', note, '', '', '', '', '', ''])
    else:
        for index, item in enumerate(comments, start=1):
            replies = item.get('replies') or []
            base_row = [
                index,
                '是' if item.get('is_top') else '',
                _clean_excel_text(item.get('nick_name') or '匿名用户') or '匿名用户',
                _clean_excel_text(item.get('content')),
                int(item.get('like_num') or 0),
                _format_comment_time(item.get('create_time')),
                _clean_excel_text(item.get('ip_wording')),
            ]
            if not replies:
                ws.append(base_row + ['', '', ''])
            else:
                for rep_idx, rep in enumerate(replies):
                    rep_nick = _clean_excel_text(rep.get('nick_name'))
                    rep_prefix = '[作者] ' if rep.get('is_from_author') else (f'[{rep_nick}] ' if rep_nick else '')
                    rep_cols = [
                        rep_prefix + _clean_excel_text(rep.get('content')),
                        int(rep.get('like_num') or 0),
                        _format_comment_time(rep.get('create_time')),
                    ]
                    if rep_idx == 0:
                        ws.append(base_row + rep_cols)
                    else:
                        ws.append([index, '', '', '', '', '', ''] + rep_cols)

    wrap = Alignment(vertical='top', wrap_text=True)
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = wrap

    widths = [8, 8, 18, 48, 10, 18, 12, 42, 12, 18]
    for col_idx, width in enumerate(widths, start=1):
        ws.column_dimensions[ws.cell(row=1, column=col_idx).column_letter].width = width
    ws.freeze_panes = 'A2'

    temp = target.with_name(target.stem + '.tmp.xlsx')
    try:
        wb.save(temp)
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)


def _resolve_article_directory(output: Path, account: str | None, name: str, item_id: str, previous_dir: str | None = None, store: LibraryStore | None = None) -> Path:
    """创建独立文章文件夹，链接下载直接位于保存目录下。"""
    parent_dir = output / sanitize_filename(account) if account else output
    if previous_dir:
        prev = Path(previous_dir)
        if prev.is_dir() and prev.parent.resolve() == parent_dir.resolve():
            return prev
    candidate = parent_dir / name
    if candidate.exists():
        owner = store.directory_owner(candidate) if store else None
        if owner is not None and owner != item_id:
            candidate = parent_dir / f'{name}-{item_id[:8]}'
    candidate.mkdir(parents=True, exist_ok=True)
    return candidate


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

    def filter_by_content_kind(self, items, content_kind):
        """Use saved types and check only entries whose type was never recorded."""
        unknown = [item for item in items if not item.get('content_kind')]
        identified = {}
        by_kind = {'article': [], 'picture': []}
        if unknown:
            client = self.client_factory()
            try:
                for item in unknown:
                    if self.stopped.is_set():
                        break
                    try:
                        article, _ = self._load_article(client, item)
                    except (DownloadError, OSError):
                        continue
                    kind = article.get('content_kind')
                    if kind:
                        identified[item['id']] = kind
                        by_kind[kind].append(item['id'])
                for kind, identities in by_kind.items():
                    self.store.update_many(identities, content_kind=kind)
            finally:
                client.session.close()
        matches = [
            dict(item, content_kind=content_kind) for item in items
            if (item.get('content_kind') or identified.get(item['id'])) == content_kind
        ]
        return matches, len(unknown) - len(identified)

    def enqueue(self, items, formats, include_stats=False, *, on_complete=None, output_dir=None):
        formats = [fmt for fmt in ALL_FORMATS if fmt in formats]
        if not formats:
            raise DownloadError('请至少选择一种保存格式。')
        output = self.output_dir if output_dir is None else Path(output_dir)
        include_stats = bool(include_stats)
        candidates = {}
        skipped = 0
        with self.lock:
            if self.stopped.is_set():
                raise DownloadError('下载队列正在关闭。')
            for item in items:
                identity = item['id']
                if identity in self.active_ids or identity in candidates or self.store.complete(
                    item, formats, include_stats=include_stats, output_dir=output
                ):
                    skipped += 1
                    continue
                candidates[identity] = dict(item)
            queued = self.store.update_many(
                candidates, status='queued', error='', requested_formats=formats, include_stats=include_stats,
            )
            for identity in queued:
                self.active_ids.add(identity)
                self.pending.put((candidates[identity], formats, output, include_stats, on_complete))
        self.notify()
        return len(queued), skipped + len(candidates) - len(queued)

    def _work(self):
        while not self.stopped.is_set():
            try:
                job = self.pending.get(timeout=.2)
            except queue.Empty:
                continue
            item, formats, output, include_stats, on_complete = job
            saved = False
            while self.paused.is_set() and not self.stopped.wait(.2):
                pass
            try:
                if self.stopped.is_set():
                    self.store.update(item['id'], status='paused')
                    break
                if not self.store.has_article(item['id']):
                    continue
                self.store.update(item['id'], status='downloading', error='')
                self.notify()
                changes = self.export(item, formats, output, include_stats=include_stats)
                saved = self.store.update(item['id'], status='done', error='', **changes)
                if saved:
                    self.log('已保存：' + changes['title'])
            except Exception as exc:
                from account_history import redact
                reason = redact(str(exc)) if isinstance(exc, DownloadError) else '下载未完成，请检查网络连接后重试。'
                self.store.update(item['id'], status='failed', error=reason)
                self.log('下载失败：' + item['title'] + ' · ' + reason)
            finally:
                with self.lock:
                    self.active_ids.discard(item['id'])
                if on_complete is not None:
                    try:
                        on_complete(saved)
                    except Exception:
                        self.log('网页下载状态更新失败。')
                self.pending.task_done()
                self.notify()
            self.stopped.wait(1)

    def _load_article(self, client, item):
        url = item['url']
        biz = item.get('biz') or ''
        if biz == 'links':
            biz = (parse_qs(urlparse(url).query).get('__biz') or [''])[0]
        if self.engine and biz:
            url = self.engine.authenticate(client, biz, url)
        return client.parse_article(item['url'], client.fetch_article(url)), biz

    def export(self, item, formats, output, include_stats=False):
        client = self.client_factory()
        exporter = ArticleExporter(log=lambda message: None)
        try:
            article, raw_biz = self._load_article(client, item)
            if not article.get('publish_time') and item.get('published'):
                article['publish_time'] = format_publish_time(item['published'])
            if article.get('title') and item.get('title') != article['title']:
                item['title'] = article['title']
                self.store.update(item['id'], title=article['title'])
            real_biz = raw_biz or article.get('biz') or ''

            want_comments = any(fmt in formats for fmt in COMMENT_FORMATS)
            want_body = any(fmt in formats for fmt in (*FORMATS, '图片'))
            if want_body and article.get('unsupported_media'):
                raise DownloadError('这篇包含暂未支持的音视频内容，未计作完整下载。')

            stats = None
            if include_stats:
                if not self.engine:
                    raise DownloadError('当前未连接微信引擎，无法获取文章阅读/点赞数据。')
                stats = self.engine.fetch_article_stats(
                    real_biz,
                    article.get('mid', ''),
                    article.get('idx', '1'),
                    article.get('sn', ''),
                    item['url'],
                )
                article['stats'] = stats

            comments_data = None
            if want_comments:
                if not self.engine:
                    raise DownloadError('当前未连接微信引擎，无法下载文章留言。')
                comments_data = self.engine.fetch_article_comments(
                    real_biz,
                    article.get('comment_id', ''),
                    item['url'],
                    mid=article.get('mid', ''),
                    idx=article.get('idx', '1'),
                )
                if stats is not None and not stats.get('comment_count') and comments_data.get('total'):
                    stats['comment_count'] = int(comments_data['total'])

            is_link_download = bool(item.get('link_download')) or (item.get('biz') == 'links')
            account = None if is_link_download else next(
                (a['name'] for a in self.store.accounts() if a['biz'] == real_biz),
                article.get('account_name') or '链接下载',
            )
            directory_name = article_directory_name(article['title'], article.get('publish_time'), item.get('published'))
            directory = _resolve_article_directory(
                output, account, directory_name, item['id'], item.get('directory'), store=self.store,
            )
            prev_outputs = dict(item.get('outputs') or {})
            dir_resolved = directory.resolve()
            outputs = {
                k: v for k, v in prev_outputs.items()
                if v and (dir_resolved == Path(v).resolve().parent or dir_resolved in Path(v).resolve().parents)
            }
            if article.get('cover_url'):
                exporter.download_cover_image(client, item['url'], article['cover_url'], directory / '封面.jpg')
            need_assets = any(fmt in formats for fmt in ('Markdown', 'HTML', 'PDF', '图片'))
            content = article['content_html']
            localized = {}
            if need_assets and article['image_items']:
                images = directory / '配图'
                images.mkdir(exist_ok=True)
                localized = exporter.download_article_images(client, item['url'], article, images, subdir_name='配图')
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
                target = directory / (EXTENSIONS[fmt] if fmt in COMMENT_FORMATS else basename + EXTENSIONS[fmt])
                if fmt == '留言MD':
                    result = comments_markdown(article, comments_data)
                    temp = target.with_suffix(target.suffix + '.tmp')
                    try:
                        temp.write_text(result, encoding='utf-8')
                        temp.replace(target)
                    finally:
                        temp.unlink(missing_ok=True)
                elif fmt == '留言Excel':
                    write_comments_excel(target, article, comments_data)
                elif fmt == 'PDF':
                    absolute = exporter.make_html_image_sources_absolute(content, directory)
                    exporter.export_pdf_from_html(
                        exporter.build_pdf_html(dict(article, css_links=[], styles=[]), absolute),
                        target,
                    )
                else:
                    if fmt == 'TXT':
                        result = exporter.build_plain_text(
                            article,
                            allow_image_only=len(formats) > 1 and need_assets,
                        ).replace('正文.html', 'HTML 文件').replace('images 文件夹', '配图 文件夹')
                    elif fmt == 'Markdown':
                        result = markdown_document(article, content)
                    else:
                        result = exporter.build_pdf_html(dict(article, css_links=[], styles=[]), content)
                        policy = '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src \'self\' data:; style-src \'unsafe-inline\';">'
                        result = result.replace('<meta charset="utf-8">', '<meta charset="utf-8">' + policy)
                    temp = target.with_suffix(target.suffix + '.tmp')
                    try:
                        temp.write_text(result, encoding='utf-8')
                        temp.replace(target)
                    finally:
                        temp.unlink(missing_ok=True)
                outputs[fmt] = str(target)
            changes = {
                'title': article['title'],
                'outputs': outputs,
                'formats': sorted(outputs),
                'directory': str(directory),
            }
            if article.get('content_kind') and not item.get('content_kind'):
                changes['content_kind'] = article['content_kind']
            if stats is not None:
                changes['stats'] = stats
            if comments_data is not None:
                changes['comment_count'] = len(comments_data.get('comments') or [])
            if need_assets:
                changes.update(
                    image_count=len(article['image_items']),
                    image_files=[str(directory / file) for file in localized.values()],
                )
            return changes
        finally:
            client.session.close()

    @property
    def busy(self):
        with self.lock:
            return bool(self.active_ids)

    def close(self):
        self.stopped.set()
        # Leave current export enough time to finish before closing the app.
        self.thread.join(timeout=100)
        if self.thread.is_alive():
            raise DownloadError('当前文章仍在收尾，请稍候再退出。')
        with self.lock:
            self.store.update_many(self.active_ids, status='paused')
            self.active_ids.clear()
