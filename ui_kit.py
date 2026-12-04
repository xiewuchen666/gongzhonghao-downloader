"""2.5 纸感浅色主题令牌、高清线性图标工厂与精修交互组件。"""
from __future__ import annotations

import ctypes
import hashlib
import math
import sys
import tkinter as tk
from pathlib import Path
from typing import Callable, Optional

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageFont

IS_MAC = sys.platform == 'darwin'
IS_WINDOWS = sys.platform == 'win32'

# 纸感浅色主题令牌（深森绿侧栏 × 暖米白纸感主区 × 植物绿强调色）
BG = '#F6F5F1'
WHITE = '#FFFFFF'
SURFACE_SUBTLE = '#F8F9F6'
SURFACE_HOVER = '#F1F4EC'
SURFACE_SELECTED = '#EDF6E8'

SIDE = '#142E26'
SIDE_HOVER = '#1F4236'
SIDE_ACTIVE = '#27563F'
SIDE_TEXT = '#F2F5F1'
SIDE_MUTED = '#9CB4A4'
SIDE_LINE = '#2B463B'

GREEN = '#157442'
GREEN_HOVER = '#105F35'
GREEN_DISABLED = '#9CB1A4'
GREEN_SOFT = '#E5F2E4'
GREEN_BORDER = '#B7D8B6'

INK = '#1D2923'
MUTED = '#6F7B74'
LINE = '#E3E7DF'
LINE_SUBTLE = '#EEF1EA'
PALE = '#EAF3E7'
BANNER_TEXT = '#355B41'

DANGER = '#B94A38'
DANGER_SOFT = '#FCECE9'
DANGER_HOVER = '#523434'

FONT = 'PingFang SC' if IS_MAC else 'Microsoft YaHei UI'
MONO_FONT = 'Menlo' if IS_MAC else 'Consolas'
REFRESH_KEY = '⌘R' if IS_MAC else 'F5'

# 莫兰迪自然色板：用于公众号首字圆形头像
AVATAR_PALETTE = (
    '#2F8F63',
    '#C07A3E',
    '#4E7CA6',
    '#B56558',
    '#7A6A9B',
    '#5B8272',
)


def style_window_titlebar(window: tk.Misc) -> None:
    """
    在 Windows 10/11 上将原生标题栏色调与纸感浅色主区融合，减少深黑/亮白割裂感。
    非 Windows 平台或旧版系统静默跳过。
    """
    if not IS_WINDOWS:
        return
    try:
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
        if not hwnd:
            hwnd = window.winfo_id()
        # Windows DWM COLORREF 字节序为 0x00BBGGRR
        caption_color = ctypes.c_int(0x00F1F5F6)  # #F6F5F1
        text_color = ctypes.c_int(0x0023291D)     # #1D2923
        dwm = ctypes.windll.dwmapi.DwmSetWindowAttribute
        dwm(hwnd, 35, ctypes.byref(caption_color), ctypes.sizeof(caption_color))
        dwm(hwnd, 36, ctypes.byref(text_color), ctypes.sizeof(text_color))
    except (OSError, AttributeError, tk.TclError, ValueError):
        pass


def _hex_to_rgba(color: str, alpha: int = 255) -> tuple[int, int, int, int]:
    """将十六进制颜色字符串转为 RGBA 元组。"""
    cleaned = color.lstrip('#')
    if len(cleaned) == 3:
        cleaned = ''.join(ch * 2 for ch in cleaned)
    return (
        int(cleaned[0:2], 16),
        int(cleaned[2:4], 16),
        int(cleaned[4:6], 16),
        alpha,
    )


