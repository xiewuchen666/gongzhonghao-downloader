"""Version 2.5 桌面工作台：纸感浅色视觉精修（文章库、链接下载、下载中心与设置）。"""
from __future__ import annotations

import logging
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Any, Callable, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import customtkinter as ctk

from app_version import APP_VERSION, GITHUB_RELEASES_PAGE
from desktop_core import DownloadQueue, FORMATS, LibraryStore
from downloader import DownloadError, format_article_stats
from updater import (
    ReleaseInfo,
    UpdateError,
    check_for_updates,
    detect_install_target,
    download_release_asset,
    stage_and_launch_update,
)
from ui_kit import (
    BANNER_TEXT,
    BG,
    DANGER,
    DANGER_HOVER,
    DANGER_SOFT,
    FONT,
    GREEN,
    GREEN_BORDER,
    GREEN_DISABLED,
    GREEN_HOVER,
    GREEN_SOFT,
    INK,
    IS_MAC,
    IS_WINDOWS,
    LINE,
    LINE_SUBTLE,
    MONO_FONT,
    MUTED,
    PALE,
    REFRESH_KEY,
    SIDE,
    SIDE_ACTIVE,
    SIDE_HOVER,
    SIDE_LINE,
    SIDE_MUTED,
    SIDE_TEXT,
    SURFACE_HOVER,
    SURFACE_SELECTED,
    SURFACE_SUBTLE,
    WHITE,
    IconFactory,
    ToastManager,
    center_modal,
    safe_grab_modal,
    show_confirm_modal,
    show_text_modal,
    style_window_titlebar,
)
from wechat_engine import WechatEngine, resource_dir

LOGGER = logging.getLogger(__name__)

STATUS = {
    'pending': '待下载',
    'queued': '排队中',
    'downloading': '下载中',
    'done': '已下载',
    'failed': '失败',
    'paused': '已暂停',
    'missing': '文件缺失',
}

FORMAT_SHORT_NAMES = {
    'TXT': 'TXT',
    'Markdown': 'MD',
    'HTML': 'HTML',
    'PDF': 'PDF',
    '图片': '图片',
    '留言MD': '留言MD',
    '留言Excel': '留言Excel',
}

LIBRARY_DOWNLOAD_OPTIONS = {
    '下载文章': 'article',
    '下载贴图': 'picture',
    '下载全部': None,
}


def default_data_dir() -> Path:
    """按操作系统返回本机应用数据目录。"""
    if IS_MAC:
        return Path.home() / 'Library/Application Support/WechatDownloader'
    if IS_WINDOWS:
        base = os.environ.get('LOCALAPPDATA') or str(Path.home() / 'AppData/Local')
        return Path(base) / 'WechatDownloader'
    return Path.home() / '.local/share/WechatDownloader'


def open_local_path(path: str | Path) -> None:
    """使用系统默认文件管理器打开目录或文件。"""
    resolved = str(Path(path).resolve())
    if IS_WINDOWS:
        os.startfile(resolved)
    elif IS_MAC:
        subprocess.Popen(['open', resolved])
    else:
        subprocess.Popen(['xdg-open', resolved])


def _is_descendant(widget: Optional[tk.Misc], ancestor: tk.Misc) -> bool:
    """判断 widget 是否为 ancestor 本身或其后代控件，用于防止 Hover 闪烁。"""
    cur = widget
    while cur is not None:
        if cur == ancestor:
            return True
        cur = getattr(cur, 'master', None)
    return False


def _truncate_by_pixels(text: str, max_px: int) -> str:
    """按近似显示宽度（中文约 14px，ASCII 约 8px）动态省略过长标题。"""
    if max_px <= 80:
        return text[:18] + ('…' if len(text) > 18 else '')
    used = 0
    for idx, ch in enumerate(text):
        char_w = 14 if ord(ch) > 127 else 8
        if used + char_w > max_px - 16:
            return text[:idx].rstrip() + '…'
        used += char_w
    return text


def _format_short_date(raw: Any) -> str:
    """安全格式化时间戳为 YYYY-MM-DD（兼容毫秒时间戳与异常值）。"""
    if not raw:
        return '—'
    try:
        ts = int(raw)
        if ts > 10_000_000_000:
            ts //= 1000
        if ts <= 0:
            return '—'
        return datetime.fromtimestamp(ts).strftime('%Y-%m-%d')
    except (TypeError, ValueError, OSError, OverflowError):
        return '—'


def _build_page_tokens(current: int, total: int) -> list[int | str]:
    """生成紧凑数字页码序列（例如 [1, 2, 3, '…', 12]）。"""
    if total <= 5:
        return list(range(1, total + 1))
    if current <= 3:
        return [1, 2, 3, '…', total]
    if current >= total - 2:
        return [1, '…', total - 2, total - 1, total]
    return [1, '…', current - 1, current, current + 1, '…', total]


class AccountManagementButton(ctk.CTkButton):
    """切换管理状态时保留悬停效果，跳过 CTk 默认的点击颜色动画。"""

    def _clicked(self, event=None):  # CustomTkinter 5.x
        self.invoke()

    def _on_release(self, event=None):  # CustomTkinter 6.x
        if self._mouse_inside:
            self.invoke()