def _find_cjk_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """查找支持中文的系统字体，用于渲染高清公众号首字头像。"""
    candidates: list[Path] = []
    if IS_WINDOWS:
        win_fonts = Path('C:/Windows/Fonts')
        candidates.extend([
            win_fonts / 'msyhbd.ttc',
            win_fonts / 'msyh.ttc',
            win_fonts / 'simhei.ttf',
            win_fonts / 'segoeui.ttf',
        ])
    elif IS_MAC:
        candidates.extend([
            Path('/System/Library/Fonts/PingFang.ttc'),
            Path('/System/Library/Fonts/Hiragino Sans GB.ttc'),
            Path('/System/Library/Fonts/STHeiti Medium.ttc'),
        ])
    else:
        candidates.extend([
            Path('/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc'),
            Path('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf'),
        ])
    for path in candidates:
        if path.is_file():
            try:
                return ImageFont.truetype(str(path), size=size)
            except OSError:
                continue
    return ImageFont.load_default()


class IconFactory:
    """
    4x 超采样矢量风格线性图标工厂。
    通过 Pillow 内存绘制并 LANCZOS 缩放到目标像素，在 macOS Retina 与 Windows HiDPI 上清晰锐利，
    且无需额外 PNG 资源文件即可打包。
    """

    def __init__(self) -> None:
        self._cache: dict[tuple[str, str, int], ctk.CTkImage] = {}
        self._avatar_cache: dict[tuple[str, str, int], ctk.CTkImage] = {}

    def get(self, name: str, color: str = INK, size: int = 16) -> ctk.CTkImage:
        """获取指定名称、颜色与尺寸的缓存 CTkImage 图标。"""
        key = (name, color.upper(), size)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        # 4x 超采样画布，保证细线条抗锯齿自然平滑
        scale = 4
        canvas_size = size * scale
        image = Image.new('RGBA', (canvas_size, canvas_size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        stroke = max(4, round(canvas_size * 0.085))
        rgba = _hex_to_rgba(color)
        self._draw_icon(draw, name, canvas_size, stroke, rgba)
        # 以 2x 尺寸保留给 CTkImage，兼顾 Retina / 高分屏清晰度
        hi_size = size * 2
        rendered = image.resize((hi_size, hi_size), Image.Resampling.LANCZOS)
        ctk_img = ctk.CTkImage(light_image=rendered, dark_image=rendered, size=(size, size))
        self._cache[key] = ctk_img
        return ctk_img

    def avatar(self, biz: str, name: str, size: int = 24) -> ctk.CTkImage:
        """生成带莫兰迪自然色底与居中首字的圆形公众号头像。"""
        initial = (name.strip()[:1] or '公').upper()
        digest = hashlib.md5((biz or name).encode('utf-8')).digest()[0]
        bg_hex = AVATAR_PALETTE[digest % len(AVATAR_PALETTE)]
        key = (bg_hex, initial, size)
        cached = self._avatar_cache.get(key)
        if cached is not None:
            return cached

        scale = 4
        s = size * scale
        image = Image.new('RGBA', (s, s), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        pad = 2
        draw.ellipse((pad, pad, s - pad, s - pad), fill=_hex_to_rgba(bg_hex))
        font = _find_cjk_font(int(s * 0.50))
        bbox = draw.textbbox((0, 0), initial, font=font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        tx = (s - tw) / 2 - bbox[0]
        ty = (s - th) / 2 - bbox[1] - s * 0.02
        draw.text((tx, ty), initial, fill=(255, 255, 255, 255), font=font)

        rendered = image.resize((size * 2, size * 2), Image.Resampling.LANCZOS)
        ctk_img = ctk.CTkImage(light_image=rendered, dark_image=rendered, size=(size, size))
        self._avatar_cache[key] = ctk_img
        return ctk_img

    @staticmethod
    def _pt(s: int, x: float, y: float) -> tuple[float, float]:
        """按 24x24 规范网格换算到当前超采样画布坐标。"""
        return (x / 24.0 * s, y / 24.0 * s)

    def _line(self, draw: ImageDraw.ImageDraw, s: int, pts: list[tuple[float, float]], rgba: tuple[int, int, int, int], width: int) -> None:
        scaled = [self._pt(s, x, y) for x, y in pts]
        draw.line(scaled, fill=rgba, width=width, joint='curve')
        r = width / 2.0
        for px, py in (scaled[0], scaled[-1]):
            draw.ellipse((px - r, py - r, px + r, py + r), fill=rgba)

    def _draw_icon(self, draw: ImageDraw.ImageDraw, name: str, s: int, w: int, rgba: tuple[int, int, int, int]) -> None:
        p = lambda x, y: self._pt(s, x, y)

        if name == 'bookmark':
            pts = [p(6.5, 4), p(17.5, 4), p(17.5, 20.5), p(12, 16.5), p(6.5, 20.5), p(6.5, 4)]
            draw.line(pts, fill=rgba, width=w, joint='curve')
            for px, py in pts:
                r = w / 2.0
                draw.ellipse((px - r, py - r, px + r, py + r), fill=rgba)

        elif name == 'library':
            draw.rounded_rectangle((*p(3.5, 4.5), *p(20.5, 19.5)), radius=s * 0.10, outline=rgba, width=w)
            self._line(draw, s, [(7.5, 9), (16.5, 9)], rgba, w)
            self._line(draw, s, [(7.5, 12.5), (16.5, 12.5)], rgba, w)
            self._line(draw, s, [(7.5, 16), (13, 16)], rgba, w)

        elif name == 'link':
            # 两个斜向互扣圆角链环（简洁辨识度高）
            self._line(draw, s, [(9.5, 14.5), (14.5, 9.5)], rgba, w)
            draw.arc((*p(10.5, 3.5), *p(20.5, 13.5)), start=-135, end=45, fill=rgba, width=w)
            draw.arc((*p(3.5, 10.5), *p(13.5, 20.5)), start=45, end=225, fill=rgba, width=w)
            self._line(draw, s, [(12, 7.2), (14, 5.2)], rgba, w)
            self._line(draw, s, [(16.8, 12), (18.8, 10)], rgba, w)
            self._line(draw, s, [(5.2, 14), (7.2, 12)], rgba, w)
            self._line(draw, s, [(10, 18.8), (12, 16.8)], rgba, w)

        elif name == 'download':
            self._line(draw, s, [(12, 3.5), (12, 15)], rgba, w)
            self._line(draw, s, [(7.5, 11), (12, 15.5), (16.5, 11)], rgba, w)
            self._line(draw, s, [(4.5, 16.5), (4.5, 19.5), (19.5, 19.5), (19.5, 16.5)], rgba, w)

        elif name == 'settings':
            draw.ellipse((*p(8.8, 8.8), *p(15.2, 15.2)), outline=rgba, width=w)
            draw.ellipse((*p(5.2, 5.2), *p(18.8, 18.8)), outline=rgba, width=max(3, int(w * 0.85)))
            for idx in range(8):
                ang = idx * math.pi / 4.0
                x1, y1 = 12 + math.cos(ang) * 6.8, 12 + math.sin(ang) * 6.8
                x2, y2 = 12 + math.cos(ang) * 9.5, 12 + math.sin(ang) * 9.5
                self._line(draw, s, [(x1, y1), (x2, y2)], rgba, max(4, int(w * 1.15)))

        elif name == 'folder':
            pts = [p(3.5, 7), p(3.5, 18.8), p(20.5, 18.8), p(20.5, 8.5), p(12.2, 8.5), p(10, 5.8), p(4.5, 5.8), p(3.5, 7)]
            draw.line(pts, fill=rgba, width=w, joint='curve')

        elif name == 'search':
            draw.ellipse((*p(4, 4), *p(16.8, 16.8)), outline=rgba, width=w)
            self._line(draw, s, [(15.2, 15.2), (20.2, 20.2)], rgba, w)

        elif name == 'refresh':
            draw.arc((*p(4.2, 4.2), *p(19.8, 19.8)), start=35, end=330, fill=rgba, width=w)
            self._line(draw, s, [(19.5, 4.8), (19.5, 9.6), (14.8, 9.6)], rgba, w)

        elif name == 'info':
            draw.ellipse((*p(3.5, 3.5), *p(20.5, 20.5)), outline=rgba, width=w)
            self._line(draw, s, [(12, 11.2), (12, 16.5)], rgba, w)
            r = max(3, w * 0.65)
            cx, cy = p(12, 7.8)
            draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=rgba)

        elif name == 'plus':
            self._line(draw, s, [(12, 5.5), (12, 18.5)], rgba, w)
            self._line(draw, s, [(5.5, 12), (18.5, 12)], rgba, w)

        elif name == 'close':
            self._line(draw, s, [(6.5, 6.5), (17.5, 17.5)], rgba, w)
            self._line(draw, s, [(17.5, 6.5), (6.5, 17.5)], rgba, w)

        elif name == 'check':
            self._line(draw, s, [(5, 12.5), (10, 17.5), (19, 7.2)], rgba, max(5, int(w * 1.25)))

        elif name == 'sliders':
            self._line(draw, s, [(4, 7.5), (20, 7.5)], rgba, w)
            self._line(draw, s, [(4, 16.5), (20, 16.5)], rgba, w)
            draw.ellipse((*p(7, 5), *p(12, 10)), fill=rgba)
            draw.ellipse((*p(12, 14), *p(17, 19)), fill=rgba)

        elif name == 'chevron_down':
            self._line(draw, s, [(6.5, 9.5), (12, 15), (17.5, 9.5)], rgba, w)

        elif name == 'chevron_up':
            self._line(draw, s, [(6.5, 14.5), (12, 9), (17.5, 14.5)], rgba, w)

        elif name == 'pause':
            self._line(draw, s, [(9, 5.5), (9, 18.5)], rgba, max(5, int(w * 1.25)))
            self._line(draw, s, [(15, 5.5), (15, 18.5)], rgba, max(5, int(w * 1.25)))

        elif name == 'play':
            pts = [p(7.5, 5.2), p(18.5, 12), p(7.5, 18.8), p(7.5, 5.2)]
            draw.line(pts, fill=rgba, width=w, joint='curve')

        elif name == 'clipboard':
            draw.rounded_rectangle((*p(5, 4.8), *p(19, 20.5)), radius=s * 0.08, outline=rgba, width=w)
            draw.rounded_rectangle((*p(8.5, 2.8), *p(15.5, 6.8)), radius=s * 0.05, outline=rgba, width=w)

        elif name == 'image':
            draw.rounded_rectangle((*p(3.5, 4.5), *p(20.5, 19.5)), radius=s * 0.10, outline=rgba, width=w)
            draw.ellipse((*p(7, 7.8), *p(10.2, 11)), outline=rgba, width=max(3, int(w * 0.85)))
            self._line(draw, s, [(5, 18), (11, 12.2), (14.5, 15.5), (17, 13.2), (19.5, 16.5)], rgba, w)

        elif name == 'empty_doc':
            # 精致双层纸页线稿插画
            soft = (rgba[0], rgba[1], rgba[2], 95)
            draw.rounded_rectangle((*p(6.5, 3), *p(19.5, 17.5)), radius=s * 0.08, outline=soft, width=max(3, int(w * 0.75)))
            draw.rounded_rectangle((*p(4.5, 5.5), *p(17.5, 20.5)), radius=s * 0.08, outline=rgba, width=max(3, int(w * 0.85)))
            self._line(draw, s, [(8, 10), (14, 10)], rgba, max(3, int(w * 0.75)))
            self._line(draw, s, [(8, 13.5), (14, 13.5)], rgba, max(3, int(w * 0.75)))
            self._line(draw, s, [(8, 17), (11.5, 17)], rgba, max(3, int(w * 0.75)))

        elif name == 'dot':
            draw.ellipse((*p(7, 7), *p(17, 17)), fill=rgba)


class ToastManager:
    """
    轻量悬浮 Toast 提示管理器。
    替代打断式系统弹窗，在主区域右下角展示 2.6 秒后自动收起。
    """

    def __init__(self, host: ctk.CTkBaseClass) -> None:
        self.host = host
        self._frame: Optional[ctk.CTkFrame] = None
        self._after_id: Optional[str] = None

    def show(self, text: str, kind: str = 'success', duration_ms: int = 2600) -> None:
        """展示一条轻提示（kind: success | info | error）。"""
        self.hide()
        accent = DANGER if kind == 'error' else GREEN if kind == 'success' else MUTED
        border = '#E7B9B1' if kind == 'error' else GREEN_BORDER if kind == 'success' else LINE
        frame = ctk.CTkFrame(
            self.host,
            fg_color=WHITE,
            bg_color=BG,
            corner_radius=10,
            border_width=1,
            border_color=border,
        )
        dot = ctk.CTkFrame(frame, width=8, height=8, corner_radius=4, fg_color=accent, bg_color=WHITE)
        dot.pack(side='left', padx=(14, 8), pady=11)
        ctk.CTkLabel(
            frame,
            text=text,
            font=(FONT, 12),
            text_color=INK,
            fg_color=WHITE,
            bg_color=WHITE,
        ).pack(side='left', padx=(0, 16), pady=9)
        frame.place(relx=1.0, rely=1.0, x=-28, y=-44, anchor='se')
        frame.lift()
        self._frame = frame
        self._after_id = self.host.after(duration_ms, self.hide)

    def hide(self) -> None:
        """立即隐藏当前 Toast。"""
        if self._after_id:
            try:
                self.host.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None
        if self._frame is not None:
            try:
                self._frame.destroy()
            except tk.TclError:
                pass
            self._frame = None


def safe_grab_modal(dialog: ctk.CTkToplevel) -> None:
    """在 macOS Tk 窗口尚未完全可见时安全设置模态焦点，避免 grab failed 或最小化阻塞。"""
    def _try_grab(retries: int = 10) -> None:
        try:
            if not dialog.winfo_exists():
                return
            dialog.lift()
            dialog.grab_set()
            dialog.focus_set()
        except tk.TclError:
            if retries > 0:
                try:
                    dialog.after(40, lambda: _try_grab(retries - 1))
                except tk.TclError:
                    pass

    try:
        dialog.update_idletasks()
        dialog.lift()
        dialog.grab_set()
        dialog.focus_set()
    except tk.TclError:
        try:
            dialog.after(40, _try_grab)
        except tk.TclError:
            pass


def center_modal(parent: tk.Misc, dialog: ctk.CTkToplevel, width: int, height: int) -> None:
    """将自定义弹窗居中显示在主窗口中央（兼容 Windows 高分屏与多屏负坐标）。"""
    parent.update_idletasks()
    try:
        scale = float(ctk.ScalingTracker.get_window_scaling(dialog) or 1.0)
    except (AttributeError, TypeError, ValueError, tk.TclError):
        scale = 1.0
    px = parent.winfo_rootx()
    py = parent.winfo_rooty()
    phys_w = round(width * scale)
    phys_h = round(height * scale)
    pw = max(parent.winfo_width(), phys_w)
    ph = max(parent.winfo_height(), phys_h)
    x = px + (pw - phys_w) // 2
    y = py + (ph - phys_h) // 2
    dialog.geometry(f'{width}x{height}+{x}+{y}')
    style_window_titlebar(dialog)


def show_confirm_modal(
    parent: tk.Misc,
    title: str,
    message: str,
    confirm_text: str = '确定',
    cancel_text: str = '取消',
    danger: bool = False,
) -> bool:
    """
    纸感浅色风格自定义确认弹窗，返回用户是否点击确认。
    """
    result = {'confirmed': False}
    dialog = ctk.CTkToplevel(parent)
    dialog.withdraw()
    dialog.title(title)
    dialog.transient(parent)
    dialog.resizable(False, False)
    dialog.configure(fg_color=BG)

    card = ctk.CTkFrame(dialog, fg_color=WHITE, bg_color=BG, corner_radius=12, border_width=1, border_color=LINE)
    card.pack(fill='both', expand=True, padx=16, pady=16)

    def _close_dialog() -> None:
        try:
            dialog.grab_release()
        except tk.TclError:
            pass
        dialog.destroy()

    def on_confirm() -> None:
        result['confirmed'] = True
        _close_dialog()

    def on_cancel() -> None:
        _close_dialog()

    # 先固定底部按钮栏，避免长文案将按钮挤出可视区域
    actions = ctk.CTkFrame(card, fg_color=WHITE, bg_color=WHITE, corner_radius=0)
    actions.pack(side='bottom', fill='x', padx=20, pady=(0, 16))

    ctk.CTkButton(
        actions,
        text=confirm_text,
        command=on_confirm,
        width=96,
        height=34,
        corner_radius=8,
        font=(FONT, 12, 'bold'),
        fg_color=DANGER if danger else GREEN,
        bg_color=WHITE,
        hover_color='#9E3D2E' if danger else GREEN_HOVER,
        text_color='white',
    ).pack(side='right')

    ctk.CTkButton(
        actions,
        text=cancel_text,
        command=on_cancel,
        width=84,
        height=34,
        corner_radius=8,
        font=(FONT, 12),
        fg_color=WHITE,
        bg_color=WHITE,
        hover_color=SURFACE_HOVER,
        text_color=INK,
        border_width=1,
        border_color=LINE,
    ).pack(side='right', padx=(0, 10))

    ctk.CTkLabel(card, text=title, font=(FONT, 16, 'bold'), text_color=INK, fg_color=WHITE, bg_color=WHITE, anchor='w').pack(
        anchor='w', padx=20, pady=(18, 8)
    )
    ctk.CTkLabel(
        card,
        text=message,
        font=(FONT, 12),
        text_color=MUTED,
        fg_color=WHITE,
        bg_color=WHITE,
        wraplength=368,
        justify='left',
        anchor='w',
    ).pack(anchor='w', padx=20, pady=(0, 14))

    est_lines = sum(max(1, (len(line) + 23) // 24) for line in (message or '').splitlines())
    modal_height = min(360, max(215, 145 + est_lines * 21))

    dialog.bind('<Escape>', lambda _: on_cancel())
    dialog.protocol('WM_DELETE_WINDOW', on_cancel)
    center_modal(parent, dialog, 440, modal_height)
    dialog.deiconify()
    safe_grab_modal(dialog)
    parent.wait_window(dialog)
    return result['confirmed']


def show_text_modal(parent: tk.Misc, title: str, content: str) -> None:
    """纸感浅色风格的长文本阅读弹窗（如第三方组件与许可）。"""
    dialog = ctk.CTkToplevel(parent)
    dialog.withdraw()
    dialog.title(title)
    dialog.transient(parent)
    dialog.configure(fg_color=BG)

    header = ctk.CTkFrame(dialog, fg_color=BG, bg_color=BG, corner_radius=0)
    header.pack(fill='x', padx=22, pady=(18, 10))
    ctk.CTkLabel(header, text=title, font=(FONT, 17, 'bold'), text_color=INK, fg_color=BG, bg_color=BG).pack(side='left')

    box = ctk.CTkTextbox(
        dialog,
        fg_color=WHITE,
        bg_color=BG,
        text_color=INK,
        border_width=1,
        border_color=LINE,
        corner_radius=10,
        font=(FONT, 12),
    )
    box.pack(fill='both', expand=True, padx=22, pady=(0, 14))
    box.insert('1.0', content)
    box.configure(state='disabled')

    ctk.CTkButton(
        dialog,
        text='关闭',
        command=dialog.destroy,
        width=92,
        height=34,
        corner_radius=8,
        font=(FONT, 12),
        fg_color=WHITE,
        bg_color=BG,
        hover_color=SURFACE_HOVER,
        text_color=INK,
        border_width=1,
        border_color=LINE,
    ).pack(anchor='e', padx=22, pady=(0, 18))

    dialog.bind('<Escape>', lambda _: dialog.destroy())
    center_modal(parent, dialog, 620, 440)
    dialog.deiconify()
    safe_grab_modal(dialog)