class DesktopApp:
    """公众号下载助手 2.5 桌面主窗口。"""

    def __init__(self, root: ctk.CTk, data_dir: str | Path | None = None, engine_factory: Any = WechatEngine) -> None:
        self.root = root
        self.root.title('公众号下载助手')
        self.root.resizable(True, True)
        try:
            scale = float(ctk.ScalingTracker.get_window_scaling(self.root) or 1.0)
        except (AttributeError, TypeError, ValueError, tk.TclError):
            scale = 1.0
        logical_w = max(680, int(self.root.winfo_screenwidth() / scale))
        logical_h = max(540, int(self.root.winfo_screenheight() / scale))
        min_w = min(840, max(620, logical_w - 80))
        min_h = min(580, max(480, logical_h - 100))
        init_w = min(1240, max(min_w, int(logical_w * 0.88)))
        init_h = min(840, max(min_h, int(logical_h * 0.82)))
        self.root.geometry(f'{init_w}x{init_h}')
        self.root.minsize(min_w, min_h)
        self.root.configure(fg_color=BG)
        style_window_titlebar(self.root)

        self.closed = False
        self.closing = False
        self.events: queue.Queue[Callable[[], None]] = queue.Queue()
        self._redraw_requested = threading.Event()
        self.data_dir = Path(data_dir) if data_dir else default_data_dir()
        if IS_WINDOWS:
            icon_path = resource_dir() / 'assets/wechat_downloader.ico'
            if icon_path.is_file():
                try:
                    self.root.iconbitmap(str(icon_path))
                except tk.TclError:
                    pass

        self.icons = IconFactory()
        self.store = LibraryStore(self.data_dir / 'library.json')
        settings = self.store.settings()
        self.output_dir = Path(settings.get('output_dir') or Path.home() / 'Desktop/公众号下载结果')

        self.selected_biz: Optional[str] = None
        self.view = 'library'
        self._active_view: Optional[str] = None
        self.selected_ids: set[str] = set()
        self.download_preparing = False
        self.status_filter = 'all'
        self.page = 1
        self.page_size = 12
        self.table_signature: Any = None
        self._pager_signature: Any = None
        self._account_row_widgets: dict[str, dict[str, Any]] = {}
        self._nav_widgets: dict[str, dict[str, Any]] = {}
        self._hovered_nav_key: Optional[str] = None
        self._hovered_account_biz: Optional[str] = None
        self._hovered_article_id: Optional[str] = None
        self._article_row_widgets: dict[str, dict[str, Any]] = {}
        self._download_rows: dict[str, tuple[tuple[Any, ...], tk.Frame, Optional[ctk.CTkProgressBar]]] = {}
        self._download_rows_after: Optional[str] = None
        self._empty_downloads: Optional[ctk.CTkFrame] = None
        self.account_batch_mode = False
        self.batch_account_bizs: set[str] = set()
        self.scan_state: dict[str, Any] = {}
        self.scan_states: dict[str, dict[str, Any]] = {}
        self.operation_busy = False
        self._operation_count = 0
        self.refresh_busy = False
        self._web_download_statuses: dict[str, str] = {}
        self.deleted_biz_until: dict[str, float] = {}
        self._deleted_lock = threading.Lock()
        self.messages: list[str] = []
        self.log_expanded = False
        self.extras_popover: Optional[ctk.CTkFrame] = None
        self._resize_after_id: Optional[str] = None
        self._last_table_width = 0

        self.engine = engine_factory(self.data_dir, self.output_dir, notify=self.changed, log=self.log)
        self.exports = DownloadQueue(self.store, self.output_dir, notify=self.changed, log=self.log, engine=self.engine)
        self.format_vars = {
            fmt: tk.BooleanVar(value=fmt in settings.get('formats', ['TXT', 'Markdown', 'HTML']))
            for fmt in FORMATS
        }
        self.include_stats_var = tk.BooleanVar(value=bool(settings.get('include_stats', False)))
        self.include_comments_var = tk.BooleanVar(value=bool(settings.get('include_comments', False)))
        self.comment_format_var = tk.StringVar(value=settings.get('comment_format', 'Markdown'))

        # 格式胶囊与附加项按钮引用（文章库 & 链接下载同步刷新）
        self.format_chip_buttons: dict[str, list[ctk.CTkButton]] = {fmt: [] for fmt in FORMATS}
        self.extras_trigger_buttons: list[ctk.CTkButton] = []

        self._build()
        self.toast = ToastManager(self.main)

        self.root.protocol('WM_DELETE_WINDOW', self.close)
        if IS_MAC:
            self.root.tk.createcommand('tk::mac::Quit', self.close)
        shortcut_mod = 'Command' if IS_MAC else 'Control'
        self.root.bind(f'<{shortcut_mod}-a>', self.select_all_shortcut)
        self.root.bind(f'<{shortcut_mod}-o>', lambda _: self.choose_directory())
        self.root.bind('<Button-1>', self._handle_global_click, add='+')

        self.root.after(70, self._drain)
        self.root.after(300, self._refresh)
        self.show_view('library')
        self.run(self.engine.start)

    @staticmethod
    def _resolve_bg(widget: Optional[tk.Misc]) -> Optional[str]:
        """向上解析父容器的实体背景色，消除 CustomTkinter 透明背景在 macOS 深色系统下的灰块闪烁。"""
        cur = widget
        while cur is not None:
            if isinstance(cur, (ctk.CTkBaseClass, ctk.CTk, ctk.CTkToplevel, ctk.CTkScrollableFrame)):
                try:
                    fg = cur.cget('fg_color')
                except Exception:
                    fg = None
                if isinstance(fg, str) and fg and fg != 'transparent':
                    return fg
            cur = getattr(cur, 'master', None)
        return None

    def _box(self, parent: tk.Misc, **kwargs: Any) -> ctk.CTkFrame:
        """创建继承父级实体底色的无圆角布局容器（替代易闪烁的 fg_color='transparent'）。"""
        parent_bg = self._resolve_bg(parent) or BG
        fg = kwargs.pop('fg_color', None)
        if not fg or fg == 'transparent':
            fg = parent_bg
        kwargs.setdefault('bg_color', parent_bg)
        kwargs.setdefault('corner_radius', 0)
        return ctk.CTkFrame(parent, fg_color=fg, **kwargs)

    def _tk_font(self, size: int, bold: bool = False) -> tuple[Any, ...]:
        """按当前窗口缩放换算原生 tk.Label 像素字号，保持与 CTkLabel 一致。"""
        try:
            scale = float(ctk.ScalingTracker.get_widget_scaling(self.root) or 1.0)
        except (AttributeError, TypeError, ValueError, tk.TclError):
            scale = 1.0
        px = -max(1, abs(round(size * scale)))
        return (FONT, px, 'bold') if bold else (FONT, px)

    def label(self, parent: tk.Misc, text: str = '', size: int = 13, color: str = INK, bold: bool = False, **kwargs: Any) -> ctk.CTkLabel:
        """创建统一字体的文本标签（默认继承父容器实体底色，杜绝透明画布残影）。"""
        parent_bg = self._resolve_bg(parent)
        fg = kwargs.get('fg_color')
        if (fg is None or fg == 'transparent') and parent_bg:
            kwargs['fg_color'] = parent_bg
        if ('bg_color' not in kwargs or kwargs['bg_color'] == 'transparent') and parent_bg:
            kwargs['bg_color'] = parent_bg
        return ctk.CTkLabel(
            parent,
            text=text,
            font=(FONT, size, 'bold' if bold else 'normal'),
            text_color=color,
            **kwargs,
        )

    def button(
        self,
        parent: tk.Misc,
        text: str,
        command: Callable[[], None],
        primary: bool = False,
        soft: bool = False,
        width: int = 100,
        height: int = 36,
        icon_name: Optional[str] = None,
        icon_size: int = 15,
        **kwargs: Any,
    ) -> ctk.CTkButton:
        """创建统一风格的按钮（支持主色 / 柔绿次主色 / 白底描边三种变体）。"""
        if primary:
            fg, hover, tc, bw, bc = GREEN, GREEN_HOVER, 'white', 0, GREEN
            icon_color = '#FFFFFF'
        elif soft:
            fg, hover, tc, bw, bc = GREEN_SOFT, '#D8ECD6', GREEN, 1, GREEN_BORDER
            icon_color = GREEN
        else:
            fg, hover, tc, bw, bc = WHITE, SURFACE_HOVER, INK, 1, LINE
            icon_color = INK

        parent_bg = self._resolve_bg(parent)
        if parent_bg and ('bg_color' not in kwargs or kwargs['bg_color'] == 'transparent'):
            kwargs['bg_color'] = parent_bg

        image = self.icons.get(icon_name, icon_color, icon_size) if icon_name else None
        display_text = f' {text}' if (image and text) else text
        return ctk.CTkButton(
            parent,
            text=display_text,
            image=image,
            compound='left',
            command=command,
            font=(FONT, 13, 'bold' if primary else 'normal'),
            height=height,
            width=width,
            corner_radius=8,
            fg_color=fg,
            hover_color=hover,
            text_color=tc,
            border_width=bw,
            border_color=bc,
            **kwargs,
        )

    def _build_nav_item(self, parent: ctk.CTkFrame, key: str, title: str, icon_name: str, bottom: bool = False) -> None:
        """构建无嵌套 CTkButton 点击闪烁的侧栏导航项（与公众号行同构：单层圆角行 + 原生 tk.Label）。"""
        nav_row = ctk.CTkFrame(parent, fg_color=SIDE, bg_color=SIDE, corner_radius=8, height=40)
        if bottom:
            nav_row.pack(side='bottom', fill='x', padx=14)
        else:
            nav_row.pack(fill='x', padx=14, pady=3)
        nav_row.pack_propagate(False)

        icon_lbl = ctk.CTkLabel(
            nav_row,
            text='',
            image=self.icons.get(icon_name, SIDE_TEXT, 16),
            width=18,
            height=18,
            fg_color=SIDE,
            bg_color=SIDE,
        )
        icon_lbl.pack(side='left', padx=(14, 10))

        title_lbl = tk.Label(
            nav_row,
            text=title,
            font=self._tk_font(14),
            fg=SIDE_TEXT,
            bg=SIDE,
            anchor='w',
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=0,
        )
        title_lbl.pack(side='left', fill='x', expand=True)

        badge: Optional[ctk.CTkLabel] = None
        if key == 'downloads':
            badge = ctk.CTkLabel(
                nav_row,
                text='',
                font=(FONT, 11, 'bold'),
                text_color='white',
                fg_color=GREEN,
                bg_color=SIDE,
                corner_radius=10,
                width=22,
                height=20,
            )
            self.downloads_badge = badge

        self.nav_rows[key] = nav_row
        self._nav_widgets[key] = {
            'row': nav_row,
            'icon_lbl': icon_lbl,
            'title_lbl': title_lbl,
            'badge': badge,
        }

        def on_enter(_e: tk.Event, k: str = key) -> None:
            self._set_hovered_nav(k)

        def on_leave(e: tk.Event, r: ctk.CTkFrame = nav_row, k: str = key) -> None:
            target = r.winfo_containing(e.x_root, e.y_root)
            if _is_descendant(target, r):
                return
            if self._hovered_nav_key == k:
                self._set_hovered_nav(None)

        targets: list[Any] = [nav_row, icon_lbl, title_lbl]
        if badge is not None:
            targets.append(badge)
        for w in targets:
            w.bind('<Enter>', on_enter)
            w.bind('<Leave>', on_leave)
            w.bind('<Button-1>', lambda _, k=key: self.show_view(k))

    def _apply_nav_row_bg(self, key: str, bg: str, bold: Optional[bool] = None) -> None:
        widgets = self._nav_widgets.get(key)
        if not widgets:
            return
        row = widgets['row']
        if not row.winfo_exists():
            return
        row.configure(fg_color=bg)
        icon_lbl = widgets['icon_lbl']
        if icon_lbl.winfo_exists():
            icon_lbl.configure(fg_color=bg, bg_color=bg)
            tk.Frame.configure(icon_lbl, bg=bg)
        title_lbl = widgets['title_lbl']
        if title_lbl.winfo_exists():
            title_lbl.configure(bg=bg)
            if bold is not None:
                title_lbl.configure(font=self._tk_font(14, bold=bold))
        badge = widgets.get('badge')
        if badge is not None and badge.winfo_exists():
            badge.configure(bg_color=bg)
            tk.Frame.configure(badge, bg=bg)

    def _set_hovered_nav(self, key: Optional[str]) -> None:
        prev = self._hovered_nav_key
        if prev == key:
            return
        if prev is not None and prev in self._nav_widgets:
            prev_active = prev == self.view
            self._apply_nav_row_bg(prev, SIDE_ACTIVE if prev_active else SIDE)
        self._hovered_nav_key = key
        if key is not None and key in self._nav_widgets and key != self.view:
            self._apply_nav_row_bg(key, SIDE_HOVER)

    def _on_side_leave(self, event: tk.Event) -> None:
        target = self.side.winfo_containing(event.x_root, event.y_root)
        if _is_descendant(target, self.side):
            return
        self._set_hovered_nav(None)
        self._set_hovered_account(None)

    def _build(self) -> None:
        self.root.grid_columnconfigure(1, weight=1)
        self.root.grid_rowconfigure(0, weight=1)

        # ====== 左侧深森绿导航栏 ======
        side = ctk.CTkFrame(self.root, width=232, corner_radius=0, fg_color=SIDE, bg_color=SIDE)
        side.grid(row=0, column=0, sticky='nsew')
        side.grid_propagate(False)
        side.bind('<Leave>', self._on_side_leave, add='+')
        self.side = side

        # Windows 原生标题栏已展示应用图标与名称，侧栏顶部改为克制的分组标题，避免上下重复
        self.label(side, '工作台', size=12, color=SIDE_MUTED).pack(anchor='w', padx=20, pady=(20, 8))

        self.nav_rows: dict[str, ctk.CTkFrame] = {}
        for key, title, icon_name in [
            ('library', '文章库', 'library'),
            ('links', '链接下载', 'link'),
            ('downloads', '下载中心', 'download'),
        ]:
            self._build_nav_item(side, key, title, icon_name)

        ctk.CTkFrame(side, height=1, fg_color=SIDE_LINE, bg_color=SIDE, corner_radius=0).pack(fill='x', padx=20, pady=18)

        self.account_heading = self._box(side)
        self.account_heading.pack(fill='x', padx=20)
        self.label(self.account_heading, '我的公众号', size=12, color=SIDE_MUTED).pack(side='left')
        ctk.CTkButton(
            self.account_heading,
            text='',
            image=self.icons.get('plus', SIDE_MUTED, 15),
            width=26,
            height=26,
            corner_radius=6,
            fg_color=SIDE,
            bg_color=SIDE,
            hover_color=SIDE_HOVER,
            command=self.connection_guide,
        ).pack(side='right')
        self.account_manage_btn = AccountManagementButton(
            self.account_heading,
            text='管理',
            width=40,
            height=24,
            corner_radius=6,
            fg_color=SIDE,
            bg_color=SIDE,
            hover_color=SIDE_HOVER,
            text_color=SIDE_MUTED,
            font=(FONT, 11),
            command=self.toggle_account_batch_mode,
        )
        self.account_manage_btn.pack(side='right', padx=(0, 4))

        # 批量删除公众号操作栏（仅在点击「管理」后显示）
        self.account_batch_bar = ctk.CTkFrame(
            side, fg_color='#1B3A2F', bg_color=SIDE, corner_radius=8, width=204, height=34,
        )
        self.account_batch_bar.pack_propagate(False)
        self.account_batch_select_all_btn = AccountManagementButton(
            self.account_batch_bar,
            text='全选',
            width=60,
            height=24,
            corner_radius=6,
            fg_color='#1B3A2F',
            bg_color='#1B3A2F',
            hover_color=SIDE_HOVER,
            text_color=SIDE_TEXT,
            font=(FONT, 11),
            command=self.toggle_select_all_accounts,
        )
        self.account_batch_select_all_btn.pack(side='left', padx=(6, 0), pady=5)
        self.account_batch_delete_btn = AccountManagementButton(
            self.account_batch_bar,
            text='删除 (0)',
            width=78,
            height=24,
            corner_radius=6,
            fg_color='#354F44',
            bg_color='#1B3A2F',
            hover_color='#9E3D2E',
            text_color=SIDE_MUTED,
            font=(FONT, 11, 'bold'),
            state='disabled',
            command=self.delete_selected_accounts,
        )
        self.account_batch_delete_btn.pack(side='right', padx=(0, 6), pady=5)

        # 先固定底部设置入口，再放可伸缩公众号列表，避免窗口压矮时遮盖“设置”。
        self.label(side, '本地保存 · 随时阅读', size=11, color=SIDE_MUTED).pack(side='bottom', pady=(8, 16))
        self._build_nav_item(side, 'settings', '设置', 'settings', bottom=True)
        ctk.CTkFrame(side, height=1, fg_color=SIDE_LINE, bg_color=SIDE, corner_radius=0).pack(side='bottom', fill='x', padx=20, pady=(10, 10))

        self.account_box = ctk.CTkScrollableFrame(
            side,
            height=60,
            fg_color=SIDE,
            bg_color=SIDE,
            corner_radius=0,
            scrollbar_fg_color=SIDE,
            scrollbar_button_color='#244839',
            scrollbar_button_hover_color=SIDE_ACTIVE,
        )
        self.account_box.pack(fill='both', expand=True, padx=10, pady=10)
        self.account_box._parent_frame.bind('<Leave>', self._on_account_box_leave, add='+')
        self.account_empty_label = self.label(
            self.account_box, '连接微信后，\n公众号会出现在这里。', size=12, color=SIDE_MUTED, justify='left',
        )

        # ====== 右侧暖米白工作区 ======
        self.main = ctk.CTkFrame(self.root, corner_radius=0, fg_color=BG, bg_color=BG)
        self.main.grid(row=0, column=1, sticky='nsew')
        self.main.grid_propagate(False)

        top = ctk.CTkFrame(self.main, height=58, corner_radius=0, fg_color=BG, bg_color=BG)
        top.pack(fill='x')
        top.pack_propagate(False)
        self.breadcrumb = tk.Label(
            top,
            text='文章库',
            font=self._tk_font(13),
            fg=MUTED,
            bg=BG,
            anchor='w',
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=0,
        )
        self.breadcrumb.pack(side='left', padx=28, pady=16)

        self.connect_btn = self.button(top, '连接微信', self.toggle_connection, width=96, height=32)
        self.connect_btn.pack(side='right', padx=(10, 28), pady=13)

        # 圆润胶囊连接状态徽标
        self.connection_pill = ctk.CTkFrame(top, fg_color='#EAECE6', bg_color=BG, corner_radius=15, height=30)
        self.connection_pill.pack(side='right', pady=14)
        self.connection_dot = ctk.CTkFrame(self.connection_pill, width=8, height=8, corner_radius=4, fg_color=MUTED, bg_color='#EAECE6')
        self.connection_dot.pack(side='left', padx=(12, 7), pady=11)
        self.connection_badge = tk.Label(
            self.connection_pill,
            text='准备中',
            font=self._tk_font(12),
            fg=MUTED,
            bg='#EAECE6',
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=0,
        )
        self.connection_badge.pack(side='left', padx=(0, 12), pady=4)

        ctk.CTkFrame(self.main, height=1, fg_color=LINE, bg_color=BG, corner_radius=0).pack(fill='x')

        # 先固定页脚路径栏，再放主内容区，保证缩放时页脚不被裁切。
        footer = self._box(self.main, height=28)
        footer.pack(side='bottom', fill='x', padx=28, pady=(0, 8))
        self.footer_path = tk.Label(
            footer,
            text='保存位置：' + str(self.output_dir),
            font=self._tk_font(11),
            fg=MUTED,
            bg=BG,
            anchor='w',
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=0,
        )
        self.footer_path.pack(side='left')
        tk.Label(
            footer,
            text=f'v{APP_VERSION} · 纸感本机文章库',
            font=self._tk_font(11),
            fg=MUTED,
            bg=BG,
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=0,
        ).pack(side='right')

        # 使用固定 grid(0, 0) + tkraise() 切换页面，避免 pack_forget/pack 引起整页卸载闪屏
        self.content = ctk.CTkFrame(self.main, fg_color=BG, corner_radius=0)
        self.content.pack(fill='both', expand=True, padx=28, pady=(16, 8))
        self.content.grid_rowconfigure(0, weight=1)
        self.content.grid_columnconfigure(0, weight=1)
        self.pages = {}
        for key in ('library', 'links', 'downloads', 'settings'):
            page = ctk.CTkFrame(self.content, fg_color=BG, corner_radius=0)
            page.grid(row=0, column=0, sticky='nsew')
            self.pages[key] = page
        self._build_library(self.pages['library'])
        self._build_links(self.pages['links'])
        self._build_downloads(self.pages['downloads'])
        self._build_settings(self.pages['settings'])

    def _build_library(self, parent: ctk.CTkFrame) -> None:
        heading = self._box(parent)
        heading.pack(fill='x')
        self.library_title = tk.Label(
            heading,
            text='公众号文章库',
            font=self._tk_font(26, bold=True),
            fg=INK,
            bg=BG,
            anchor='w',
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=0,
        )
        self.library_title.pack(side='left')
        self.button(heading, '打开保存目录', self.open_directory, width=136, height=34, icon_name='folder').pack(side='right')

        self.library_subtitle = tk.Label(
            parent,
            text='连接微信，打开一篇文章，即可开始整理这个公众号的历史内容。',
            font=self._tk_font(12),
            fg=MUTED,
            bg=BG,
            anchor='w',
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=0,
        )
        self.library_subtitle.pack(anchor='w', pady=(4, 14))

        # 状态筛选 Tab（带数字小徽标 + 底部 2px 绿色激活条；width=10 避免 CTkFrame 默认 200px 撑宽）
        stats_bar = self._box(parent, height=36)
        stats_bar.pack(fill='x')
        self.stat_tabs: dict[str, dict[str, Any]] = {}
        for key, title in [('all', '全部文章'), ('done', '已下载'), ('pending', '待下载'), ('failed', '失败')]:
            tab = self._box(stats_bar, width=10, cursor='pointinghand' if IS_MAC else 'hand2')
            tab.pack(side='left', padx=(0, 16))

            inner = self._box(tab, width=10)
            inner.pack(padx=2, pady=(2, 7))
            text_lbl = tk.Label(
                inner,
                text=title,
                font=self._tk_font(13, bold=(key == 'all')),
                fg=GREEN if key == 'all' else MUTED,
                bg=BG,
                bd=0,
                highlightthickness=0,
                padx=0,
                pady=0,
            )
            text_lbl.pack(side='left')
            count_lbl = ctk.CTkLabel(
                inner,
                text='0',
                font=(FONT, 11, 'bold' if key == 'all' else 'normal'),
                text_color=GREEN if key == 'all' else MUTED,
                fg_color=GREEN_SOFT if key == 'all' else SURFACE_SUBTLE,
                bg_color=BG,
                corner_radius=9,
                height=20,
                padx=7,
            )
            count_lbl.pack(side='left', padx=(6, 0))
            indicator = ctk.CTkFrame(tab, width=10, height=2, corner_radius=1, fg_color=GREEN if key == 'all' else BG, bg_color=BG)
            indicator.pack(fill='x')

            for widget in (tab, inner, text_lbl, count_lbl):
                widget.bind('<Button-1>', lambda _, k=key: self.filter_status(k))
            self.stat_tabs[key] = {'text': text_lbl, 'count': count_lbl, 'indicator': indicator}

        ctk.CTkFrame(parent, height=1, fg_color=LINE, bg_color=BG, corner_radius=0).pack(fill='x', pady=(0, 12))

        # 温和提示条
        hint = ctk.CTkFrame(parent, fg_color=PALE, bg_color=BG, corner_radius=9)
        hint.pack(fill='x', pady=(0, 12))
        ctk.CTkLabel(
            hint,
            text='',
            image=self.icons.get('info', BANNER_TEXT, 15),
            width=16,
            height=16,
            fg_color=PALE,
            bg_color=PALE,
        ).pack(side='left', padx=(14, 6), pady=8)
        self.hint = tk.Label(
            hint,
            text=f'先连接微信，再打开目标公众号文章；未出现时可按 {REFRESH_KEY} 刷新。',
            font=self._tk_font(12),
            fg=BANNER_TEXT,
            bg=PALE,
            anchor='w',
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=0,
        )
        self.hint.pack(side='left', fill='x', expand=True, pady=8)
        ctk.CTkButton(
            hint,
            text='查看指引 ›',
            command=self.connection_guide,
            width=82,
            height=26,
            corner_radius=6,
            fg_color=PALE,
            bg_color=PALE,
            hover_color='#DCEAD9',
            text_color=GREEN,
            font=(FONT, 12, 'bold'),
        ).pack(side='right', padx=(8, 10), pady=5)

        # 搜索与读取工具栏
        toolbar = self._box(parent)
        toolbar.pack(fill='x', pady=(0, 10))
        self.search = tk.StringVar()
        self.search.trace_add('write', lambda *_: self._search_changed())

        # 内嵌放大镜图标的精修搜索框
        search_box = ctk.CTkFrame(toolbar, fg_color=WHITE, bg_color=BG, corner_radius=8, border_width=1, border_color=LINE, height=36)
        search_box.pack(side='left', fill='x', expand=True, padx=(0, 12))
        search_box.pack_propagate(False)
        ctk.CTkLabel(
            search_box,
            text='',
            image=self.icons.get('search', MUTED, 15),
            width=16,
            height=16,
            fg_color=WHITE,
            bg_color=WHITE,
        ).pack(side='left', padx=(11, 4))
        self.search_entry = ctk.CTkEntry(
            search_box,
            placeholder_text='搜索标题或关键词',
            height=30,
            fg_color=WHITE,
            bg_color=WHITE,
            border_width=0,
            text_color=INK,
            placeholder_text_color='#99A39C',
            font=(FONT, 13),
        )
        self.search_entry.pack(side='left', fill='both', expand=True, pady=2)
        self.search_entry.bind('<KeyRelease>', lambda _: self.search.set(self.search_entry.get()))
        self.search_entry.bind('<<Paste>>', lambda _: self.root.after_idle(lambda: self.search.set(self.search_entry.get())))
        self.search_clear_btn = ctk.CTkButton(
            search_box,
            text='',
            image=self.icons.get('close', MUTED, 12),
            width=24,
            height=24,
            corner_radius=12,
            fg_color=WHITE,
            bg_color=WHITE,
            hover_color=SURFACE_HOVER,
            command=self._clear_search,
        )

        self.scope = ctk.CTkOptionMenu(
            toolbar,
            values=['全部历史', '最近30篇', '自定义日期'],
            width=122,
            height=36,
            corner_radius=8,
            fg_color=WHITE,
            bg_color=BG,
            text_color=INK,
            button_color=WHITE,
            button_hover_color=SURFACE_HOVER,
            dropdown_fg_color=WHITE,
            dropdown_hover_color=SURFACE_HOVER,
            dropdown_text_color=INK,
            font=(FONT, 12),
            command=self.scope_changed,
        )
        self.scope.pack(side='left', padx=(0, 10))

        self.read_btn = self.button(toolbar, '读取文章', self.read_articles, width=108, height=36, icon_name='refresh', icon_size=14)
        self.read_btn.pack(side='left', padx=(0, 10))
        self.pause_scan_btn = self.button(toolbar, '暂停', self.pause_scan, width=76, height=36, icon_name='pause', icon_size=13)
        self.download_btn = ctk.CTkOptionMenu(
            toolbar,
            values=list(LIBRARY_DOWNLOAD_OPTIONS),
            command=self.download_articles,
            width=112,
            height=36,
            corner_radius=8,
            bg_color=BG,
            fg_color=GREEN_SOFT,
            text_color=GREEN,
            text_color_disabled=MUTED,
            button_color=GREEN_SOFT,
            button_hover_color='#D8ECD6',
            dropdown_fg_color=WHITE,
            dropdown_hover_color=SURFACE_HOVER,
            dropdown_text_color=INK,
            font=(FONT, 13),
            dynamic_resizing=False,
        )
        self.download_btn.set(self._download_menu_label())
        self.download_btn.pack(side='left')

        self.dates = self._box(parent)
        self.after_date = ctk.CTkEntry(
            self.dates,
            width=142,
            height=32,
            fg_color=WHITE,
            bg_color=BG,
            border_color=LINE,
            placeholder_text='开始日期 YYYY-MM-DD',
            font=(FONT, 12),
        )
        self.after_date.pack(side='left', padx=(0, 8))
        self.label(self.dates, '至', size=12, color=MUTED).pack(side='left', padx=(0, 8))
        self.before_date = ctk.CTkEntry(
            self.dates,
            width=142,
            height=32,
            fg_color=WHITE,
            bg_color=BG,
            border_color=LINE,
            placeholder_text='结束日期 YYYY-MM-DD',
            font=(FONT, 12),
        )
        self.before_date.pack(side='left')

        self.scan_label = tk.Label(
            parent,
            text='',
            font=self._tk_font(11),
            fg=MUTED,
            bg=BG,
            anchor='w',
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=0,
        )
        self.scan_label.pack(anchor='w', pady=(0, 4))

        # ====== 底部单行导出配置栏（纯粹保留保存格式胶囊与附加项，与链接下载页风格统一） ======
        actions = ctk.CTkFrame(parent, fg_color=WHITE, bg_color=BG, corner_radius=11, border_width=1, border_color=LINE)
        actions.pack(side='bottom', fill='x', pady=(10, 0))
        actions_row = self._box(actions)
        actions_row.pack(fill='x', padx=14, pady=9)

        self.label(actions_row, '保存格式', size=12, color=MUTED).pack(side='left', padx=(2, 10))

        for fmt in FORMATS:
            chip = self._create_format_chip(actions_row, fmt)
            chip.pack(side='left', padx=(0, 6))

        extras_btn = ctk.CTkButton(
            actions_row,
            text='',
            image=self.icons.get('sliders', INK, 13),
            compound='left',
            command=lambda: None,
            height=28,
            width=10,
            corner_radius=14,
            fg_color=SURFACE_SUBTLE,
            bg_color=WHITE,
            hover_color=SURFACE_HOVER,
            text_color=INK,
            border_width=1,
            border_color=LINE,
            font=(FONT, 12),
        )
        extras_btn.configure(command=lambda b=extras_btn: self._toggle_extras_popover(b))
        extras_btn.pack(side='left', padx=(4, 0))
        self.extras_trigger_buttons.append(extras_btn)

        # ====== 文章列表卡片 ======
        self.table = ctk.CTkFrame(parent, fg_color=WHITE, bg_color=BG, corner_radius=11, border_width=1, border_color=LINE)
        self.table.pack(fill='both', expand=True)
        self.table.bind('<Configure>', self._on_table_resize)

        # 外层全宽浅灰底 + 内层右侧预留滚动条宽度补偿，保证表头与列表数据列像素级对齐
        header_wrap = ctk.CTkFrame(self.table, fg_color=SURFACE_SUBTLE, bg_color=WHITE, corner_radius=0, height=40)
        header_wrap.pack(fill='x', padx=1, pady=(1, 0))
        header = ctk.CTkFrame(header_wrap, fg_color=SURFACE_SUBTLE, bg_color=SURFACE_SUBTLE, corner_radius=0, height=40)
        header.pack(fill='x', padx=(0, 16))
        self._columns(header)
        self.select_all_var = tk.BooleanVar()
        ctk.CTkCheckBox(
            header,
            text='',
            variable=self.select_all_var,
            width=24,
            checkbox_width=17,
            checkbox_height=17,
            corner_radius=4,
            fg_color=GREEN,
            bg_color=SURFACE_SUBTLE,
            hover_color=GREEN_HOVER,
            border_color='#AEB7AE',
            command=self.select_page,
        ).grid(row=0, column=0, padx=(14, 6), pady=11)
        for col, title in [(1, '文章标题'), (2, '发布时间'), (3, '状态'), (4, '操作')]:
            tk.Label(
                header,
                text=title,
                font=self._tk_font(12),
                fg=MUTED,
                bg=SURFACE_SUBTLE,
                anchor='w',
                bd=0,
                highlightthickness=0,
                padx=0,
                pady=0,
            ).grid(row=0, column=col, sticky='w', padx=6)
        ctk.CTkFrame(self.table, height=1, fg_color=LINE, bg_color=WHITE, corner_radius=0).pack(fill='x', padx=1)

        # 分页栏先钉在表格底部，再放滚动行区，防止压矮时遮挡翻页按钮。
        pager_wrap = ctk.CTkFrame(self.table, fg_color=WHITE, bg_color=WHITE, corner_radius=0, height=42)
        pager_wrap.pack(side='bottom', fill='x', padx=1, pady=(0, 1))
        ctk.CTkFrame(pager_wrap, height=1, fg_color=LINE_SUBTLE, bg_color=WHITE, corner_radius=0).pack(fill='x')
        pager = self._box(pager_wrap)
        pager.pack(fill='x', padx=14, pady=6)
        self.total_label = tk.Label(
            pager,
            text='共 0 篇',
            font=self._tk_font(11),
            fg=MUTED,
            bg=WHITE,
            anchor='w',
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=0,
        )
        self.total_label.pack(side='left')
        self.pager_buttons_frame = self._box(pager)
        self.pager_buttons_frame.pack(side='right')

        self.rows = ctk.CTkScrollableFrame(
            self.table,
            height=60,
            fg_color=WHITE,
            bg_color=WHITE,
            corner_radius=0,
            scrollbar_fg_color=WHITE,
            scrollbar_button_color='#D1D7CF',
            scrollbar_button_hover_color='#B2BBB0',
        )
        self.rows.pack(fill='both', expand=True, padx=1)
        self.rows._parent_frame.bind('<Leave>', self._on_article_rows_leave, add='+')

        self._refresh_format_chips()
        self._refresh_extras_trigger_labels()

    @staticmethod
    def _columns(frame: ctk.CTkFrame) -> None:
        frame.grid_columnconfigure(0, minsize=44)
        frame.grid_columnconfigure(1, weight=1)
        frame.grid_columnconfigure(2, minsize=108)
        frame.grid_columnconfigure(3, minsize=86)
        frame.grid_columnconfigure(4, minsize=48)

    def _create_format_chip(self, parent: tk.Misc, fmt: str) -> ctk.CTkButton:
        """创建胶囊式格式切换按钮，选中为浅绿底 + 绿框 + 对勾图标。"""
        chip = ctk.CTkButton(
            parent,
            text=fmt,
            compound='left',
            command=lambda f=fmt: self._toggle_format(f),
            height=28,
            width=10,
            corner_radius=14,
            fg_color=WHITE,
            bg_color=WHITE,
            border_width=1,
            font=(FONT, 12),
        )
        self.format_chip_buttons[fmt].append(chip)
        return chip

    def _toggle_format(self, fmt: str) -> None:
        self.format_vars[fmt].set(not self.format_vars[fmt].get())
        self.save_formats()
        self._refresh_format_chips()

    def _refresh_format_chips(self) -> None:
        check_icon = self.icons.get('check', GREEN, 12)
        for fmt, buttons in self.format_chip_buttons.items():
            selected = bool(self.format_vars[fmt].get())
            base_w = 88 if fmt == 'Markdown' else 62
            for btn in buttons:
                btn.configure(
                    text=f' {fmt}' if selected else fmt,
                    image=check_icon if selected else None,
                    width=base_w + (12 if selected else 0),
                    fg_color=GREEN_SOFT if selected else WHITE,
                    hover_color='#D9ECD7' if selected else SURFACE_HOVER,
                    text_color=GREEN if selected else MUTED,
                    border_color=GREEN_BORDER if selected else LINE,
                    font=(FONT, 12, 'bold' if selected else 'normal'),
                )

    def _extras_summary_text(self) -> str:
        parts: list[str] = []
        if self.include_stats_var.get():
            parts.append('数据')
        if self.include_comments_var.get():
            parts.append('留言')
        return '·'.join(parts) if parts else '未开启'

    def _refresh_extras_trigger_labels(self) -> None:
        summary = self._extras_summary_text()
        active = bool(self.include_stats_var.get() or self.include_comments_var.get())
        text = f' {summary} ▾' if active else ' 附加项 ▾'
        btn_width = 96 if active and '·' in summary else 84
        for btn in self.extras_trigger_buttons:
            btn.configure(
                text=text,
                width=btn_width,
                fg_color=GREEN_SOFT if active else SURFACE_SUBTLE,
                hover_color='#D9ECD7' if active else SURFACE_HOVER,
                text_color=GREEN if active else MUTED,
                border_color=GREEN_BORDER if active else LINE,
                image=self.icons.get('sliders', GREEN if active else MUTED, 13),
            )

    def _download_menu_label(self) -> str:
        if self.download_preparing:
            return '准备下载…'
        return f'下载选中 ({len(self.selected_ids)})' if self.selected_ids else '下载'

    def _close_extras_popover(self) -> None:
        if self.extras_popover is not None:
            try:
                self.extras_popover.destroy()
            except tk.TclError:
                pass
            self.extras_popover = None

    def _toggle_extras_popover(self, anchor_btn: ctk.CTkButton) -> None:
        if self.extras_popover is not None:
            self._close_extras_popover()
            return

        pop = ctk.CTkFrame(
            self.main,
            fg_color=WHITE,
            bg_color=BG,
            corner_radius=12,
            border_width=1,
            border_color='#CFD7CC',
            width=292,
        )
        self.extras_popover = pop

        header = self._box(pop)
        header.pack(fill='x', padx=16, pady=(14, 8))
        self.label(header, '附加导出内容', size=13, bold=True).pack(side='left')
        ctk.CTkButton(
            header,
            text='',
            image=self.icons.get('close', MUTED, 12),
            width=22,
            height=22,
            corner_radius=6,
            fg_color=WHITE,
            bg_color=WHITE,
            hover_color=SURFACE_HOVER,
            command=self._close_extras_popover,
        ).pack(side='right')

        def on_extra_change() -> None:
            self.save_formats()
            self._refresh_extras_trigger_labels()
            comment_row_state = 'normal' if self.include_comments_var.get() else 'disabled'
            comment_menu.configure(state=comment_row_state)

        ctk.CTkCheckBox(
            pop,
            text='文章数据（阅读 / 点赞 / 在看）',
            variable=self.include_stats_var,
            font=(FONT, 12),
            checkbox_width=16,
            checkbox_height=16,
            corner_radius=4,
            fg_color=GREEN,
            bg_color=WHITE,
            hover_color=GREEN_HOVER,
            border_color='#AEB7AE',
            command=on_extra_change,
        ).pack(anchor='w', padx=16, pady=(2, 2))
        self.label(pop, '写入导出文章头部作者与发布时间下方', size=11, color=MUTED).pack(anchor='w', padx=40, pady=(0, 10))

        ctk.CTkCheckBox(
            pop,
            text='下载精选留言（含点赞与回复）',
            variable=self.include_comments_var,
            font=(FONT, 12),
            checkbox_width=16,
            checkbox_height=16,
            corner_radius=4,
            fg_color=GREEN,
            bg_color=WHITE,
            hover_color=GREEN_HOVER,
            border_color='#AEB7AE',
            command=on_extra_change,
        ).pack(anchor='w', padx=16, pady=(2, 6))

        fmt_row = self._box(pop)
        fmt_row.pack(fill='x', padx=16, pady=(2, 14))
        self.label(fmt_row, '留言格式', size=12, color=MUTED).pack(side='left', padx=(24, 10))
        comment_menu = ctk.CTkOptionMenu(
            fmt_row,
            values=['Markdown', 'Excel (.xlsx)', 'Markdown + Excel'],
            variable=self.comment_format_var,
            width=146,
            height=28,
            corner_radius=7,
            fg_color=SURFACE_SUBTLE,
            bg_color=WHITE,
            text_color=INK,
            button_color=SURFACE_SUBTLE,
            button_hover_color=SURFACE_HOVER,
            dropdown_fg_color=WHITE,
            dropdown_hover_color=SURFACE_HOVER,
            dropdown_text_color=INK,
            font=(FONT, 12),
            state='normal' if self.include_comments_var.get() else 'disabled',
            command=lambda _: on_extra_change(),
        )
        comment_menu.pack(side='left')

        # 计算相对 self.main 的坐标，向上弹出在按钮正上方，避免越界
        self.root.update_idletasks()
        scale = float(ctk.ScalingTracker.get_widget_scaling(self.main) or 1.0)
        rel_x = (anchor_btn.winfo_rootx() - self.main.winfo_rootx()) / scale
        rel_y = (anchor_btn.winfo_rooty() - self.main.winfo_rooty()) / scale
        main_w = self.main.winfo_width() / scale
        pop_w = 292
        clamped_x = max(16, min(rel_x, main_w - pop_w - 20))
        pop.place(x=clamped_x, y=max(66, rel_y - 10), anchor='sw')
        pop.lift()

    def _handle_global_click(self, event: tk.Event) -> None:
        if self.extras_popover is None:
            return
        widget = event.widget
        if _is_descendant(widget, self.extras_popover):
            return
        for trigger in self.extras_trigger_buttons:
            if _is_descendant(widget, trigger):
                return
        self._close_extras_popover()

    def _build_links(self, parent: ctk.CTkFrame) -> None:
        # 顶部标题与右侧主操作区（与文章库 / 下载中心保持一致的头部层级）
        header = self._box(parent)
        header.pack(fill='x')
        left = self._box(header)
        left.pack(side='left')
        self.label(left, '链接下载', size=26, bold=True).pack(anchor='w')
        self.label(left, '粘贴单条或多条文章链接，直接保存正文、配图、PDF 与留言。', size=12, color=MUTED).pack(anchor='w', pady=(4, 0))

        top_actions = self._box(header)
        top_actions.pack(side='right', pady=(4, 0))
        self.link_images_btn = self.button(
            top_actions,
            '仅存图片',
            lambda: self.download_links(images_only=True),
            width=106,
            height=34,
            icon_name='image',
            icon_size=14,
        )
        self.link_images_btn.pack(side='left', padx=(0, 8))
        self.link_download_btn = self.button(
            top_actions,
            '开始下载',
            self.download_links,
            primary=True,
            width=124,
            height=34,
            icon_name='download',
            icon_size=14,
        )
        self.link_download_btn.pack(side='left')

        # 轻量使用提示条（与文章库提示条统一）
        tip = ctk.CTkFrame(parent, fg_color=PALE, bg_color=BG, corner_radius=9)
        tip.pack(fill='x', pady=(14, 12))
        ctk.CTkLabel(
            tip,
            text='',
            image=self.icons.get('info', BANNER_TEXT, 15),
            width=16,
            height=16,
            fg_color=PALE,
            bg_color=PALE,
        ).pack(side='left', padx=(14, 6), pady=8)
        tk.Label(
            tip,
            text='每行粘贴一条链接，或直接粘贴带链接的微信聊天文字，系统将自动提取并去重。',
            font=self._tk_font(12),
            fg=BANNER_TEXT,
            bg=PALE,
            anchor='w',
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=0,
        ).pack(side='left', fill='x', expand=True, pady=8)

        # 独立底部单行“保存格式”卡片（与文章库底部像素级一致，切页零跳动）
        format_card = ctk.CTkFrame(parent, fg_color=WHITE, bg_color=BG, corner_radius=11, border_width=1, border_color=LINE)
        format_card.pack(side='bottom', fill='x', pady=(10, 0))
        format_bar = self._box(format_card)
        format_bar.pack(fill='x', padx=14, pady=9)
        self.label(format_bar, '保存格式', size=12, color=MUTED).pack(side='left', padx=(2, 10))
        for fmt in FORMATS:
            chip = self._create_format_chip(format_bar, fmt)
            chip.pack(side='left', padx=(0, 6))

        link_extras_btn = ctk.CTkButton(
            format_bar,
            text='',
            image=self.icons.get('sliders', INK, 13),
            compound='left',
            command=lambda: None,
            height=28,
            width=10,
            corner_radius=14,
            fg_color=SURFACE_SUBTLE,
            bg_color=WHITE,
            hover_color=SURFACE_HOVER,
            text_color=INK,
            border_width=1,
            border_color=LINE,
            font=(FONT, 12),
        )
        link_extras_btn.configure(command=lambda b=link_extras_btn: self._toggle_extras_popover(b))
        link_extras_btn.pack(side='left', padx=(4, 0))
        self.extras_trigger_buttons.append(link_extras_btn)

        # 主输入卡片：浅灰精致顶栏 + 纯净无内框白底编辑区
        card = ctk.CTkFrame(parent, fg_color=WHITE, bg_color=BG, corner_radius=11, border_width=1, border_color=LINE)
        card.pack(fill='both', expand=True)

        card_bar = ctk.CTkFrame(card, fg_color=SURFACE_SUBTLE, bg_color=WHITE, corner_radius=0, height=42)
        card_bar.pack(fill='x', padx=1, pady=(1, 0))
        card_bar.pack_propagate(False)

        ctk.CTkLabel(
            card_bar,
            text='',
            image=self.icons.get('link', MUTED, 14),
            width=16,
            height=16,
            fg_color=SURFACE_SUBTLE,
            bg_color=SURFACE_SUBTLE,
        ).pack(side='left', padx=(16, 6))
        self.label(card_bar, '文章链接', size=13, bold=True).pack(side='left')
        self.link_count_badge = ctk.CTkLabel(
            card_bar,
            text='等待粘贴',
            font=(FONT, 11),
            text_color=MUTED,
            fg_color=WHITE,
            bg_color=SURFACE_SUBTLE,
            corner_radius=9,
            height=22,
            padx=9,
        )
        self.link_count_badge.pack(side='left', padx=(10, 0))

        # 右侧轻量幽灵快捷按钮（属于编辑区工具，不与主下载按钮争抢视觉焦点）
        self.link_clear_btn = ctk.CTkButton(
            card_bar,
            text=' 清空',
            image=self.icons.get('close', MUTED, 11),
            compound='left',
            command=self._clear_links,
            width=58,
            height=26,
            corner_radius=7,
            fg_color=SURFACE_SUBTLE,
            bg_color=SURFACE_SUBTLE,
            hover_color=SURFACE_HOVER,
            text_color=MUTED,
            font=(FONT, 12),
        )
        ctk.CTkButton(
            card_bar,
            text=' 粘贴剪贴板',
            image=self.icons.get('clipboard', GREEN, 13),
            compound='left',
            command=self.paste_links,
            width=96,
            height=26,
            corner_radius=7,
            fg_color=SURFACE_SUBTLE,
            bg_color=SURFACE_SUBTLE,
            hover_color=GREEN_SOFT,
            text_color=GREEN,
            font=(FONT, 12, 'bold'),
        ).pack(side='right', padx=(4, 12))

        ctk.CTkFrame(card, height=1, fg_color=LINE, bg_color=WHITE, corner_radius=0).pack(fill='x', padx=1)

        self.link_text = ctk.CTkTextbox(
            card,
            fg_color=WHITE,
            bg_color=WHITE,
            text_color=INK,
            border_width=0,
            corner_radius=0,
            font=(MONO_FONT, 13),
            scrollbar_button_color='#D1D7CF',
            scrollbar_button_hover_color='#B2BBB0',
            height=80,
        )
        self.link_text.pack(fill='both', expand=True, padx=14, pady=12)
        self.link_text.bind('<KeyRelease>', lambda _: self._update_link_count())
        self.link_text.bind('<<Paste>>', lambda _: self.root.after_idle(self._update_link_count))

        self._refresh_format_chips()
        self._refresh_extras_trigger_labels()
        self._update_link_count()

    def _clear_links(self) -> None:
        self.link_text.delete('1.0', 'end')
        self._update_link_count()

    def _update_link_count(self) -> None:
        raw = self.link_text.get('1.0', 'end')
        has_text = bool(raw.strip())
        urls = list(
            dict.fromkeys(
                re.sub(r'^http://', 'https://', url.rstrip(').,，。；;）】\'"'))
                for url in re.findall(r'https?://mp\.weixin\.qq\.com/[^\s<>"\'\]]+', raw)
            )
        )
        count = len(urls)
        if has_text and self.link_clear_btn.winfo_manager() != 'pack':
            self.link_clear_btn.pack(side='right', padx=(0, 4))
        elif not has_text and self.link_clear_btn.winfo_manager() == 'pack':
            self.link_clear_btn.pack_forget()

        if count > 0:
            self.link_count_badge.configure(
                text=f'已识别 {count} 条',
                text_color=GREEN,
                fg_color=GREEN_SOFT,
                font=(FONT, 11, 'bold'),
            )
            self.link_download_btn.configure(
                text=f' 开始下载 ({count})',
                width=126 if count < 10 else 134,
                state='normal',
                fg_color=GREEN,
            )
            self.link_images_btn.configure(state='normal', text_color=INK)
        else:
            self.link_count_badge.configure(
                text='等待粘贴',
                text_color=MUTED,
                fg_color=WHITE,
                font=(FONT, 11, 'normal'),
            )
            self.link_download_btn.configure(
                text=' 开始下载',
                width=112,
                state='disabled',
                fg_color=GREEN_DISABLED,
            )
            self.link_images_btn.configure(state='disabled', text_color=MUTED)

    def _build_downloads(self, parent: ctk.CTkFrame) -> None:
        header = self._box(parent)
        header.pack(fill='x')
        left = self._box(header)
        left.pack(side='left')
        self.label(left, '下载中心', size=26, bold=True).pack(anchor='w')
        self.download_summary = tk.Label(
            left,
            text='所有下载任务都保存在本机，失败项目可重新尝试。',
            font=self._tk_font(12),
            fg=MUTED,
            bg=BG,
            anchor='w',
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=0,
        )
        self.download_summary.pack(anchor='w', pady=(4, 0))

        buttons = self._box(header)
        buttons.pack(side='right', pady=(4, 0))
        self.pause_download_btn = self.button(buttons, '暂停队列', self.toggle_queue, width=106, height=34, icon_name='pause', icon_size=13)
        self.pause_download_btn.pack(side='left', padx=(0, 8))
        self.button(buttons, '重试失败', self.retry_failed, width=102, height=34, icon_name='refresh', icon_size=13).pack(side='left', padx=(0, 8))
        self.button(buttons, '打开保存目录', self.open_directory, width=134, height=34, icon_name='folder', icon_size=14).pack(side='left')

        # 汇总进度条卡片
        self.progress_card = ctk.CTkFrame(parent, fg_color=WHITE, bg_color=BG, corner_radius=11, border_width=1, border_color=LINE)
        self.progress_card.pack(fill='x', pady=(14, 12))
        prog_top = self._box(self.progress_card)
        prog_top.pack(fill='x', padx=16, pady=(11, 6))
        self.progress_title = tk.Label(
            prog_top,
            text='暂无进行中的下载任务',
            font=self._tk_font(12, bold=True),
            fg=INK,
            bg=WHITE,
            anchor='w',
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=0,
        )
        self.progress_title.pack(side='left')
        self.progress_pct_label = tk.Label(
            prog_top,
            text='0 / 0',
            font=self._tk_font(12, bold=True),
            fg=GREEN,
            bg=WHITE,
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=0,
        )
        self.progress_pct_label.pack(side='right')
        self.progress_bar = ctk.CTkProgressBar(
            self.progress_card,
            height=6,
            corner_radius=3,
            fg_color=SURFACE_SUBTLE,
            bg_color=WHITE,
            progress_color=GREEN,
        )
        self.progress_bar.pack(fill='x', padx=16, pady=(0, 12))
        self.progress_bar.set(0)

        # 可折叠底部最近动态条（默认单行收起，释放主列表空间）
        self.log_drawer = ctk.CTkFrame(parent, fg_color=SURFACE_SUBTLE, bg_color=BG, corner_radius=10, border_width=1, border_color=LINE)
        self.log_drawer.pack(side='bottom', fill='x', pady=(10, 0))
        log_bar = self._box(self.log_drawer)
        log_bar.pack(fill='x', padx=14, pady=7)
        self.latest_log_label = tk.Label(
            log_bar,
            text='最新动态：准备就绪',
            font=self._tk_font(11),
            fg=MUTED,
            bg=SURFACE_SUBTLE,
            anchor='w',
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=0,
        )
        self.latest_log_label.pack(side='left', fill='x', expand=True)
        self.log_toggle_btn = ctk.CTkButton(
            log_bar,
            text='展开日志 ▾',
            command=self._toggle_log_drawer,
            width=78,
            height=22,
            corner_radius=6,
            fg_color=SURFACE_SUBTLE,
            bg_color=SURFACE_SUBTLE,
            hover_color=SURFACE_HOVER,
            text_color=GREEN,
            font=(FONT, 11, 'bold'),
        )
        self.log_toggle_btn.pack(side='right')
        self.log_text = ctk.CTkTextbox(
            self.log_drawer,
            height=92,
            fg_color='#F1F3EE',
            bg_color=SURFACE_SUBTLE,
            text_color='#4C5C4B',
            font=(MONO_FONT, 11),
            corner_radius=8,
        )
        self.log_text.configure(state='disabled')

        self.task_rows = ctk.CTkScrollableFrame(
            parent,
            height=60,
            fg_color=WHITE,
            bg_color=BG,
            corner_radius=11,
            border_width=1,
            border_color=LINE,
            scrollbar_fg_color=WHITE,
            scrollbar_button_color='#D1D7CF',
            scrollbar_button_hover_color='#B2BBB0',
        )
        self.task_rows.pack(fill='both', expand=True)

    def _toggle_log_drawer(self) -> None:
        self.log_expanded = not self.log_expanded
        if self.log_expanded:
            self.log_text.pack(fill='x', padx=12, pady=(0, 10))
            self.log_toggle_btn.configure(text='收起日志 ▴')
        else:
            self.log_text.pack_forget()
            self.log_toggle_btn.configure(text='展开日志 ▾')

    def _build_settings(self, parent: ctk.CTkFrame) -> None:
        self.label(parent, '设置', size=26, bold=True).pack(anchor='w', pady=(0, 14))

        scroll = ctk.CTkScrollableFrame(
            parent,
            fg_color=BG,
            bg_color=BG,
            corner_radius=0,
            scrollbar_fg_color=BG,
            scrollbar_button_color='#D1D7CF',
            scrollbar_button_hover_color='#B2BBB0',
        )
        scroll.pack(fill='both', expand=True)

        card = ctk.CTkFrame(scroll, fg_color=WHITE, bg_color=BG, corner_radius=11, border_width=1, border_color=LINE)
        card.pack(fill='x', padx=(0, 4))

        # 保存位置区
        dir_row = self._box(card)
        dir_row.pack(fill='x', padx=24, pady=18)
        dir_info = self._box(dir_row)
        dir_info.pack(side='left', fill='x', expand=True)
        self.label(dir_info, '保存位置', size=15, bold=True).pack(anchor='w')
        self.settings_path = self.label(dir_info, str(self.output_dir), size=12, color=MUTED, anchor='w', wraplength=440)
        self.settings_path.pack(anchor='w', pady=(5, 0))
        self.button(dir_row, '更换目录', self.choose_directory, width=116, height=34, icon_name='folder', icon_size=14).pack(side='right')

        ctk.CTkFrame(card, height=1, fg_color=LINE_SUBTLE, bg_color=WHITE, corner_radius=0).pack(fill='x', padx=24)

        # 微信连接区
        conn_section = self._box(card)
        conn_section.pack(fill='x', padx=24, pady=18)
        self.label(conn_section, '微信连接与本机代理', size=15, bold=True).pack(anchor='w')
        self.settings_connection = self.label(conn_section, '正在检查连接…', size=12, color=MUTED, wraplength=540, justify='left')
        self.settings_connection.pack(anchor='w', pady=(6, 12))
        btn_row = self._box(conn_section)
        btn_row.pack(fill='x', pady=(0, 12))
        self.button(btn_row, '连接 / 断开微信', self.toggle_connection, width=136, height=34).pack(side='left', padx=(0, 10))
        self.button(btn_row, '恢复连接', lambda: self.run(lambda: self.engine.start(False)), width=106, height=34, icon_name='refresh', icon_size=13).pack(side='left')
        self.label(
            conn_section,
            '连接期间使用本机代理；断开或退出会自动恢复连接前的网络设置。首次连接需要确认本机证书。',
            size=11,
            color=MUTED,
            wraplength=540,
            justify='left',
        ).pack(anchor='w')

        # 关于、版本更新与许可卡片
        notice = ctk.CTkFrame(scroll, fg_color=WHITE, bg_color=BG, corner_radius=11, border_width=1, border_color=LINE)
        notice.pack(fill='x', pady=(14, 6), padx=(0, 4))
        notice_inner = self._box(notice)
        notice_inner.pack(fill='x', padx=24, pady=18)
        self.label(notice_inner, f'公众号下载助手 v{APP_VERSION}', size=14, bold=True).pack(anchor='w')
        self.label(
            notice_inner,
            '文章正文、配图、文章数据与留言仅保存在本机，不上传云端。历史列表取决于微信当前可见内容和有效会话。',
            size=12,
            color=MUTED,
            wraplength=540,
            justify='left',
        ).pack(anchor='w', pady=(6, 6))
        self.settings_update_status = self.label(
            notice_inner,
            '点击「检测更新」可从 GitHub 获取最新版本并支持应用内更新。',
            size=12,
            color=MUTED,
            wraplength=540,
            justify='left',
        )
        self.settings_update_status.pack(anchor='w', pady=(0, 12))
        self.update_checking = False
        notice_btns = self._box(notice_inner)
        notice_btns.pack(fill='x')
        self.update_check_btn = self.button(
            notice_btns,
            '检测更新',
            self.check_updates_interactive,
            primary=True,
            width=120,
            height=34,
            icon_name='refresh',
            icon_size=13,
        )
        self.update_check_btn.pack(side='left', padx=(0, 10))
        self.button(notice_btns, '第三方组件与许可', self.show_licenses, width=156, height=34).pack(side='left')

    def post(self, callback: Callable[[], None]) -> None:
        if not self.closed:
            self.events.put(callback)

    def _drain(self) -> None:
        if self.closed:
            return
        for _ in range(120):
            try:
                self.events.get_nowait()()
            except queue.Empty:
                break
            except Exception as exc:
                LOGGER.exception('界面事件回调执行失败: %s', exc)
                self.log('界面更新未完成，请切换页面重试。')
        if not self.closed:
            self.root.after(70, self._drain)
            if self._redraw_requested.is_set():
                self._redraw_requested.clear()
                try:
                    self._redraw()
                except Exception:
                    LOGGER.exception('下载助手界面刷新失败')

    def run(self, operation: Callable[[], Any], on_success: Optional[Callable[[Any], None]] = None) -> None:
        def worker() -> None:
            try:
                result = operation()
                if on_success:
                    self.post(lambda r=result: on_success(r))
            except Exception as exc:
                text = str(exc) if isinstance(exc, DownloadError) else '操作未完成，请检查连接后再试。'
                self.log(text)
                self.post(lambda msg=text: messagebox.showerror('操作未完成', msg, parent=self.root))
            finally:
                self.post(self._operation_finished)

        self._operation_count += 1
        self.operation_busy = True
        self.connect_btn.configure(state='disabled')
        threading.Thread(target=worker, daemon=True).start()

    def _operation_finished(self) -> None:
        self._operation_count = max(0, self._operation_count - 1)
        self.operation_busy = self._operation_count > 0
        if not self.operation_busy and not self.closing:
            self.connect_btn.configure(state='normal')
        self._update_connection()
        self.changed()

    def _update_connection(self) -> None:
        connected = self.engine.connected
        pill_bg = GREEN_SOFT if connected else '#EAECE6'
        self.connection_pill.configure(fg_color=pill_bg)
        self.connection_dot.configure(fg_color=GREEN if connected else MUTED, bg_color=pill_bg)
        tk.Frame.configure(self.connection_dot, bg=pill_bg)
        self.connection_badge.configure(
            text='微信已连接' if connected else '未连接微信',
            fg=GREEN if connected else MUTED,
            bg=pill_bg,
        )
        self.connect_btn.configure(text='断开连接' if connected else '连接微信')
        self.settings_connection.configure(text=self.engine.state)
        if self.closing:
            self.hint.configure(text='正在保存当前文章并恢复网络设置，请稍候…')

    def _is_biz_deleted(self, biz: Optional[str]) -> bool:
        if not biz:
            return False
        now = time.monotonic()
        with self._deleted_lock:
            return self.deleted_biz_until.get(biz, 0) > now

    def _refresh(self) -> None:
        if self.closed:
            return
        if self.engine.process and self.engine.process.poll() is not None:
            self.engine.connected = False
            self.engine.state = '连接已断开，点击连接微信重新尝试。'
            self._update_connection()
        if not self.refresh_busy and self.engine.process and self.engine.process.poll() is None:
            self.refresh_busy = True
            selected = self.selected_biz
            web_statuses = (
                {ticket: status for ticket, status in self._web_download_statuses.items() if status != 'submitting'}
                if self.engine.connected else None
            )

            def worker() -> None:
                try:
                    if web_statuses is not None:
                        try:
                            requests = self.engine.sync_web_downloads(web_statuses)
                            self.post(lambda: self._apply_web_downloads(requests, web_statuses))
                        except DownloadError:
                            pass
                    accounts = self.engine.accounts()
                    accounts = [a for a in accounts if not self._is_biz_deleted(a.get('biz'))]
                    self.store.sync_accounts(accounts)
                    state = self.engine.scan(selected) if selected and not self._is_biz_deleted(selected) else {}
                    if selected and state.get('articles') and not self._is_biz_deleted(selected):
                        self.store.merge(selected, state['articles'])
                    self.post(lambda s=state, b=selected: self._apply_refresh(s, b))
                except DownloadError:
                    pass
                finally:
                    self.post(lambda: setattr(self, 'refresh_busy', False))

            threading.Thread(target=worker, daemon=True).start()
        self.root.after(2000, self._refresh)

    def _apply_web_downloads(self, requests: list[dict[str, str]], reported: dict[str, str]) -> None:
        for ticket, status in reported.items():
            if status != 'queued' and self._web_download_statuses.get(ticket) == status:
                self._web_download_statuses.pop(ticket, None)
        if self.closing or not self.engine.connected:
            return
        pending = {request['id']: request['url'] for request in requests if request['id'] not in self._web_download_statuses}
        if not pending:
            return
        formats = self.formats()
        if not formats:
            self._web_download_statuses.update(dict.fromkeys(pending, 'unconfigured'))
            return
        self._web_download_statuses.update(dict.fromkeys(pending, 'submitting'))
        threading.Thread(
            target=self._enqueue_web_downloads,
            args=(pending, formats, bool(self.include_stats_var.get()), self.exports.output_dir),
            daemon=True,
            name='web-download-submission',
        ).start()

    def _enqueue_web_downloads(self, pending: dict[str, str], formats: list[str], include_stats: bool, output: Path) -> None:
        for ticket, url in pending.items():
            def on_complete(saved: bool, job: str = ticket) -> None:
                self.post(lambda: self._set_web_download_status(job, 'done' if saved else 'failed'))

            try:
                items = self.store.add_urls([url])
                if not items:
                    raise DownloadError('找不到这篇文章。')
                added, _ = self.exports.enqueue(
                    items, formats, include_stats=include_stats, on_complete=on_complete, output_dir=output,
                )
                if added:
                    status = 'queued'
                elif self.store.complete(items[0], formats, include_stats=include_stats, output_dir=output):
                    status = 'saved'
                else:
                    status = 'active'
            except Exception:
                LOGGER.exception('网页下载入队失败')
                status = 'rejected'
            self.post(lambda job=ticket, result=status: self._set_web_download_status(job, result))

    def _set_web_download_status(self, ticket: str, status: str) -> None:
        if self._web_download_statuses.get(ticket) in ('submitting', 'queued'):
            self._web_download_statuses[ticket] = status

    def _apply_refresh(self, state: dict[str, Any], biz: Optional[str]) -> None:
        if state and biz:
            self.scan_states[biz] = state
        if state and biz == self.selected_biz:
            self.scan_state = state
        self._update_connection()
        self._update_downloads_badge()
        self._render_accounts()
        if self.view == 'library':
            self._render_rows()
        elif self.view == 'downloads':
            self._render_downloads()

    def changed(self) -> None:
        self._redraw_requested.set()

    def _redraw(self) -> None:
        self._update_downloads_badge()
        self._render_accounts()
        if self.view == 'library':
            self._render_rows()
        elif self.view == 'downloads':
            self._render_downloads()

    def _update_downloads_badge(self) -> None:
        active_cnt = self.store.active_download_count()
        if active_cnt > 0:
            label_text = str(active_cnt) if active_cnt < 100 else '99+'
            self.downloads_badge.configure(text=label_text, width=max(22, 10 + len(label_text) * 7))
            if self.downloads_badge.winfo_manager() != 'pack':
                self.downloads_badge.pack(side='right', padx=(0, 10))
        elif self.downloads_badge.winfo_manager() == 'pack':
            self.downloads_badge.pack_forget()

    def _update_account_batch_bar(self, accounts: Optional[list[dict[str, Any]]] = None) -> None:
        if accounts is None:
            accounts = self.store.accounts()
        valid_bizs = {a['biz'] for a in accounts}
        self.batch_account_bizs.intersection_update(valid_bizs)
        if not accounts and self.account_batch_mode:
            self.account_batch_mode = False
            self.batch_account_bizs.clear()

        manage_text = '完成' if self.account_batch_mode else '管理'
        manage_state = 'normal' if accounts else 'disabled'
        if (self.account_manage_btn.cget('text') != manage_text
                or self.account_manage_btn.cget('state') != manage_state):
            self.account_manage_btn.configure(
                state=manage_state,
                text=manage_text,
                text_color=SIDE_TEXT if self.account_batch_mode else (SIDE_MUTED if accounts else '#5C7468'),
                fg_color=SIDE_ACTIVE if self.account_batch_mode else SIDE,
                hover_color=SIDE_ACTIVE if self.account_batch_mode else SIDE_HOVER,
            )

        if self.account_batch_mode:
            selected_cnt = len(self.batch_account_bizs)
            select_text = '取消全选' if selected_cnt == len(accounts) else '全选'
            if self.account_batch_select_all_btn.cget('text') != select_text:
                self.account_batch_select_all_btn.configure(text=select_text)
            delete_text = f'删除 ({selected_cnt})'
            if self.account_batch_delete_btn.cget('text') != delete_text:
                self.account_batch_delete_btn.configure(
                    text=delete_text,
                    state='normal' if selected_cnt else 'disabled',
                    fg_color=DANGER if selected_cnt else '#354F44',
                    text_color='white' if selected_cnt else SIDE_MUTED,
                )
            if self.account_batch_bar.winfo_manager() != 'pack':
                self.account_batch_bar.pack(fill='x', padx=14, pady=(8, 0), after=self.account_heading)
        elif self.account_batch_bar.winfo_manager() == 'pack':
            self.account_batch_bar.pack_forget()

    def _sync_account_row_style(self, biz: str, widgets: dict[str, Any]) -> None:
        """在现有行内切换复选框、按钮和高亮，只重绘变化的内容。"""
        row = widgets['row']
        cb = widgets['cb']
        avatar_lbl = widgets['avatar_lbl']
        name_lbl = widgets['name_lbl']
        count_lbl = widgets['count_lbl']
        del_btn = widgets['del_btn']
        cb_var = widgets['cb_var']
        hovered = biz == self._hovered_account_biz
        checked = biz in self.batch_account_bizs
        active = checked if self.account_batch_mode else biz == self.selected_biz
        bg = SIDE_ACTIVE if active else (SIDE_HOVER if hovered else SIDE)

        if row.cget('fg_color') != bg:
            row.configure(fg_color=bg)
            name_lbl.configure(bg=bg)
            count_lbl.configure(bg=bg)
            avatar_lbl.configure(fg_color=bg, bg_color=bg)
            tk.Frame.configure(avatar_lbl, bg=bg)
            # CTkFrame 已经同步子控件的画布底色，单独同步原生 Tk 容器。
            tk.Frame.configure(cb, bg=bg)
            del_btn.configure(fg_color=bg)
            tk.Frame.configure(del_btn, bg=bg)

        name_font = self._tk_font(13, bold=active)
        if widgets['name_font'] != name_font:
            name_lbl.configure(font=name_font)
            widgets['name_font'] = name_font
        if cb_var.get() != checked:
            cb_var.set(checked)
        if self.account_batch_mode and not cb.winfo_manager():
            cb.pack(side='left', padx=(8, 4), before=avatar_lbl)
            avatar_lbl.pack_configure(padx=(2, 7))
        elif not self.account_batch_mode and cb.winfo_manager():
            cb.pack_forget()
            avatar_lbl.pack_configure(padx=(9, 8))

        name = widgets['account']['name']
        max_chars = 7 if self.account_batch_mode else 9
        display_name = name[:max_chars] + ('…' if len(name) > max_chars else '')
        if name_lbl.cget('text') != display_name:
            name_lbl.configure(text=display_name)

        show_delete = hovered and not self.account_batch_mode
        if show_delete and not del_btn.winfo_manager():
            count_lbl.pack_forget()
            del_btn.pack(side='right', padx=(2, 6))
        elif not show_delete and not count_lbl.winfo_manager():
            del_btn.pack_forget()
            count_lbl.pack(side='right', padx=(4, 10))

    def _set_hovered_account(self, biz: Optional[str]) -> None:
        """统一管理侧栏单行 Hover 状态，避免快速滑过或弹窗取消后残留阴影。"""
        prev = self._hovered_account_biz
        if prev == biz:
            return
        self._hovered_account_biz = biz
        for changed_biz in (prev, biz):
            if changed_biz is not None and changed_biz in self._account_row_widgets:
                self._sync_account_row_style(changed_biz, self._account_row_widgets[changed_biz])

    def _on_account_box_leave(self, event: tk.Event) -> None:
        container = self.account_box._parent_frame
        target = container.winfo_containing(event.x_root, event.y_root)
        if _is_descendant(target, container):
            return
        self._set_hovered_account(None)

    def _sync_account_row_styles(self) -> None:
        """原地更新侧栏公众号行的选中/勾选高亮，避免销毁重建导致闪屏。"""
        for biz, widgets in self._account_row_widgets.items():
            self._sync_account_row_style(biz, widgets)

    def toggle_account_batch_mode(self) -> None:
        accounts = self.store.accounts()
        if not accounts and not self.account_batch_mode:
            self.toast.show('当前没有可管理的公众号', kind='info')
            return
        self._hovered_account_biz = None
        self.account_batch_mode = not self.account_batch_mode
        self.batch_account_bizs.clear()
        self._render_accounts()

    def toggle_account_batch_item(self, biz: str, checked: Optional[bool] = None) -> None:
        if not self.account_batch_mode:
            return
        want = (biz not in self.batch_account_bizs) if checked is None else bool(checked)
        if want:
            self.batch_account_bizs.add(biz)
        else:
            self.batch_account_bizs.discard(biz)
        self._update_account_batch_bar()
        self._sync_account_row_styles()

    def toggle_select_all_accounts(self) -> None:
        accounts = self.store.accounts()
        all_bizs = {a['biz'] for a in accounts}
        if self.batch_account_bizs == all_bizs:
            self.batch_account_bizs.clear()
        else:
            self.batch_account_bizs = set(all_bizs)
        self._update_account_batch_bar(accounts)
        self._sync_account_row_styles()

    def _render_accounts(self) -> None:
        accounts = self.store.accounts()
        counts = self.store.article_counts()
        auto_pick_biz: Optional[str] = None
        if not self.selected_biz and accounts:
            saved = self.store.settings().get('selected_biz')
            preferred = next((a for a in accounts if a['biz'] == saved), None)
            if preferred is None:
                preferred = max(accounts, key=lambda a: counts[a['biz']])
            auto_pick_biz = preferred['biz']
            self.selected_biz = auto_pick_biz
            self.store.set_setting('selected_biz', auto_pick_biz)
            self.scan_state = self.scan_states.get(auto_pick_biz, {})

        self._update_account_batch_bar(accounts)
        valid_bizs = {account['biz'] for account in accounts}
        for biz in self._account_row_widgets.keys() - valid_bizs:
            self._account_row_widgets.pop(biz)['row'].destroy()
        if self._hovered_account_biz not in valid_bizs:
            self._hovered_account_biz = None

        if accounts and self.account_empty_label.winfo_manager():
            self.account_empty_label.pack_forget()
        elif not accounts and not self.account_empty_label.winfo_manager():
            self.account_empty_label.pack(anchor='w', padx=12, pady=12)

        rows = []
        for account in accounts:
            biz = account['biz']
            widgets = self._account_row_widgets.get(biz)
            if widgets is None:
                widgets = self._build_account_row(account)
                self._account_row_widgets[biz] = widgets
                widgets['row'].pack(fill='x', pady=2, padx=2)
            elif widgets['account']['name'] != account['name']:
                widgets['avatar_lbl'].configure(image=self.icons.avatar(biz, account['name'], 22))
            widgets['account'] = account
            count_text = str(counts[biz]) if counts[biz] else ''
            if widgets['count_lbl'].cget('text') != count_text:
                widgets['count_lbl'].configure(text=count_text)
            self._sync_account_row_style(biz, widgets)
            rows.append(widgets['row'])

        if rows and self.account_box.pack_slaves() != rows:
            # 保留现有控件，只在新增或改名影响排序时调整位置。
            for index in range(len(rows) - 2, -1, -1):
                rows[index].pack_configure(before=rows[index + 1])

        if auto_pick_biz:
            self.table_signature = None
            if self.view == 'library':
                self._render_rows()
            self.root.after(10, self._refresh_once)

    def _build_account_row(self, account: dict[str, Any]) -> dict[str, Any]:
        biz = account['biz']
        row = ctk.CTkFrame(self.account_box, fg_color=SIDE, bg_color=SIDE, corner_radius=8, height=38)
        row.pack_propagate(False)

        cb_var = tk.BooleanVar(master=row, value=False)
        cb = ctk.CTkCheckBox(
            row,
            text='',
            variable=cb_var,
            width=18,
            height=18,
            checkbox_width=16,
            checkbox_height=16,
            corner_radius=4,
            fg_color=GREEN,
            hover_color=GREEN_HOVER,
            border_color=SIDE_MUTED,
            bg_color=SIDE,
            command=lambda: self.toggle_account_batch_item(biz, cb_var.get()),
        )
        avatar_lbl = ctk.CTkLabel(
            row,
            text='',
            image=self.icons.avatar(biz, account['name'], 22),
            width=22,
            height=22,
            fg_color=SIDE,
            bg_color=SIDE,
        )
        avatar_lbl.pack(side='left', padx=(9, 8))

        name_font = self._tk_font(13)
        name_lbl = tk.Label(
            row,
            font=name_font,
            fg=SIDE_TEXT,
            bg=SIDE,
            anchor='w',
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=0,
        )
        name_lbl.pack(side='left', fill='x', expand=True)

        count_lbl = tk.Label(
            row,
            font=self._tk_font(11),
            fg=SIDE_MUTED,
            bg=SIDE,
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=0,
        )
        count_lbl.pack(side='right', padx=(4, 10))

        del_btn = ctk.CTkButton(
            row,
            text='',
            image=self.icons.get('close', SIDE_MUTED, 11),
            width=22,
            height=22,
            corner_radius=6,
            fg_color=SIDE,
            bg_color=SIDE,
            hover_color=DANGER_HOVER,
            command=lambda: self.delete_account(self._account_row_widgets[biz]['account']),
        )

        def on_row_enter(_event: tk.Event) -> None:
            self._set_hovered_account(biz)

        def on_row_leave(event: tk.Event) -> None:
            target = row.winfo_containing(event.x_root, event.y_root)
            if not _is_descendant(target, row) and self._hovered_account_biz == biz:
                self._set_hovered_account(None)

        for widget in (row, avatar_lbl, name_lbl, count_lbl, cb, del_btn):
            widget.bind('<Enter>', on_row_enter)
            widget.bind('<Leave>', on_row_leave)
        for widget in (row, avatar_lbl, name_lbl, count_lbl):
            widget.bind('<Button-1>', lambda _: self.select_account(biz))

        return {
            'account': account,
            'row': row,
            'cb': cb,
            'avatar_lbl': avatar_lbl,
            'name_lbl': name_lbl,
            'name_font': name_font,
            'count_lbl': count_lbl,
            'del_btn': del_btn,
            'cb_var': cb_var,
        }

    def _remove_accounts(self, targets: list[dict[str, Any]]) -> None:
        """统一执行单个或批量移除公众号：预先切换选中项，单次重绘避免闪屏。"""
        if not targets:
            return
        bizs = [a['biz'] for a in targets]
        biz_set = set(bizs)
        names = [a['name'] for a in targets]
        now = time.monotonic()
        with self._deleted_lock:
            for biz in bizs:
                self.deleted_biz_until[biz] = now + 40
        for biz in bizs:
            self.scan_states.pop(biz, None)

        self.store.delete_accounts(biz_set, remove_articles=True)
        self.batch_account_bizs.difference_update(biz_set)
        self.account_batch_mode = False

        remaining = self.store.accounts()
        switched_selection = False
        if self.selected_biz in biz_set:
            switched_selection = True
            self.selected_ids.clear()
            self.page = 1
            if remaining:
                next_biz = remaining[0]['biz']
                self.selected_biz = next_biz
                self.store.set_setting('selected_biz', next_biz)
                self.scan_state = self.scan_states.get(next_biz, {})
            else:
                self.selected_biz = None
                self.scan_state = {}

        self._redraw()

        if switched_selection and self.selected_biz:
            self.root.after(20, self._refresh_once)

        if len(targets) == 1:
            self.toast.show(f'已移除公众号「{names[0]}」', kind='info')
        else:
            self.toast.show(f'已批量移除 {len(targets)} 个公众号', kind='info')

        def worker() -> None:
            for biz, name in zip(bizs, names):
                self.engine.delete_account(biz)
                self.log(f'已移除公众号：{name}')

        threading.Thread(target=worker, daemon=True).start()

    def delete_account(self, account: dict[str, Any]) -> None:
        self._set_hovered_account(None)
        name = account['name']
        confirmed = show_confirm_modal(
            self.root,
            title='移除公众号',
            message=f'确定从列表中移除公众号「{name}」吗？\n\n仅移除左侧列表、会话和文章索引，已下载到本地硬盘的文件不会被删除。',
            confirm_text='确认移除',
            cancel_text='取消',
            danger=True,
        )
        if not confirmed:
            return
        self._remove_accounts([account])

    def delete_selected_accounts(self) -> None:
        if not self.batch_account_bizs:
            return
        accounts = self.store.accounts()
        targets = [a for a in accounts if a['biz'] in self.batch_account_bizs]
        if not targets:
            return
        if len(targets) <= 3:
            names_preview = '、'.join(f'「{a["name"]}」' for a in targets)
            summary = f'确定从列表中移除 {names_preview} 共 {len(targets)} 个公众号吗？'
        else:
            names_preview = '、'.join(f'「{a["name"]}」' for a in targets[:3])
            summary = f'确定从列表中移除 {names_preview} 等 {len(targets)} 个公众号吗？'
        confirmed = show_confirm_modal(
            self.root,
            title='批量移除公众号',
            message=f'{summary}\n\n仅移除左侧列表、会话和文章索引，已下载到本地硬盘的文件不会被删除。',
            confirm_text=f'移除 {len(targets)} 个',
            cancel_text='取消',
            danger=True,
        )
        if not confirmed:
            return
        self._remove_accounts(targets)

    def select_account(self, biz: str) -> None:
        if self.account_batch_mode:
            self.toggle_account_batch_item(biz)
            return
        if biz == self.selected_biz and self.view == 'library':
            return
        self.selected_biz = biz
        self.store.set_setting('selected_biz', biz)
        self.selected_ids.clear()
        self.page = 1
        self.scan_state = self.scan_states.get(biz, {})
        self._sync_account_row_styles()
        self.show_view('library')
        self.root.after(10, self._refresh_once)

    def _refresh_once(self) -> None:
        if not self.selected_biz:
            return
        biz = self.selected_biz

        def worker() -> None:
            try:
                if self._is_biz_deleted(biz):
                    return
                state = self.engine.scan(biz)
                if self._is_biz_deleted(biz):
                    return
                if state.get('articles'):
                    self.store.merge(biz, state['articles'])
                self.post(lambda: (not self._is_biz_deleted(biz)) and self._set_scan(biz, state))
            except DownloadError:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _set_scan(self, biz: str, state: dict[str, Any]) -> None:
        self.scan_states[biz] = state
        if biz == self.selected_biz:
            self.scan_state = state
            previous = state.get('options') or {}
            label = {'all': '全部历史', 'recent': '最近30篇', 'date': '自定义日期'}.get(previous.get('mode'))
            if label:
                self.scope.set(label)
                self.scope_changed(label)
                if previous.get('mode') == 'date':
                    for entry, key in ((self.after_date, 'after'), (self.before_date, 'before')):
                        if previous.get(key):
                            date_text = _format_short_date(previous[key])
                            if date_text != '—':
                                entry.delete(0, 'end')
                                entry.insert(0, date_text)
            self._render_rows()

    def show_view(self, key: str) -> None:
        self._close_extras_popover()
        view_changed = self._active_view != key
        self.view = key
        if view_changed:
            for name in self.pages:
                active = name == key
                bg = SIDE_ACTIVE if active else (SIDE_HOVER if name == self._hovered_nav_key else SIDE)
                self._apply_nav_row_bg(name, bg, bold=active)
            self.pages[key].tkraise()
            self._active_view = key
        acc_name = next((a['name'] for a in self.store.accounts() if a['biz'] == self.selected_biz), '')
        titles = {
            'library': '文章库' + (' / ' + acc_name if acc_name else ''),
            'links': '链接下载',
            'downloads': '下载中心',
            'settings': '设置',
        }
        self.breadcrumb.configure(text=titles[key])
        if key == 'library':
            self._render_rows()
        elif key == 'downloads':
            self._render_downloads()
        elif key == 'links':
            self._update_link_count()

    def filter_status(self, status: str) -> None:
        self.status_filter = status
        self.page = 1
        self.table_signature = None
        self._render_rows()

    def _search_changed(self) -> None:
        has_text = bool(self.search.get().strip())
        if has_text and self.search_clear_btn.winfo_manager() != 'pack':
            self.search_clear_btn.pack(side='right', padx=(2, 6))
        elif not has_text and self.search_clear_btn.winfo_manager() == 'pack':
            self.search_clear_btn.pack_forget()
        self.page = 1
        self.table_signature = None
        self._render_rows()

    def _clear_search(self) -> None:
        self.search_entry.delete(0, 'end')
        self.search.set('')

    def _on_table_resize(self, event: tk.Event) -> None:
        width = int(getattr(event, 'width', 0))
        if abs(width - self._last_table_width) < 28:
            return
        self._last_table_width = width
        if self._resize_after_id:
            try:
                self.root.after_cancel(self._resize_after_id)
            except tk.TclError:
                pass
        self._resize_after_id = self.root.after(140, self._rerender_after_resize)

    def _rerender_after_resize(self) -> None:
        self._resize_after_id = None
        if self.view == 'library':
            self.table_signature = None
            self._render_rows()

    def filtered_articles(self, items: Optional[list[dict[str, Any]]] = None) -> list[dict[str, Any]]:
        if items is None:
            items = self.store.articles(self.selected_biz) if self.selected_biz else []
        return self._filter_articles(items, self.search.get().strip().lower(), self.status_filter)

    @staticmethod
    def _filter_articles(items: list[dict[str, Any]], query: str, status_filter: str) -> list[dict[str, Any]]:
        def matches(item: dict[str, Any]) -> bool:
            status = item.get('status', 'pending')
            status_ok = (
                status_filter == 'all'
                or status == status_filter
                or (status_filter == 'pending' and status in ('pending', 'paused', 'missing'))
            )
            return status_ok and (not query or query in item['title'].lower())

        return [item for item in items if matches(item)]

    def _render_pager(self, pages: int) -> None:
        pager_sig = (self.page, pages)
        if pager_sig == self._pager_signature:
            return
        self._pager_signature = pager_sig
        for child in self.pager_buttons_frame.winfo_children():
            child.destroy()

        ctk.CTkButton(
            self.pager_buttons_frame,
            text='‹',
            command=lambda: self.turn_page(-1),
            width=30,
            height=28,
            corner_radius=7,
            fg_color=WHITE,
            bg_color=WHITE,
            hover_color=SURFACE_HOVER,
            text_color=INK if self.page > 1 else '#BCC3BC',
            border_width=1,
            border_color=LINE,
            font=(FONT, 14),
            state='normal' if self.page > 1 else 'disabled',
        ).pack(side='left', padx=(0, 4))

        for token in _build_page_tokens(self.page, pages):
            if token == '…':
                self.label(self.pager_buttons_frame, '…', size=12, color=MUTED, width=20).pack(side='left', padx=2)
            else:
                page_num = int(token)
                is_current = page_num == self.page
                ctk.CTkButton(
                    self.pager_buttons_frame,
                    text=str(page_num),
                    command=lambda p=page_num: self.go_page(p),
                    width=30,
                    height=28,
                    corner_radius=7,
                    fg_color=GREEN if is_current else WHITE,
                    bg_color=WHITE,
                    hover_color=GREEN_HOVER if is_current else SURFACE_HOVER,
                    text_color='white' if is_current else INK,
                    font=(FONT, 12, 'bold' if is_current else 'normal'),
                ).pack(side='left', padx=2)

        ctk.CTkButton(
            self.pager_buttons_frame,
            text='›',
            command=lambda: self.turn_page(1),
            width=30,
            height=28,
            corner_radius=7,
            fg_color=WHITE,
            bg_color=WHITE,
            hover_color=SURFACE_HOVER,
            text_color=INK if self.page < pages else '#BCC3BC',
            border_width=1,
            border_color=LINE,
            font=(FONT, 14),
            state='normal' if self.page < pages else 'disabled',
        ).pack(side='left', padx=(4, 0))

    def _apply_article_row_bg(self, widgets: dict[str, Any], bg: str) -> None:
        row = widgets['row']
        if not row.winfo_exists():
            return
        row.configure(fg_color=bg)
        for key in ('title_lbl', 'date_lbl'):
            lbl = widgets.get(key)
            if lbl is not None and lbl.winfo_exists():
                lbl.configure(bg=bg)
        for key in ('cb', 'status_lbl'):
            ctrl = widgets.get(key)
            if ctrl is not None and ctrl.winfo_exists():
                ctrl.configure(bg_color=bg)
                tk.Frame.configure(ctrl, bg=bg)
        action_btn = widgets.get('action_btn')
        if action_btn is not None and action_btn.winfo_exists():
            action_btn.configure(fg_color=bg, bg_color=bg)
            tk.Frame.configure(action_btn, bg=bg)

    def _set_hovered_article(self, item_id: Optional[str]) -> None:
        prev = self._hovered_article_id
        if prev == item_id:
            return
        if prev is not None and prev in self._article_row_widgets:
            prev_sel = prev in self.selected_ids
            self._apply_article_row_bg(self._article_row_widgets[prev], SURFACE_SELECTED if prev_sel else WHITE)
        self._hovered_article_id = item_id
        if item_id is not None and item_id in self._article_row_widgets and item_id not in self.selected_ids:
            self._apply_article_row_bg(self._article_row_widgets[item_id], SURFACE_HOVER)

    def _on_article_rows_leave(self, event: tk.Event) -> None:
        container = self.rows._parent_frame
        target = container.winfo_containing(event.x_root, event.y_root)
        if _is_descendant(target, container):
            return
        self._set_hovered_article(None)

    def _render_rows(self) -> None:
        if self.view != 'library':
            return
        accounts = self.store.accounts()
        name = next((a['name'] for a in accounts if a['biz'] == self.selected_biz), '公众号文章库')
        self.library_title.configure(text=name)
        self.library_subtitle.configure(
            text='管理历史文章，保存正文、配图、文章数据与精选留言。'
            if self.selected_biz
            else '连接微信，打开一篇文章，即可开始整理这个公众号的历史内容。'
        )
        self.breadcrumb.configure(text='文章库 / ' + name if self.selected_biz else '文章库')

        all_items = self.store.articles(self.selected_biz) if self.selected_biz else []
        counts = {
            'all': len(all_items),
            'done': sum(x['status'] == 'done' for x in all_items),
            'pending': sum(x['status'] in ('pending', 'paused', 'missing') for x in all_items),
            'failed': sum(x['status'] == 'failed' for x in all_items),
        }
        for key, widgets in self.stat_tabs.items():
            active = self.status_filter == key
            widgets['text'].configure(
                fg=GREEN if active else MUTED,
                font=self._tk_font(13, bold=active),
            )
            widgets['count'].configure(
                text=str(counts[key]),
                text_color=GREEN if active else MUTED,
                fg_color=GREEN_SOFT if active else SURFACE_SUBTLE,
                font=(FONT, 11, 'bold' if active else 'normal'),
            )
            widgets['indicator'].configure(fg_color=GREEN if active else BG)

        items = self.filtered_articles(all_items)
        pages = max(1, (len(items) + self.page_size - 1) // self.page_size)
        self.page = min(self.page, pages)
        page_items = items[(self.page - 1) * self.page_size : self.page * self.page_size]
        self.current_page_items = page_items

        self.total_label.configure(text=f'共 {len(items)} 篇' + (' · 列表为本次微信可见内容' if items else ''))
        self._render_pager(pages)

        state = self.scan_state
        self.scan_label.configure(text=state.get('message') or ('选择读取范围，点击“读取文章”。' if self.selected_biz else ''))
        running = state.get('status') == 'running'
        read_text = ' 继续读取' if state.get('status') == 'paused' else ' 读取中…' if running else ' 读取文章'
        self.read_btn.configure(text=read_text, state='disabled' if running or not self.selected_biz else 'normal')
        if running and self.pause_scan_btn.winfo_manager() != 'pack':
            self.pause_scan_btn.pack(side='left', padx=(0, 10), before=self.download_btn)
        elif not running and self.pause_scan_btn.winfo_manager() == 'pack':
            self.pause_scan_btn.pack_forget()

        sel_count = len(self.selected_ids)
        can_download = bool(sel_count or items) and not (self.closing or self.download_preparing)
        menu_bg = (GREEN if sel_count else GREEN_SOFT) if can_download else SURFACE_SUBTLE
        self.download_btn.set(self._download_menu_label())
        self.download_btn.configure(
            width=136 if sel_count else 112,
            fg_color=menu_bg,
            button_color=menu_bg,
            button_hover_color=GREEN_HOVER if sel_count else '#D8ECD6',
            text_color=WHITE if sel_count else GREEN,
            state='normal' if can_download else 'disabled',
        )

        scale = float(ctk.ScalingTracker.get_widget_scaling(self.table) or 1.0)
        table_logical_w = int(self.table.winfo_width() / scale) if self.table.winfo_width() > 100 else 760
        title_budget_px = max(240, table_logical_w - 310)

        if not page_items:
            signature = ('__empty__', bool(self.selected_biz), query_active(self))
        else:
            row_sig = tuple((x['id'], x['title'], x['status'], x.get('error'), x['id'] in self.selected_ids) for x in page_items)
            signature = (self.selected_biz, self.page, title_budget_px // 25, row_sig)
        if signature == self.table_signature:
            self.select_all_var.set(bool(page_items) and all(x['id'] in self.selected_ids for x in page_items))
            return
        self.table_signature = signature

        self._hovered_article_id = None
        self._article_row_widgets.clear()
        for child in self.rows.winfo_children():
            child.destroy()
        self.row_variables: dict[str, tk.BooleanVar] = {}
        self.select_all_var.set(bool(page_items) and all(x['id'] in self.selected_ids for x in page_items))

        if not page_items:
            empty = self._box(self.rows)
            empty.pack(fill='both', expand=True, pady=48)
            ctk.CTkLabel(
                empty,
                text='',
                image=self.icons.get('empty_doc', '#8FA395', 46),
                width=48,
                height=48,
                fg_color=WHITE,
                bg_color=WHITE,
            ).pack(pady=(0, 12))
            tk.Label(
                empty,
                text='还没有文章' if not query_active(self) else '没有找到匹配的文章',
                font=self._tk_font(17, bold=True),
                fg=INK,
                bg=WHITE,
                bd=0,
                highlightthickness=0,
                padx=0,
                pady=0,
            ).pack()
            tk.Label(
                empty,
                text='连接微信并打开文章，选择左侧公众号后读取历史。'
                if not self.selected_biz
                else '点击上方“读取文章”，或调整搜索与筛选条件。',
                font=self._tk_font(12),
                fg=MUTED,
                bg=WHITE,
                bd=0,
                highlightthickness=0,
                padx=0,
                pady=0,
            ).pack(pady=(8, 12))
            if not self.selected_biz:
                self.button(empty, '连接微信', self.toggle_connection, primary=True, width=124, height=36).pack(pady=4)
            return

        folder_icon = self.icons.get('folder', GREEN, 15)
        dl_icon = self.icons.get('download', GREEN, 15)

        for item in page_items:
            item_id = item['id']
            selected = item_id in self.selected_ids
            base_bg = SURFACE_SELECTED if selected else WHITE
            row = ctk.CTkFrame(self.rows, fg_color=base_bg, bg_color=WHITE, corner_radius=0, height=54)
            row.pack(fill='x')
            self._columns(row)

            var = tk.BooleanVar(value=selected)
            self.row_variables[item_id] = var
            cb = ctk.CTkCheckBox(
                row,
                text='',
                variable=var,
                width=24,
                checkbox_width=17,
                checkbox_height=17,
                corner_radius=4,
                fg_color=GREEN,
                bg_color=base_bg,
                hover_color=GREEN_HOVER,
                border_color='#AEB7AE',
                command=lambda i=item_id, v=var: self.select_row(i, v.get()),
            )
            cb.grid(row=0, column=0, padx=(12, 6), pady=16)

            title = _truncate_by_pixels(item['title'], title_budget_px)
            title_lbl = tk.Label(
                row,
                text=title,
                font=self._tk_font(13, bold=selected),
                fg=INK,
                bg=base_bg,
                anchor='w',
                bd=0,
                highlightthickness=0,
                padx=0,
                pady=0,
            )
            title_lbl.grid(row=0, column=1, sticky='ew', padx=(6, 12))

            date = _format_short_date(item.get('published'))
            date_lbl = tk.Label(
                row,
                text=date,
                font=self._tk_font(12),
                fg=MUTED,
                bg=base_bg,
                anchor='w',
                bd=0,
                highlightthickness=0,
                padx=0,
                pady=0,
            )
            date_lbl.grid(row=0, column=2, sticky='w', padx=6)

            status = item['status']
            if status == 'done':
                s_color, s_bg = GREEN, GREEN_SOFT
            elif status == 'failed':
                s_color, s_bg = DANGER, DANGER_SOFT
            else:
                s_color, s_bg = MUTED, SURFACE_SUBTLE
            status_lbl = self.label(
                row,
                STATUS.get(status, status),
                size=11,
                color=s_color,
                bold=(status == 'done'),
                fg_color=s_bg,
                bg_color=base_bg,
                corner_radius=10,
                width=64,
                height=24,
            )
            status_lbl.grid(row=0, column=3, sticky='w', padx=6)

            action_btn = ctk.CTkButton(
                row,
                text='',
                image=folder_icon if status == 'done' else dl_icon,
                width=30,
                height=30,
                corner_radius=7,
                fg_color=base_bg,
                bg_color=base_bg,
                hover_color=GREEN_SOFT,
                command=lambda x=item: self.open_item(x) if x['status'] == 'done' else self.enqueue_items([x]),
            )
            action_btn.grid(row=0, column=4, padx=4)

            self._article_row_widgets[item_id] = {
                'row': row,
                'cb': cb,
                'title_lbl': title_lbl,
                'date_lbl': date_lbl,
                'status_lbl': status_lbl,
                'action_btn': action_btn,
            }

            # 整行互斥 Hover 高亮与整行点击切换选中
            def on_enter(_e: tk.Event, i: str = item_id) -> None:
                self._set_hovered_article(i)

            def on_leave(e: tk.Event, r: ctk.CTkFrame = row, i: str = item_id) -> None:
                target = r.winfo_containing(e.x_root, e.y_root)
                if _is_descendant(target, r):
                    return
                if self._hovered_article_id == i:
                    self._set_hovered_article(None)

            def on_row_click(_e: tk.Event, i: str = item_id, sel: bool = selected) -> None:
                self.select_row(i, not sel)

            for w in (row, title_lbl, date_lbl, status_lbl, cb, action_btn):
                w.bind('<Enter>', on_enter)
                w.bind('<Leave>', on_leave)
            for w in (row, title_lbl, date_lbl, status_lbl):
                w.bind('<Button-1>', on_row_click)

            ctk.CTkFrame(self.rows, height=1, fg_color=LINE_SUBTLE, bg_color=WHITE, corner_radius=0).pack(fill='x')

    def select_row(self, identity: str, checked: bool) -> None:
        if checked:
            self.selected_ids.add(identity)
        else:
            self.selected_ids.discard(identity)
        self.table_signature = None
        self._render_rows()

    def clear_selection(self) -> None:
        self.selected_ids.clear()
        self.table_signature = None
        self._render_rows()

    def select_page(self) -> None:
        checked = self.select_all_var.get()
        for item in getattr(self, 'current_page_items', []):
            if checked:
                self.selected_ids.add(item['id'])
            else:
                self.selected_ids.discard(item['id'])
        self.table_signature = None
        self._render_rows()

    def select_all_shortcut(self, _event: tk.Event) -> Optional[str]:
        if self.view == 'library' and not isinstance(self.root.focus_get(), (tk.Entry, tk.Text)):
            self.selected_ids.update(x['id'] for x in self.filtered_articles())
            self.table_signature = None
            self._render_rows()
            return 'break'
        return None

    def go_page(self, page_num: int) -> None:
        pages = max(1, (len(self.filtered_articles()) + self.page_size - 1) // self.page_size)
        self.page = max(1, min(pages, page_num))
        self.table_signature = None
        self._render_rows()

    def turn_page(self, direction: int) -> None:
        self.go_page(self.page + direction)

    def scope_changed(self, value: str) -> None:
        if value == '自定义日期':
            if self.dates.winfo_manager() != 'pack':
                self.dates.pack(fill='x', pady=(0, 6), before=self.scan_label)
        elif self.dates.winfo_manager() == 'pack':
            self.dates.pack_forget()

    def read_articles(self) -> None:
        if not self.selected_biz:
            return
        biz = self.selected_biz
        scope = self.scope.get()
        mode = {'全部历史': 'all', '最近30篇': 'recent', '自定义日期': 'date'}[scope]
        after = before = 0
        if mode == 'date':
            try:
                after = int(datetime.strptime(self.after_date.get().strip(), '%Y-%m-%d').timestamp())
                before = int(datetime.strptime(self.before_date.get().strip(), '%Y-%m-%d').timestamp()) + 86399
                if before < after:
                    raise ValueError()
            except ValueError:
                messagebox.showerror('日期格式', '请输入正确的开始、结束日期，例如 2026-01-01。', parent=self.root)
                return
        previous = self.scan_state.get('options') or {}
        resume = self.scan_state.get('status') == 'paused' and previous.get('mode') == mode
        if mode == 'date':
            resume = resume and previous.get('after') == after and previous.get('before') == before
        self.read_btn.configure(state='disabled')
        self.run(
            lambda: self.engine.start_scan(biz, mode, 30, after, before, resume),
            lambda state: self._set_scan(biz, state),
        )

    def pause_scan(self) -> None:
        if self.selected_biz:
            self.run(lambda: self.engine.pause_scan(self.selected_biz))

    def save_formats(self) -> None:
        self.store.set_setting('formats', [fmt for fmt, var in self.format_vars.items() if var.get()])
        self.store.set_setting('include_stats', bool(self.include_stats_var.get()))
        self.store.set_setting('include_comments', bool(self.include_comments_var.get()))
        self.store.set_setting('comment_format', self.comment_format_var.get())

    def formats(self) -> list[str]:
        selected = [fmt for fmt, var in self.format_vars.items() if var.get()]
        if self.include_comments_var.get():
            choice = self.comment_format_var.get()
            if choice == 'Markdown':
                selected.append('留言MD')
            elif choice == 'Excel (.xlsx)':
                selected.append('留言Excel')
            else:
                selected.extend(['留言MD', '留言Excel'])
        return selected

    def download_articles(self, option: str) -> None:
        self.download_btn.set(self._download_menu_label())
        if self.closing or self.download_preparing:
            return
        biz = self.selected_biz
        selected_ids = set(self.selected_ids)
        query, status = self.search.get().strip().lower(), self.status_filter

        def load_items() -> list[dict[str, Any]]:
            items = self.store.articles(biz) if biz else []
            if selected_ids:
                return [item for item in items if item['id'] in selected_ids]
            return self._filter_articles(items, query, status)

        self.enqueue_items(load_items, content_kind=LIBRARY_DOWNLOAD_OPTIONS[option])

    def enqueue_items(
        self,
        load_items: Callable[[], list[dict[str, Any]]],
        formats: Optional[list[str]] = None,
        include_stats: Optional[bool] = None,
        *,
        content_kind: Optional[str] = None,
    ) -> None:
        if self.closing:
            return
        use_formats = formats or self.formats()
        use_stats = bool(self.include_stats_var.get()) if include_stats is None else bool(include_stats)
        output = self.exports.output_dir
        source_view = self.view
        if content_kind:
            self.download_preparing = True
            self.download_btn.set(self._download_menu_label())
            self.download_btn.configure(state='disabled')

        def submit() -> tuple[Optional[tuple[int, int]], int]:
            try:
                items = load_items()
                unidentified = 0
                if content_kind and items:
                    if any(not item.get('content_kind') for item in items):
                        self.post(lambda: self.toast.show('正在识别文章和贴图…', kind='info'))
                    items, unidentified = self.exports.filter_by_content_kind(items, content_kind)
                result = None
                if items and not self.closing:
                    result = self.exports.enqueue(items, use_formats, include_stats=use_stats, output_dir=output)
                return result, unidentified
            finally:
                if content_kind:
                    self.post(self._finish_download_preparation)

        def on_done(outcome: tuple[Optional[tuple[int, int]], int]) -> None:
            if self.closing:
                return
            result, unidentified = outcome
            detail = f'，{unidentified} 篇类型暂无法识别，可稍后重试' if unidentified else ''
            if result is None:
                content_label = '普通文章' if content_kind == 'article' else '贴图'
                message = f'当前范围内未找到可下载的{content_label}' if content_kind else '请先选择要下载的文章'
                self.toast.show(message + detail, kind='info')
                return
            added, skipped = result
            self.log(f'已加入 {added} 篇，跳过已保存或正在处理的 {skipped} 篇{detail}。')
            self.toast.show(
                f'已加入 {added} 篇到下载中心' + (f'（跳过 {skipped} 篇）' if skipped else '') + detail,
                kind='success' if added else 'info',
            )
            self._update_downloads_badge()
            if self.view == source_view:
                self.show_view('downloads')

        self.run(submit, on_done)

    def _finish_download_preparation(self) -> None:
        self.download_preparing = False
        if not self.closing:
            self.changed()

    def download_links(self, images_only: bool = False) -> None:
        raw = self.link_text.get('1.0', 'end')
        urls = [
            re.sub(r'^http://', 'https://', url.rstrip(').,，。；;）】\'"'))
            for url in re.findall(r'https?://mp\.weixin\.qq\.com/[^\s<>"\'\]]+', raw)
        ]
        if not urls:
            self.toast.show('请先粘贴有效的微信公众号文章链接', kind='info')
            return
        self.enqueue_items(
            lambda: self.store.add_urls(list(dict.fromkeys(urls))),
            ['图片'] if images_only else None,
            include_stats=False if images_only else None,
        )

    def paste_links(self) -> None:
        try:
            clip = self.root.clipboard_get()
            if clip:
                current = self.link_text.get('1.0', 'end').strip()
                prefix = '\n' if current else ''
                self.link_text.insert('end', prefix + clip)
                self._update_link_count()
                self.toast.show('已粘贴剪贴板内容', kind='info')
        except tk.TclError:
            self.toast.show('剪贴板暂无可粘贴的文本', kind='info')

    def _render_downloads(self) -> None:
        if self.view != 'downloads':
            return
        if self._download_rows_after is not None:
            self.root.after_cancel(self._download_rows_after)
            self._download_rows_after = None
        items = self.store.articles(downloads_only=True)
        counts = {state: sum(x['status'] == state for x in items) for state in STATUS}
        total = len(items)
        done = counts['done']
        active = counts['downloading'] + counts['queued']

        self.download_summary.configure(
            text=f"已保存 {done} 篇 · 下载中 {counts['downloading']} · 排队 {counts['queued']} · 失败 {counts['failed']} · 暂停 {counts['paused']}"
        )

        # 更新顶部汇总进度条
        pct = int(round(done / total * 100)) if total else 0
        if total == 0:
            self.progress_title.configure(text='暂无下载任务')
            self.progress_pct_label.configure(text='0 / 0')
            self.progress_bar.set(0)
        elif self.exports.paused.is_set() and active > 0:
            self.progress_title.configure(text='下载队列已暂停，可随时恢复继续')
            self.progress_pct_label.configure(text=f'{done} / {total}（{pct}%）')
            self.progress_bar.set(done / total)
        elif active > 0:
            self.progress_title.configure(text='正在归档文章到本地…')
            self.progress_pct_label.configure(text=f'{done} / {total}（{pct}%）')
            self.progress_bar.set(max(0.06, done / total))
        else:
            self.progress_title.configure(text='当前队列已全部处理完成' if counts['failed'] == 0 else f"处理完成，有 {counts['failed']} 篇可重试")
            self.progress_pct_label.configure(text=f'{done} / {total}（{pct}%）')
            self.progress_bar.set(done / total)

        visible = sorted(items, key=lambda item: item.get('updated', 0), reverse=True)[:120]
        visible_ids = {item['id'] for item in visible}
        for identity in self._download_rows.keys() - visible_ids:
            self._remove_download_row(identity)

        if not visible:
            if self._empty_downloads is None:
                empty = self._box(self.task_rows)
                empty.pack(fill='both', expand=True, pady=52)
                ctk.CTkLabel(
                    empty,
                    text='',
                    image=self.icons.get('empty_doc', '#8FA395', 46),
                    width=48,
                    height=48,
                    fg_color=WHITE,
                    bg_color=WHITE,
                ).pack(pady=(0, 12))
                tk.Label(
                    empty,
                    text='还没有下载任务',
                    font=self._tk_font(17, bold=True),
                    fg=INK,
                    bg=WHITE,
                    bd=0,
                    highlightthickness=0,
                    padx=0,
                    pady=0,
                ).pack()
                tk.Label(
                    empty,
                    text='从文章库选择文章，或在“链接下载”中粘贴链接。',
                    font=self._tk_font(12),
                    fg=MUTED,
                    bg=WHITE,
                    bd=0,
                    highlightthickness=0,
                    padx=0,
                    pady=0,
                ).pack(pady=(6, 0))
                self._empty_downloads = empty
            return
        if self._empty_downloads is not None:
            self._empty_downloads.destroy()
            self._empty_downloads = None
        self._render_download_rows(visible)

    def _render_download_rows(self, visible: list[dict[str, Any]]) -> None:
        self._download_rows_after = None
        if self.view != 'downloads' or self.closing:
            return
        rows = []
        remaining = 16
        deferred = False
        for item in visible:
            identity = item['id']
            signature = (
                item['title'], item['status'], item.get('error'), format_article_stats(item.get('stats')),
                tuple(item.get('formats') or []), tuple(item.get('requested_formats') or []),
                bool(item.get('include_stats')), item.get('directory'),
            )
            existing = self._download_rows.get(identity)
            if existing is not None and existing[0] == signature:
                rows.append(existing[1])
                continue
            if remaining == 0:
                deferred = True
                if existing is not None:
                    rows.append(existing[1])
                continue
            if existing is not None:
                self._remove_download_row(identity)
            row, bar = self._build_download_row(item)
            self._download_rows[identity] = (signature, row, bar)
            row.pack(fill='x')
            rows.append(row)
            remaining -= 1
        packed_rows = self.task_rows.pack_slaves()
        for index, row in enumerate(rows):
            if packed_rows[index] != row:
                row.pack_configure(before=packed_rows[index])
                packed_rows.insert(index, packed_rows.pop(packed_rows.index(row, index + 1)))
        if deferred:
            # 大批任务首次出现时，分次建行，让 Tk 有机会处理点击和滚动。
            self._download_rows_after = self.root.after(12, lambda: self._render_download_rows(visible))

    def _remove_download_row(self, identity: str) -> None:
        _, row, bar = self._download_rows.pop(identity)
        if bar is not None:
            bar.stop()
        row.destroy()

    def _build_download_row(self, item: dict[str, Any]) -> tuple[tk.Frame, Optional[ctk.CTkProgressBar]]:
        container = tk.Frame(self.task_rows, bg=WHITE, bd=0, highlightthickness=0)
        status = item['status']
        row_wrap = ctk.CTkFrame(container, fg_color=WHITE, bg_color=WHITE, corner_radius=0)
        row_wrap.pack(fill='x', padx=14, pady=(8, 6))

        top_row = self._box(row_wrap)
        top_row.pack(fill='x')

        text_col = self._box(top_row)
        text_col.pack(side='left', fill='x', expand=True, padx=(0, 12))
        tk.Label(
            text_col,
            text=item['title'][:52] + ('…' if len(item['title']) > 52 else ''),
            font=self._tk_font(13, bold=True),
            fg=INK,
            bg=WHITE,
            anchor='w',
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=0,
        ).pack(anchor='w')

        stats_summary = format_article_stats(item.get('stats'))
        detail = item.get('error') or stats_summary or '等待导出到本地文章库'
        self.label(
            text_col,
            detail,
            size=11,
            color=DANGER if status == 'failed' else MUTED,
            anchor='w',
            wraplength=560,
            justify='left',
        ).pack(anchor='w', pady=(3, 4))

        # 格式小徽标
        fmt_list = item.get('formats') or item.get('requested_formats') or []
        if fmt_list:
            tags_row = self._box(text_col)
            tags_row.pack(anchor='w', pady=(1, 2))
            for fmt_name in fmt_list[:6]:
                short = FORMAT_SHORT_NAMES.get(fmt_name, fmt_name)
                ctk.CTkLabel(
                    tags_row,
                    text=short,
                    font=(FONT, 10),
                    text_color=MUTED,
                    fg_color=SURFACE_SUBTLE,
                    bg_color=WHITE,
                    corner_radius=5,
                    height=18,
                    padx=6,
                ).pack(side='left', padx=(0, 5))

        right_col = self._box(top_row)
        right_col.pack(side='right')
        if status == 'done':
            s_color, s_bg = GREEN, GREEN_SOFT
        elif status == 'downloading':
            s_color, s_bg = GREEN, GREEN_SOFT
        elif status == 'failed':
            s_color, s_bg = DANGER, DANGER_SOFT
        else:
            s_color, s_bg = MUTED, SURFACE_SUBTLE

        self.label(
            right_col,
            STATUS.get(status, status),
            size=11,
            color=s_color,
            bold=(status in ('done', 'downloading')),
            fg_color=s_bg,
            bg_color=WHITE,
            corner_radius=10,
            width=68,
            height=25,
        ).pack(side='left', padx=(0, 10))

        self.button(
            right_col,
            '打开' if status == 'done' else '重试',
            lambda x=item: self.open_item(x)
            if x['status'] == 'done'
            else self.enqueue_items(lambda: [x], x.get('requested_formats'), include_stats=bool(x.get('include_stats', False))),
            width=62,
            height=30,
        ).pack(side='left')

        bar = None
        # 正在下载项增加细进度条，提供明确反馈
        if status == 'downloading':
            bar = ctk.CTkProgressBar(
                row_wrap,
                height=4,
                corner_radius=2,
                fg_color=SURFACE_SUBTLE,
                bg_color=WHITE,
                progress_color=GREEN,
                mode='indeterminate',
            )
            bar.pack(fill='x', pady=(6, 2))
            bar.start()

        tk.Frame(container, height=1, bg=LINE_SUBTLE).pack(fill='x', padx=14)
        return container, bar

    def toggle_queue(self) -> None:
        if self.exports.paused.is_set():
            self.exports.paused.clear()
            self.pause_download_btn.configure(text=' 暂停队列', image=self.icons.get('pause', INK, 13))
            self.log('队列已继续。')
            self.toast.show('下载队列已继续', kind='success')
        else:
            self.exports.paused.set()
            self.pause_download_btn.configure(text=' 继续队列', image=self.icons.get('play', INK, 13))
            self.log('当前文章完成后暂停，已排队项目会保留。')
            self.toast.show('下载队列已暂停', kind='info')
        self._render_downloads()

    def retry_failed(self) -> None:
        if self.closing:
            return
        output = self.exports.output_dir

        def submit() -> Optional[int]:
            items = [
                item for item in self.store.articles(downloads_only=True)
                if item['status'] in ('failed', 'paused', 'missing')
            ]
            if not items:
                return None
            total = 0
            for item in items:
                total += self.exports.enqueue(
                    [item],
                    item['requested_formats'],
                    include_stats=bool(item.get('include_stats', False)),
                    output_dir=output,
                )[0]
            return total

        def on_done(total: Optional[int]) -> None:
            if self.closing:
                return
            if total is None:
                self.toast.show('当前没有失败或未完成的任务', kind='info')
                return
            self.exports.paused.clear()
            self.pause_download_btn.configure(text=' 暂停队列', image=self.icons.get('pause', INK, 13))
            self.log(f'已继续 {total} 篇文章。')
            self.toast.show(f'已重试 {total} 篇未完成任务', kind='success')
            self._update_downloads_badge()

        self.run(submit, on_done)

    def toggle_connection(self) -> None:
        if self.operation_busy:
            return
        self.hint.configure(text='正在连接微信，请稍候…' if not self.engine.connected else '正在恢复网络设置…')

        def on_done(_result: Any) -> None:
            if self.engine.connected:
                self.hint.configure(text='已连接。请在微信中打开文章，新公众号将自动出现在左侧。')
                self.toast.show('微信已连接', kind='success')
            else:
                self.hint.configure(text='已断开微信连接，文章列表和已下载文件仍保留。')
                self.toast.show('已断开微信连接，网络设置已恢复', kind='info')

        self.run(self.engine.disconnect if self.engine.connected else self.engine.connect, on_done)

    def connection_guide(self) -> None:
        dialog = ctk.CTkToplevel(self.root)
        dialog.withdraw()
        dialog.title('添加公众号')
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dialog.configure(fg_color=BG)

        card = ctk.CTkFrame(dialog, fg_color=WHITE, bg_color=BG, corner_radius=12, border_width=1, border_color=LINE)
        card.pack(fill='both', expand=True, padx=18, pady=18)

        self.label(card, '打开一篇文章，开始整理这个公众号', size=18, bold=True).pack(anchor='w', padx=22, pady=(20, 4))
        self.label(card, '按以下三步操作，即可自动识别并拉取历史文章。', size=12, color=MUTED).pack(anchor='w', padx=22, pady=(0, 14))

        for num, step_text in [
            ('1', '点击主窗口右上角“连接微信”'),
            ('2', '在电脑微信中打开目标公众号任意一篇文章'),
            ('3', '公众号会自动出现在左侧，选中后点击“读取文章”'),
        ]:
            step_box = ctk.CTkFrame(card, fg_color=SURFACE_SUBTLE, bg_color=WHITE, corner_radius=8)
            step_box.pack(fill='x', padx=22, pady=3)
            badge = ctk.CTkLabel(
                step_box,
                text=num,
                font=(FONT, 11, 'bold'),
                text_color='white',
                fg_color=GREEN,
                bg_color=SURFACE_SUBTLE,
                corner_radius=10,
                width=20,
                height=20,
            )
            badge.pack(side='left', padx=(12, 10), pady=8)
            self.label(step_box, step_text, size=12, color=INK).pack(side='left', pady=8)

        self.label(
            card,
            f'没出现？在文章窗口按 {REFRESH_KEY} 刷新；也可以粘贴链接生成新入口：',
            size=12,
            color=MUTED,
        ).pack(anchor='w', padx=22, pady=(14, 6))

        entry = ctk.CTkEntry(
            card,
            placeholder_text='https://mp.weixin.qq.com/s/...',
            height=36,
            fg_color=SURFACE_SUBTLE,
            bg_color=WHITE,
            border_color=LINE,
            font=(MONO_FONT, 12),
        )
        entry.pack(fill='x', padx=22)

        def copy() -> None:
            try:
                parsed = urlsplit(entry.get().strip())
                if parsed.scheme != 'https' or parsed.hostname != 'mp.weixin.qq.com':
                    raise ValueError()
                parts = [(k, v) for k, v in parse_qsl(parsed.query) if k != '_download_reload']
                parts.append(('_download_reload', str(time.time_ns())))
                link = urlunsplit(parsed._replace(query=urlencode(parts), fragment=''))
                self.root.clipboard_clear()
                self.root.clipboard_append(link)
                self.root.update()
                dialog.destroy()
                self.toast.show('已复制新链接，请在微信中打开', kind='success')
            except ValueError:
                messagebox.showerror('链接格式', '请粘贴完整的微信公众号文章链接。', parent=dialog)

        btn_bar = self._box(card)
        btn_bar.pack(side='bottom', fill='x', padx=22, pady=(12, 18))
        self.button(btn_bar, '复制新链接', copy, primary=True, width=124, height=34, icon_name='clipboard', icon_size=14).pack(side='right')
        self.button(btn_bar, '关闭', dialog.destroy, width=78, height=34).pack(side='right', padx=(0, 8))

        dialog.bind('<Escape>', lambda _: dialog.destroy())
        center_modal(self.root, dialog, 540, 390)
        dialog.deiconify()
        safe_grab_modal(dialog)

    def log(self, text: str) -> None:
        if self.closed:
            return

        def append() -> None:
            line = time.strftime('%H:%M') + '  ' + str(text)
            self.messages.append(line)
            self.messages = self.messages[-80:]
            self.latest_log_label.configure(text='最新动态：' + line)
            self.log_text.configure(state='normal')
            self.log_text.delete('1.0', 'end')
            self.log_text.insert('end', '\n'.join(self.messages))
            self.log_text.configure(state='disabled')
            self.log_text.see('end')

        self.post(append)

    def open_directory(self) -> None:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        open_local_path(self.output_dir)

    def open_item(self, item: dict[str, Any]) -> None:
        directory = item.get('directory')
        if directory and Path(directory).exists():
            open_local_path(directory)
        else:
            self.toast.show('文件可能已移动或删除，请重新下载', kind='error')

    def choose_directory(self) -> None:
        selected = filedialog.askdirectory(
            initialdir=str(self.output_dir if self.output_dir.exists() else Path.home()),
            parent=self.root,
        )
        if selected:
            self.output_dir = Path(selected)
            self.exports.output_dir = self.output_dir
            self.engine.output = str(self.output_dir)
            self.store.set_setting('output_dir', str(self.output_dir))
            self.settings_path.configure(text=str(self.output_dir))
            self.footer_path.configure(text='保存位置：' + str(self.output_dir))
            self.toast.show('已更新默认保存目录', kind='success')

    def show_licenses(self) -> None:
        text = (resource_dir() / 'THIRD_PARTY_NOTICES.md').read_text(encoding='utf-8')
        show_text_modal(self.root, '第三方组件与许可', text)

    def check_updates_interactive(self) -> None:
        if self.update_checking or self.closing:
            return
        self.update_checking = True
        self.update_check_btn.configure(state='disabled', text='正在检测…')
        self.settings_update_status.configure(text='正在连接 GitHub 检测最新版本…', text_color=MUTED)

        def worker() -> None:
            try:
                info = check_for_updates(current_version=APP_VERSION)
                self.post(lambda r=info: self._on_update_checked(r))
            except Exception as exc:
                msg = str(exc) if isinstance(exc, UpdateError) else f'检测更新失败：{exc}'
                self.post(lambda m=msg: self._on_update_check_failed(m))

        threading.Thread(target=worker, daemon=True, name='update-check').start()

    def _on_update_check_failed(self, message: str) -> None:
        self.update_checking = False
        self.update_check_btn.configure(state='normal', text='检测更新')
        self.settings_update_status.configure(text=message, text_color=DANGER)
        self.toast.show('检测更新失败', kind='error')

    def _on_update_checked(self, info: ReleaseInfo) -> None:
        self.update_checking = False
        self.update_check_btn.configure(state='normal', text='检测更新')
        if not info.has_update:
            self.settings_update_status.configure(
                text=f'当前已是最新版本（v{info.current_version}）。',
                text_color=GREEN,
            )
            self.toast.show(f'当前已是最新版本 v{info.current_version}', kind='success')
            return
        self.settings_update_status.configure(
            text=f'发现新版本 v{info.latest_version}（当前 v{info.current_version}），点击「检测更新」可随时安装。',
            text_color=GREEN,
        )
        self._show_update_dialog(info)

    def _show_update_dialog(self, info: ReleaseInfo) -> None:
        can_auto, blocked_reason, target_path = detect_install_target()
        has_zip_asset = bool(info.asset_url and info.asset_name.lower().endswith('.zip'))
        auto_ready = can_auto and has_zip_asset and target_path is not None

        dialog = ctk.CTkToplevel(self.root)
        dialog.withdraw()
        dialog.title(f'发现新版本 v{info.latest_version}')
        dialog.configure(fg_color=BG)
        dialog.resizable(False, False)
        dialog.transient(self.root)

        frame = ctk.CTkFrame(dialog, fg_color=WHITE, bg_color=BG, corner_radius=12, border_width=1, border_color=LINE)
        frame.pack(fill='both', expand=True, padx=18, pady=18)

        header = self._box(frame)
        header.pack(fill='x', padx=22, pady=(20, 12))
        self.label(header, f'发现新版本 v{info.latest_version}', size=18, bold=True).pack(anchor='w')
        size_mb = f' · 约 {info.asset_size / (1024 * 1024):.1f} MB' if info.asset_size > 0 else ''
        self.label(
            header,
            f'当前版本 v{info.current_version}  →  最新版本 v{info.latest_version}{size_mb}',
            size=12,
            color=MUTED,
        ).pack(anchor='w', pady=(4, 0))

        status_var_label = self.label(frame, '', size=12, color=MUTED, wraplength=440, justify='left')
        if not auto_ready:
            hint_text = blocked_reason if not can_auto else '当前发布未附带适用于本系统的自动更新压缩包，请前往 GitHub Releases 手动下载。'
            status_var_label.configure(text=hint_text)
            status_var_label.pack(anchor='w', padx=22, pady=(0, 10))

        progress_bar = ctk.CTkProgressBar(frame, height=8, fg_color=LINE_SUBTLE, bg_color=WHITE, progress_color=GREEN)
        progress_bar.set(0)

        cancel_event = threading.Event()
        downloading_flag = {'active': False}

        btn_bar = self._box(frame)
        btn_bar.pack(side='bottom', fill='x', padx=22, pady=(6, 18))

        def open_release_page() -> None:
            webbrowser.open(info.html_url or GITHUB_RELEASES_PAGE)

        def on_dialog_close() -> None:
            if downloading_flag['active']:
                cancel_event.set()
            dialog.destroy()

        dialog.protocol('WM_DELETE_WINDOW', on_dialog_close)

        later_btn = self.button(btn_bar, '稍后再说', on_dialog_close, width=96, height=34)
        later_btn.pack(side='right')
        web_btn = self.button(btn_bar, '前往发布页', open_release_page, primary=not auto_ready, width=116, height=34)
        web_btn.pack(side='right', padx=(0, 10))

        if auto_ready and target_path is not None:
            install_btn_holder: dict[str, ctk.CTkButton] = {}

            def start_download_and_install() -> None:
                if downloading_flag['active']:
                    return
                if self.exports.busy:
                    messagebox.showwarning('存在进行中的下载', '请先等待或暂停当前文章下载任务，再执行应用更新。', parent=dialog)
                    return
                downloading_flag['active'] = True
                cancel_event.clear()
                install_btn_holder['btn'].configure(state='disabled', text='正在下载…')
                later_btn.configure(text='取消下载')
                if not status_var_label.winfo_manager():
                    status_var_label.pack(anchor='w', padx=22, pady=(0, 6), before=btn_bar)
                if not progress_bar.winfo_manager():
                    progress_bar.pack(fill='x', padx=22, pady=(0, 10), before=btn_bar)
                status_var_label.configure(text='正在下载更新包…', text_color=MUTED)

                def on_progress(done: int, total: int) -> None:
                    def update_ui() -> None:
                        if not dialog.winfo_exists():
                            return
                        if total > 0:
                            ratio = min(1.0, done / total)
                            progress_bar.set(ratio)
                            status_var_label.configure(
                                text=f'正在下载更新包… {done / (1024 * 1024):.1f} / {total / (1024 * 1024):.1f} MB ({int(ratio * 100)}%)'
                            )
                        else:
                            status_var_label.configure(text=f'正在下载更新包… {done / (1024 * 1024):.1f} MB')
                    self.post(update_ui)

                def download_worker() -> None:
                    dl_dir = Path(tempfile.mkdtemp(prefix='wx_update_dl_'))
                    launched = False
                    try:
                        archive = download_release_asset(
                            info,
                            dl_dir,
                            progress_callback=on_progress,
                            cancel_event=cancel_event,
                        )
                        if cancel_event.is_set():
                            raise UpdateError('已取消下载更新。')
                        self.post(lambda: dialog.winfo_exists() and status_var_label.configure(text='下载完成，正在解压并准备重启安装…', text_color=GREEN))
                        stage_and_launch_update(archive, target_path)
                        launched = True

                        def finish_and_relaunch() -> None:
                            downloading_flag['active'] = False
                            if cancel_event.is_set():
                                return
                            if dialog.winfo_exists():
                                dialog.destroy()
                            self.toast.show('更新已就绪，正在重启应用…', kind='success')
                            self.close()

                        self.post(finish_and_relaunch)
                    except Exception as exc:
                        err = str(exc) if isinstance(exc, UpdateError) else f'更新失败：{exc}'

                        def show_err() -> None:
                            downloading_flag['active'] = False
                            if not dialog.winfo_exists():
                                return
                            install_btn_holder['btn'].configure(state='normal', text='重新下载并更新')
                            later_btn.configure(text='关闭')
                            status_var_label.configure(text=err, text_color=DANGER)

                        self.post(show_err)
                    finally:
                        if not launched:
                            shutil.rmtree(dl_dir, ignore_errors=True)

                threading.Thread(target=download_worker, daemon=True, name='update-download').start()

            install_btn = self.button(
                btn_bar,
                '立即下载并更新',
                start_download_and_install,
                primary=True,
                width=142,
                height=34,
                icon_name='download',
                icon_size=14,
            )
            install_btn.pack(side='left')
            install_btn_holder['btn'] = install_btn

        center_modal(self.root, dialog, 500, 260)
        dialog.deiconify()
        safe_grab_modal(dialog)

    def close(self) -> None:
        if self.closing:
            return
        self.closing = True
        self._close_extras_popover()
        self.exports.stopped.set()
        self.engine.state = '正在完成当前文章并恢复网络设置…'
        self._update_connection()
        self.connect_btn.configure(state='disabled')
        self.read_btn.configure(state='disabled')
        self.download_btn.configure(state='disabled')

        def cleanup() -> None:
            try:
                try:
                    self.exports.close()
                finally:
                    self.engine.close()
                self.post(self._finish_close)
            except Exception as exc:
                LOGGER.exception('退出清理未完成: %s', exc)

                def recover_ui() -> None:
                    self.closing = False
                    if not self.operation_busy:
                        self.connect_btn.configure(state='normal')
                    self._render_rows()
                    messagebox.showerror('退出未完成', '请在设置中恢复连接后再退出。', parent=self.root)

                self.post(recover_ui)

        threading.Thread(target=cleanup, daemon=True).start()

    def _finish_close(self) -> None:
        self.closed = True
        self.root.destroy()


def query_active(app: DesktopApp) -> bool:
    """判断当前是否启用了搜索或状态筛选。"""
    return bool(app.search.get().strip() or app.status_filter != 'all')


def main() -> None:
    """桌面应用主入口。"""
    ctk.set_appearance_mode('Light')
    ctk.set_default_color_theme('green')
    root = ctk.CTk()
    app = DesktopApp(root)
    try:
        root.mainloop()
    finally:
        # 覆盖 macOS 系统 Quit 事件未经过 WM_DELETE_WINDOW 的情况；确保引擎代理总能恢复
        try:
            app.exports.close()
        except Exception:
            LOGGER.exception('退出时关闭下载队列失败')
        try:
            app.engine.close()
        except Exception:
            LOGGER.exception('退出时关闭微信引擎失败')


if __name__ == '__main__':
    main()
