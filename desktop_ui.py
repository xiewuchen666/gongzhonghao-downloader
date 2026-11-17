"""Version 2 desktop workspace: library, link exports, downloads and settings."""
import json
import os
import queue
import subprocess
import threading
import time
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from desktop_core import DownloadQueue, FORMATS, LibraryStore
from downloader import DownloadError, extract_article_urls
from wechat_engine import WechatEngine, resource_dir

BG = '#F6F5F1'
WHITE = '#FFFFFF'
SIDE = '#142E26'
SIDE_ACTIVE = '#27563F'
GREEN = '#157442'
GREEN_HOVER = '#105F35'
INK = '#1E2923'
MUTED = '#778079'
LINE = '#E4E7E0'
PALE = '#EAF2E6'
FONT = 'PingFang SC'
STATUS = {'pending': '待下载', 'queued': '排队中', 'downloading': '下载中', 'done': '已下载', 'failed': '失败', 'paused': '已暂停', 'missing': '文件缺失'}


class DesktopApp:
    def __init__(self, root, data_dir=None, engine_factory=WechatEngine):
        self.root = root
        self.root.title('公众号下载助手')
        self.root.geometry('1400x920')
        self.root.minsize(1120, 740)
        self.root.configure(fg_color=BG)
        self.closed = False
        self.closing = False
        self.events = queue.Queue()
        self.data_dir = Path(data_dir or Path.home() / 'Library/Application Support/WechatDownloader')
        self.store = LibraryStore(self.data_dir / 'library.json')
        settings = self.store.settings()
        self.output_dir = Path(settings.get('output_dir') or Path.home() / 'Desktop/公众号下载结果')
        self.selected_biz = None
        self.view = 'library'
        self.selected_ids = set()
        self.status_filter = 'all'
        self.page = 1
        self.page_size = 12
        self.account_signature = None
        self.table_signature = None
        self.scan_state = {}
        self.scan_states = {}
        self.operation_busy = False
        self.refresh_busy = False
        self.messages = []
        self.engine = engine_factory(self.data_dir, self.output_dir, notify=self.changed, log=self.log)
        self.exports = DownloadQueue(self.store, self.output_dir, notify=self.changed, log=self.log, engine=self.engine)
        self.format_vars = {fmt: tk.BooleanVar(value=fmt in settings.get('formats', ['TXT', 'Markdown', 'HTML'])) for fmt in FORMATS}
        self._build()
        self.root.protocol('WM_DELETE_WINDOW', self.close)
        self.root.tk.createcommand('tk::mac::Quit', self.close)
        self.root.bind('<Command-a>', self.select_all_shortcut)
        self.root.bind('<Command-o>', lambda e: self.choose_directory())
        self.root.after(70, self._drain)
        self.root.after(300, self._refresh)
        self.show_view('library')
        self.run(self.engine.start)

    def label(self, parent, text='', size=13, color=INK, bold=False, **kwargs):
        return ctk.CTkLabel(parent, text=text, font=(FONT, size, 'bold' if bold else 'normal'), text_color=color, **kwargs)

    def button(self, parent, text, command, primary=False, width=100, height=36, **kwargs):
        return ctk.CTkButton(parent, text=text, command=command, font=(FONT, 13), height=height,
            width=width, corner_radius=8, fg_color=GREEN if primary else WHITE,
            hover_color=GREEN_HOVER if primary else '#EDF0EA', text_color='white' if primary else INK,
            border_width=0 if primary else 1, border_color=LINE, **kwargs)

    def _build(self):
        self.root.grid_columnconfigure(1, weight=1)
        self.root.grid_rowconfigure(0, weight=1)
        side = ctk.CTkFrame(self.root, width=222, corner_radius=0, fg_color=SIDE)
        side.grid(row=0, column=0, sticky='nsew')
        side.grid_propagate(False)
        self.label(side, '▣  公众号下载助手', size=20, color='white', bold=True).pack(anchor='w', padx=23, pady=(32, 28))
        self.nav_buttons = {}
        for key, title in [('library','▤   文章库'), ('links','↗   链接下载'), ('downloads','↓   下载中心')]:
            button = ctk.CTkButton(side, text=title, anchor='w', command=lambda k=key:self.show_view(k),
                height=44, fg_color='transparent', hover_color=SIDE_ACTIVE, text_color='#F2F5F1', corner_radius=8, font=(FONT, 15))
            button.pack(fill='x', padx=15, pady=3)
            self.nav_buttons[key] = button
        ctk.CTkFrame(side, height=1, fg_color='#385044').pack(fill='x', padx=24, pady=22)
        account_heading = ctk.CTkFrame(side, fg_color='transparent')
        account_heading.pack(fill='x', padx=24)
        self.label(account_heading, '我的公众号', size=12, color='#BAC9BE').pack(side='left')
        ctk.CTkButton(account_heading, text='＋', width=22, height=26, fg_color='transparent', hover_color=SIDE_ACTIVE,
            font=(FONT,20), command=self.connection_guide).pack(side='right')
        self.account_box = ctk.CTkScrollableFrame(side, fg_color='transparent', scrollbar_button_color=SIDE_ACTIVE)
        self.account_box.pack(fill='both', expand=True, padx=9, pady=12)
        ctk.CTkFrame(side, height=1, fg_color='#385044').pack(fill='x', padx=24, pady=(8,14))
        self.nav_buttons['settings'] = ctk.CTkButton(side, text='⚙   设置', anchor='w', height=40,
            fg_color='transparent', hover_color=SIDE_ACTIVE, font=(FONT,15), command=lambda:self.show_view('settings'))
        self.nav_buttons['settings'].pack(fill='x', padx=15)
        self.label(side, '本地保存 · 随时阅读', size=11, color='#A9BCAD').pack(pady=(10,22))
        self.main = ctk.CTkFrame(self.root, corner_radius=0, fg_color=BG)
        self.main.grid(row=0, column=1, sticky='nsew')
        top = ctk.CTkFrame(self.main, height=62, corner_radius=0, fg_color=BG)
        top.pack(fill='x')
        self.breadcrumb = self.label(top, '文章库', size=13, color=MUTED)
        self.breadcrumb.pack(side='left', padx=30, pady=18)
        self.connect_btn = self.button(top, '连接微信', self.toggle_connection, width=100)
        self.connect_btn.pack(side='right', padx=(10,28), pady=13)
        self.connection_badge = self.label(top, '●  准备中', size=12, color=MUTED, fg_color='#EDEFE9', corner_radius=7, width=116, height=30)
        self.connection_badge.pack(side='right')
        ctk.CTkFrame(self.main, height=1, fg_color=LINE).pack(fill='x')
        self.content = ctk.CTkFrame(self.main, fg_color='transparent')
        self.content.pack(fill='both', expand=True, padx=28, pady=(22,12))
        self.pages = {key:ctk.CTkFrame(self.content, fg_color='transparent') for key in ('library','links','downloads','settings')}
        self._build_library(self.pages['library'])
        self._build_links(self.pages['links'])
        self._build_downloads(self.pages['downloads'])
        self._build_settings(self.pages['settings'])
        footer = ctk.CTkFrame(self.main, fg_color='transparent', height=28)
        footer.pack(fill='x', padx=28, pady=(0,12))
        self.footer_path = self.label(footer, '保存位置：' + str(self.output_dir), size=11, color=MUTED)
        self.footer_path.pack(side='left')
        self.label(footer, '2.0 · 本机文章库', size=11, color=MUTED).pack(side='right')

    def _build_library(self, parent):
        heading = ctk.CTkFrame(parent, fg_color='transparent')
        heading.pack(fill='x')
        self.library_title = self.label(heading, '公众号文章库', size=28, bold=True)
        self.library_title.pack(side='left')
        self.button(heading, '打开保存目录', self.open_directory, width=130).pack(side='right')
        self.library_subtitle = self.label(parent, '连接微信，打开一篇文章，即可开始整理这个公众号的历史内容。', color=MUTED, size=13)
        self.library_subtitle.pack(anchor='w', pady=(5,20))
        stats = ctk.CTkFrame(parent, fg_color='transparent')
        stats.pack(fill='x')
        self.stat_buttons = {}
        for key,title in [('all','全部文章'),('done','已下载'),('pending','待下载'),('failed','失败')]:
            button = ctk.CTkButton(stats, text=title+'  0', width=125, height=35, fg_color='transparent',
                text_color=GREEN if key=='all' else MUTED, hover_color='#ECF0E8', font=(FONT,13,'bold' if key=='all' else 'normal'),
                command=lambda k=key:self.filter_status(k))
            button.pack(side='left', padx=(0,8))
            self.stat_buttons[key] = button
        ctk.CTkFrame(parent, height=1, fg_color=LINE).pack(fill='x', pady=(5,15))
        hint = ctk.CTkFrame(parent, fg_color=PALE, corner_radius=8)
        hint.pack(fill='x', pady=(0,16))
        self.hint = self.label(hint, 'ⓘ  先连接微信，再打开目标公众号文章；未出现时可按 ⌘R 刷新。', size=12, color='#44634B', anchor='w')
        self.hint.pack(side='left', padx=14, pady=10)
        self.button(hint, '查看指引', self.connection_guide, width=86, height=28).pack(side='right', padx=10, pady=6)
        toolbar = ctk.CTkFrame(parent, fg_color='transparent')
        toolbar.pack(fill='x', pady=(0,12))
        self.search = tk.StringVar()
        self.search.trace_add('write', lambda *args:self._search_changed())
        self.search_entry = ctk.CTkEntry(toolbar, placeholder_text='搜索标题或关键词', height=37,
            fg_color=WHITE, border_color=LINE, font=(FONT,13))
        self.search_entry.pack(side='left', fill='x', expand=True, padx=(0,16))
        self.search_entry.bind('<KeyRelease>', lambda event:self.search.set(self.search_entry.get()))
        self.scope = ctk.CTkOptionMenu(toolbar, values=['全部历史','最近30篇','自定义日期'], width=125, height=37,
            fg_color=WHITE, text_color=INK, button_color=WHITE, button_hover_color='#EDF0EA', dropdown_fg_color=WHITE,
            dropdown_text_color=INK, font=(FONT,12), command=self.scope_changed)
        self.scope.pack(side='left', padx=(0,10))
        self.read_btn = self.button(toolbar, '读取文章', self.read_articles, width=100, height=37)
        self.read_btn.pack(side='left', padx=(0,10))
        self.pause_scan_btn = self.button(toolbar, '暂停', self.pause_scan, width=65, height=37)
        self.button(toolbar, '下载全部', lambda:self.download_articles(all_items=True), width=100, height=37).pack(side='left')
        self.dates = ctk.CTkFrame(parent, fg_color='transparent')
        self.after_date = ctk.CTkEntry(self.dates, width=140, placeholder_text='开始日期 YYYY-MM-DD')
        self.after_date.pack(side='left', padx=(0,10))
        self.before_date = ctk.CTkEntry(self.dates, width=140, placeholder_text='结束日期 YYYY-MM-DD')
        self.before_date.pack(side='left')
        self.scan_label = self.label(parent, '', color=MUTED, size=11)
        self.scan_label.pack(anchor='w', pady=(0,7))
        self.table = ctk.CTkFrame(parent, fg_color=WHITE, corner_radius=10, border_width=1, border_color=LINE)
        self.table.pack(fill='both', expand=True)
        header = ctk.CTkFrame(self.table, fg_color='#F8F9F6', corner_radius=0, height=42)
        header.pack(fill='x', padx=(1,20), pady=(1,0))
        self._columns(header)
        self.select_all_var = tk.BooleanVar()
        ctk.CTkCheckBox(header, text='', variable=self.select_all_var, width=25, checkbox_width=17, checkbox_height=17,
            fg_color=GREEN, border_color='#AAB3AA', command=self.select_page).grid(row=0,column=0,padx=(14,7),pady=12)
        for col,title in [(1,'文章标题'),(2,'发布时间'),(3,'状态'),(4,'')]:
            self.label(header,title,size=12,color=MUTED,anchor='w').grid(row=0,column=col,sticky='w',padx=6)
        self.rows = ctk.CTkScrollableFrame(self.table, fg_color=WHITE, corner_radius=0, scrollbar_button_color='#C6CEC3')
        self.rows.pack(fill='both', expand=True, padx=1)
        pager = ctk.CTkFrame(self.table, fg_color=WHITE, height=40)
        pager.pack(fill='x', padx=14, pady=8)
        self.total_label = self.label(pager,'共 0 篇',size=11,color=MUTED)
        self.total_label.pack(side='left')
        self.button(pager,'›',lambda:self.turn_page(1),width=33,height=28).pack(side='right')
        self.page_label = self.label(pager,'1 / 1',size=12,width=70)
        self.page_label.pack(side='right')
        self.button(pager,'‹',lambda:self.turn_page(-1),width=33,height=28).pack(side='right')
        actions = ctk.CTkFrame(parent, fg_color=WHITE, corner_radius=10, border_width=1, border_color=LINE)
        actions.pack(fill='x', pady=(16,0))
        self.selection_label = self.label(actions,'已选择 0 篇',size=13,bold=True,width=115)
        self.selection_label.pack(side='left',padx=(14,10),pady=18)
        self.label(actions,'保存格式',size=12,color=MUTED).pack(side='left',padx=(0,10))
        for fmt in FORMATS:
            ctk.CTkCheckBox(actions,text=fmt,variable=self.format_vars[fmt],width=75 if fmt!='Markdown' else 106,
                font=(FONT,12),checkbox_width=16,checkbox_height=16,fg_color=GREEN,border_color='#AAB3AA',
                command=self.save_formats).pack(side='left',padx=5)
        self.download_btn = self.button(actions,'下载所选',self.download_articles,primary=True,width=115)
        self.download_btn.pack(side='right',padx=14,pady=12)

    @staticmethod
    def _columns(frame):
        frame.grid_columnconfigure(0,minsize=44)
        frame.grid_columnconfigure(1,weight=1)
        frame.grid_columnconfigure(2,minsize=118)
        frame.grid_columnconfigure(3,minsize=85)
        frame.grid_columnconfigure(4,minsize=40)

    def _build_links(self,parent):
        self.label(parent,'链接下载',size=28,bold=True).pack(anchor='w')
        self.label(parent,'粘贴文章链接，按需要保存文字、图片和 PDF。',color=MUTED).pack(anchor='w',pady=(6,24))
        card=ctk.CTkFrame(parent,fg_color=WHITE,corner_radius=10,border_width=1,border_color=LINE)
        card.pack(fill='both',expand=True)
        self.label(card,'文章链接',size=14,bold=True).pack(anchor='w',padx=22,pady=(20,6))
        self.label(card,'每行一条，也可以直接粘贴带链接的文字。',size=12,color=MUTED).pack(anchor='w',padx=22)
        self.link_text=ctk.CTkTextbox(card,fg_color='#F8F9F6',border_width=1,border_color=LINE,font=(FONT,14),height=240)
        self.link_text.pack(fill='both',expand=True,padx=22,pady=18)
        self.label(card,'保存格式与文章库中的选择一致，可在下方设置。',size=12,color=MUTED).pack(anchor='w',padx=22)
        format_row=ctk.CTkFrame(card,fg_color='transparent')
        format_row.pack(fill='x',padx=22,pady=18)
        for fmt in FORMATS:
            ctk.CTkCheckBox(format_row,text=fmt,variable=self.format_vars[fmt],width=105,font=(FONT,13),fg_color=GREEN,command=self.save_formats).pack(side='left',padx=(0,15))
        buttons=ctk.CTkFrame(card,fg_color='transparent')
        buttons.pack(fill='x',padx=22,pady=(0,22))
        self.button(buttons,'开始下载',self.download_links,primary=True,width=130).pack(side='right')
        self.button(buttons,'仅保存图片',lambda:self.download_links(images_only=True),width=115).pack(side='right',padx=10)
        self.button(buttons,'粘贴剪贴板',self.paste_links,width=120).pack(side='left')

    def _build_downloads(self,parent):
        self.label(parent,'下载中心',size=28,bold=True).pack(anchor='w')
        self.download_summary=self.label(parent,'所有下载任务都保存在本机，失败项目可重新尝试。',color=MUTED)
        self.download_summary.pack(anchor='w',pady=(6,20))
        buttons=ctk.CTkFrame(parent,fg_color='transparent')
        buttons.pack(fill='x',pady=(0,15))
        self.pause_download_btn=self.button(buttons,'暂停队列',self.toggle_queue,width=105)
        self.pause_download_btn.pack(side='left',padx=(0,10))
        self.button(buttons,'重试失败 / 继续未完成',self.retry_failed,width=185).pack(side='left')
        self.button(buttons,'打开保存目录',self.open_directory,width=130).pack(side='right')
        self.task_rows=ctk.CTkScrollableFrame(parent,fg_color=WHITE,corner_radius=10,border_width=1,border_color=LINE)
        self.task_rows.pack(fill='both',expand=True)
        self.label(parent,'最近动态',size=12,color=MUTED).pack(anchor='w',pady=(16,6))
        self.log_text=ctk.CTkTextbox(parent,height=105,fg_color='#ECEFE8',text_color='#53634F',font=(FONT,11),corner_radius=8)
        self.log_text.pack(fill='x')
        self.log_text.configure(state='disabled')

    def _build_settings(self,parent):
        self.label(parent,'设置',size=28,bold=True).pack(anchor='w',pady=(0,20))
        card=ctk.CTkFrame(parent,fg_color=WHITE,corner_radius=10,border_width=1,border_color=LINE)
        card.pack(fill='x')
        self.label(card,'保存位置',size=15,bold=True).pack(anchor='w',padx=24,pady=(22,6))
        self.settings_path=self.label(card,str(self.output_dir),size=12,color=MUTED,anchor='w',wraplength=660)
        self.settings_path.pack(anchor='w',padx=24,pady=(0,10))
        self.button(card,'更换目录',self.choose_directory,width=115).pack(anchor='w',padx=24,pady=(0,22))
        ctk.CTkFrame(card,height=1,fg_color=LINE).pack(fill='x',padx=24)
        self.label(card,'微信连接',size=15,bold=True).pack(anchor='w',padx=24,pady=(22,6))
        self.settings_connection=self.label(card,'正在检查连接…',size=12,color=MUTED,wraplength=730,justify='left')
        self.settings_connection.pack(anchor='w',padx=24,pady=(0,12))
        row=ctk.CTkFrame(card,fg_color='transparent')
        row.pack(fill='x',padx=24,pady=(0,22))
        self.button(row,'连接 / 断开微信',self.toggle_connection,width=140).pack(side='left',padx=(0,10))
        self.button(row,'恢复连接',lambda:self.run(lambda:self.engine.start(False)),width=110).pack(side='left')
        self.label(card,'连接期间使用本机代理；断开或退出会恢复连接前的网络设置。首次连接需要确认本机证书。',size=11,color=MUTED,wraplength=740,justify='left').pack(anchor='w',padx=24,pady=(0,22))
        notice=ctk.CTkFrame(parent,fg_color='transparent')
        notice.pack(fill='x',pady=24)
        self.label(notice,'公众号下载助手 2.0',size=14,bold=True).pack(anchor='w')
        self.label(notice,'文章正文、图片和任务记录保存在本机。历史列表取决于微信当前可见内容和有效会话。',size=12,color=MUTED,wraplength=750,justify='left').pack(anchor='w',pady=8)
        self.button(notice,'第三方组件与许可',self.show_licenses,width=160).pack(anchor='w',pady=10)

    def post(self,callback):
        if not self.closed:self.events.put(callback)

    def _drain(self):
        if self.closed:return
        for _ in range(120):
            try:self.events.get_nowait()()
            except queue.Empty:break
            except Exception as exc:self.log('界面更新未完成，请切换页面重试。')
        self.root.after(70,self._drain)

    def run(self,operation,on_success=None):
        def worker():
            try:
                result=operation()
                if on_success:self.post(lambda r=result:on_success(r))
            except Exception as exc:
                text=str(exc) if isinstance(exc,DownloadError) else '操作未完成，请检查连接后再试。'
                self.log(text)
                self.post(lambda text=text:messagebox.showerror('操作未完成',text,parent=self.root))
            finally:
                self.post(self._operation_finished)
        self.operation_busy=True
        self.connect_btn.configure(state='disabled')
        threading.Thread(target=worker,daemon=True).start()

    def _operation_finished(self):
        self.operation_busy=False
        self.connect_btn.configure(state='normal')
        self._update_connection()
        self.changed()

    def _update_connection(self):
        connected=self.engine.connected
        self.connection_badge.configure(text='●  微信已连接' if connected else '●  未连接微信',text_color=GREEN if connected else MUTED,fg_color='#E1EFDA' if connected else '#EDEFE9')
        self.connect_btn.configure(text='断开连接' if connected else '连接微信')
        self.settings_connection.configure(text=self.engine.state)
        if self.closing:self.hint.configure(text='正在保存当前文章并恢复网络设置，请稍候…')

    def _refresh(self):
        if self.closed:return
        if self.engine.process and self.engine.process.poll() is not None:
            self.engine.connected=False
            self.engine.state='连接已断开，点击连接微信重新尝试。'
            self._update_connection()
        if not self.refresh_busy and self.engine.process and self.engine.process.poll() is None:
            self.refresh_busy=True
            selected=self.selected_biz
            def worker():
                try:
                    accounts=self.engine.accounts()
                    self.store.sync_accounts(accounts)
                    state=self.engine.scan(selected) if selected else {}
                    if selected and state.get('articles'):self.store.merge(selected,state['articles'])
                    self.post(lambda state=state,biz=selected:self._apply_refresh(state,biz))
                except DownloadError:pass
                finally:self.post(lambda:setattr(self,'refresh_busy',False))
            threading.Thread(target=worker,daemon=True).start()
        self.root.after(2000,self._refresh)

    def _apply_refresh(self,state,biz):
        if state and biz:
            self.scan_states[biz]=state
        if state and biz==self.selected_biz:
            self.scan_state=state
        self._update_connection()
        self._render_accounts()
        if self.view=='library':self._render_rows()
        elif self.view=='downloads':self._render_downloads()

    def changed(self):
        self.post(self._redraw)

    def _redraw(self):
        self._render_accounts()
        if self.view=='library':self._render_rows()
        elif self.view=='downloads':self._render_downloads()

    def _render_accounts(self):
        accounts=self.store.accounts()
        signature=tuple((a['biz'],a['name'],a.get('effective'),a['biz']==self.selected_biz) for a in accounts)
        if signature==self.account_signature:return
        self.account_signature=signature
        for child in self.account_box.winfo_children():child.destroy()
        if not accounts:
            self.label(self.account_box,'连接微信后，\n公众号会出现在这里。',size=12,color='#AEC1B2',justify='left').pack(anchor='w',padx=15,pady=12)
        for account in accounts:
            ctk.CTkButton(self.account_box,text='◉  '+account['name'],anchor='w',height=39,fg_color=SIDE_ACTIVE if account['biz']==self.selected_biz else 'transparent',
                hover_color=SIDE_ACTIVE,text_color='#F2F5F1',font=(FONT,13),command=lambda a=account:self.select_account(a['biz'])).pack(fill='x',pady=3,padx=2)
        if not self.selected_biz and accounts:
            saved=self.store.settings().get('selected_biz')
            preferred=next((a for a in accounts if a['biz']==saved),None)
            if preferred is None:preferred=max(accounts,key=lambda a:len(self.store.articles(a['biz'])))
            self.select_account(preferred['biz'])

    def select_account(self,biz):
        self.selected_biz=biz
        self.store.set_setting('selected_biz',biz)
        self.selected_ids.clear();self.page=1;self.table_signature=None;self.account_signature=None
        self.scan_state=self.scan_states.get(biz,{})
        self.show_view('library')
        self._render_accounts()
        self.root.after(10,self._refresh_once)

    def _refresh_once(self):
        if not self.selected_biz:return
        biz=self.selected_biz
        def worker():
            try:
                state=self.engine.scan(biz)
                if state.get('articles'):self.store.merge(biz,state['articles'])
                self.post(lambda:self._set_scan(biz,state))
            except DownloadError:pass
        threading.Thread(target=worker,daemon=True).start()

    def _set_scan(self,biz,state):
        self.scan_states[biz]=state
        if biz==self.selected_biz:
            self.scan_state=state
            previous=state.get('options') or {}
            label={'all':'全部历史','recent':'最近30篇','date':'自定义日期'}.get(previous.get('mode'))
            if label:
                self.scope.set(label)
                self.scope_changed(label)
                if previous.get('mode')=='date':
                    for entry,key in ((self.after_date,'after'),(self.before_date,'before')):
                        if previous.get(key):
                            entry.delete(0,'end');entry.insert(0,datetime.fromtimestamp(previous[key]).strftime('%Y-%m-%d'))
            self._render_rows()

    def show_view(self,key):
        self.view=key
        for name,page in self.pages.items():
            page.pack_forget()
            self.nav_buttons[name].configure(fg_color=SIDE_ACTIVE if name==key else 'transparent')
        self.pages[key].pack(fill='both',expand=True)
        name=next((a['name'] for a in self.store.accounts() if a['biz']==self.selected_biz),'')
        titles={'library':'文章库'+(' / '+name if name else ''),'links':'链接下载','downloads':'下载中心','settings':'设置'}
        self.breadcrumb.configure(text=titles[key])
        if key=='library':self._render_rows()
        if key=='downloads':self._render_downloads()

    def filter_status(self,status):
        self.status_filter=status;self.page=1;self.table_signature=None;self._render_rows()

    def _search_changed(self):
        self.page=1;self.table_signature=None;self._render_rows()

    def filtered_articles(self):
        items=self.store.articles(self.selected_biz) if self.selected_biz else []
        query=self.search.get().strip().lower()
        def matches(item):
            status=item.get('status','pending')
            status_ok=self.status_filter=='all' or status==self.status_filter or (self.status_filter=='pending' and status in ('pending','paused','missing'))
            return status_ok and (not query or query in item['title'].lower())
        return [item for item in items if matches(item)]

    def _render_rows(self):
        if self.view!='library':return
        accounts=self.store.accounts();name=next((a['name'] for a in accounts if a['biz']==self.selected_biz),'公众号文章库')
        self.library_title.configure(text=name)
        self.library_subtitle.configure(text='管理历史文章，保存正文与图片。' if self.selected_biz else '连接微信，打开一篇文章，即可开始整理这个公众号的历史内容。')
        self.breadcrumb.configure(text='文章库 / '+name if self.selected_biz else '文章库')
        all_items=self.store.articles(self.selected_biz) if self.selected_biz else []
        counts={'all':len(all_items),'done':sum(x['status']=='done' for x in all_items),'pending':sum(x['status'] in ('pending','paused','missing') for x in all_items),'failed':sum(x['status']=='failed' for x in all_items)}
        for key,title in [('all','全部文章'),('done','已下载'),('pending','待下载'),('failed','失败')]:
            self.stat_buttons[key].configure(text=f'{title}  {counts[key]}',text_color=GREEN if self.status_filter==key else MUTED)
        items=self.filtered_articles();pages=max(1,(len(items)+self.page_size-1)//self.page_size);self.page=min(self.page,pages)
        page_items=items[(self.page-1)*self.page_size:self.page*self.page_size]
        self.current_page_items=page_items
        self.total_label.configure(text=f'共 {len(items)} 篇'+(' · 列表为本次微信可见内容' if items else ''))
        self.page_label.configure(text=f'{self.page} / {pages}')
        state=self.scan_state
        self.scan_label.configure(text=state.get('message') or ('选择读取范围，点击“读取文章”。' if self.selected_biz else ''))
        running=state.get('status')=='running'
        self.read_btn.configure(text='继续读取' if state.get('status')=='paused' else '读取中…' if running else '读取文章',state='disabled' if running or not self.selected_biz else 'normal')
        if running and not self.pause_scan_btn.winfo_ismapped():self.pause_scan_btn.pack(side='left',padx=(0,10))
        elif not running:self.pause_scan_btn.pack_forget()
        self.selection_label.configure(text=f'已选择 {len(self.selected_ids)} 篇')
        self.download_btn.configure(text=f'下载 {len(self.selected_ids)} 篇' if self.selected_ids else '下载所选',state='normal' if self.selected_ids else 'disabled')
        signature=tuple((x['id'],x['title'],x['status'],x.get('error'),x['id'] in self.selected_ids) for x in page_items)
        signature=(self.selected_biz,self.page,signature)
        if signature==self.table_signature:return
        self.table_signature=signature
        for child in self.rows.winfo_children():child.destroy()
        self.row_variables={}
        self.select_all_var.set(bool(page_items) and all(x['id'] in self.selected_ids for x in page_items))
        if not page_items:
            empty=ctk.CTkFrame(self.rows,fg_color='transparent')
            empty.pack(fill='both',expand=True,pady=55)
            self.label(empty,'▤',size=40,color='#A5B5A0').pack(pady=(0,14))
            self.label(empty,'还没有文章' if not query_active(self) else '没有找到匹配的文章',size=18,bold=True).pack()
            self.label(empty,'连接微信并打开文章，选择左侧公众号后读取历史。' if not self.selected_biz else '点击上方“读取文章”，或调整搜索与筛选条件。',color=MUTED,size=12).pack(pady=10)
            if not self.selected_biz:self.button(empty,'连接微信',self.toggle_connection,primary=True,width=120).pack(pady=12)
        for item in page_items:
            selected=item['id'] in self.selected_ids
            row=ctk.CTkFrame(self.rows,fg_color='#F0F7EC' if selected else WHITE,corner_radius=0,height=59)
            row.pack(fill='x');self._columns(row)
            var=tk.BooleanVar(value=selected);self.row_variables[item['id']]=var
            ctk.CTkCheckBox(row,text='',variable=var,width=25,checkbox_width=17,checkbox_height=17,fg_color=GREEN,
                border_color='#AAB3AA',command=lambda i=item['id'],v=var:self.select_row(i,v.get())).grid(row=0,column=0,padx=(12,7),pady=18)
            title=item['title'][:37]+('…' if len(item['title'])>37 else '')
            self.label(row,title,size=14,anchor='w').grid(row=0,column=1,sticky='ew',padx=(6,10))
            date=datetime.fromtimestamp(item['published']).strftime('%Y-%m-%d') if item.get('published') else '—'
            self.label(row,date,size=12,color=MUTED).grid(row=0,column=2,sticky='w',padx=6)
            status=item['status'];color=GREEN if status=='done' else '#AE4C35' if status=='failed' else MUTED
            self.label(row,STATUS.get(status,status),size=11,color=color,fg_color='#E4F0DD' if status=='done' else '#F2F3EF',corner_radius=6,width=66,height=25).grid(row=0,column=3,padx=6)
            ctk.CTkButton(row,text='↗' if status=='done' else '↓',width=28,height=28,fg_color='transparent',hover_color=PALE,text_color=GREEN,
                font=(FONT,18),command=lambda x=item:self.open_item(x) if x['status']=='done' else self.enqueue_items([x])).grid(row=0,column=4,padx=4)
            ctk.CTkFrame(self.rows,height=1,fg_color='#EFF1EB').pack(fill='x')

    def select_row(self,identity,checked):
        if checked:self.selected_ids.add(identity)
        else:self.selected_ids.discard(identity)
        self.table_signature=None;self._render_rows()

    def select_page(self):
        checked=self.select_all_var.get()
        for item in getattr(self,'current_page_items',[]):
            if checked:self.selected_ids.add(item['id'])
            else:self.selected_ids.discard(item['id'])
        self.table_signature=None;self._render_rows()

    def select_all_shortcut(self,event):
        if self.view=='library' and not isinstance(self.root.focus_get(),(tk.Entry,tk.Text)):
            self.selected_ids.update(x['id'] for x in self.filtered_articles());self.table_signature=None;self._render_rows();return 'break'

    def turn_page(self,direction):
        pages=max(1,(len(self.filtered_articles())+self.page_size-1)//self.page_size)
        self.page=max(1,min(pages,self.page+direction));self.table_signature=None;self._render_rows()

    def scope_changed(self,value):
        if value=='自定义日期':self.dates.pack(fill='x',pady=5,before=self.scan_label)
        else:self.dates.pack_forget()

    def read_articles(self):
        if not self.selected_biz:return
        biz=self.selected_biz;scope=self.scope.get();mode={'全部历史':'all','最近30篇':'recent','自定义日期':'date'}[scope]
        after=before=0
        if mode=='date':
            try:
                after=int(datetime.strptime(self.after_date.get().strip(),'%Y-%m-%d').timestamp())
                before=int(datetime.strptime(self.before_date.get().strip(),'%Y-%m-%d').timestamp())+86399
                if before<after:raise ValueError()
            except ValueError:messagebox.showerror('日期格式','请输入正确的开始、结束日期，例如 2026-01-01。',parent=self.root);return
        previous=self.scan_state.get('options') or {}
        resume=self.scan_state.get('status')=='paused' and previous.get('mode')==mode
        if mode=='date':resume=resume and previous.get('after')==after and previous.get('before')==before
        self.read_btn.configure(state='disabled')
        self.run(lambda:self.engine.start_scan(biz,mode,30,after,before,resume),lambda state:self._set_scan(biz,state))

    def pause_scan(self):
        if self.selected_biz:self.run(lambda:self.engine.pause_scan(self.selected_biz))

    def save_formats(self):
        self.store.set_setting('formats',self.formats())

    def formats(self):return [fmt for fmt,var in self.format_vars.items() if var.get()]

    def download_articles(self,all_items=False):
        items=self.filtered_articles() if all_items else [x for x in self.store.articles(self.selected_biz) if x['id'] in self.selected_ids]
        self.enqueue_items(items)

    def enqueue_items(self,items,formats=None):
        if not items:messagebox.showinfo('没有选择文章','请先选择要下载的文章。',parent=self.root);return
        try:
            added,skipped=self.exports.enqueue(items,formats or self.formats())
            self.log(f'已加入 {added} 篇，跳过已保存或正在处理的 {skipped} 篇。')
            self.show_view('downloads')
        except DownloadError as exc:messagebox.showerror('无法开始下载',str(exc),parent=self.root)

    def download_links(self,images_only=False):
        import re
        raw=self.link_text.get('1.0','end')
        urls=[url.rstrip(').,，。；;') for url in re.findall(r'https://mp\.weixin\.qq\.com/[^\s<>"\]]+',raw)]
        if not urls:messagebox.showinfo('请输入链接','请粘贴公众号文章链接。',parent=self.root);return
        try:self.enqueue_items(self.store.add_urls(list(dict.fromkeys(urls))),['图片'] if images_only else None)
        except DownloadError as exc:messagebox.showerror('链接不受支持',str(exc),parent=self.root)

    def paste_links(self):
        try:self.link_text.insert('end',self.root.clipboard_get())
        except tk.TclError:pass

    def _render_downloads(self):
        if self.view!='downloads':return
        items=[x for x in self.store.articles() if x.get('requested_formats')]
        counts={state:sum(x['status']==state for x in items) for state in STATUS}
        self.download_summary.configure(text=f"已保存 {counts['done']} 篇 · 下载中 {counts['downloading']} · 排队 {counts['queued']} · 失败 {counts['failed']} · 暂停 {counts['paused']}")
        signature=tuple((x['id'],x['title'],x['status'],x.get('error'),tuple(x.get('formats') or [])) for x in items)
        if signature==getattr(self,'download_signature',None):return
        self.download_signature=signature
        for child in self.task_rows.winfo_children():child.destroy()
        if not items:
            self.label(self.task_rows,'还没有下载任务',size=19,bold=True).pack(pady=(65,12))
            self.label(self.task_rows,'从文章库选择文章，或在“链接下载”中粘贴链接。',size=13,color=MUTED).pack()
        for item in sorted(items,key=lambda x:x.get('updated',0),reverse=True)[:120]:
            row=ctk.CTkFrame(self.task_rows,fg_color=WHITE,corner_radius=0)
            row.pack(fill='x',padx=12,pady=7)
            text=ctk.CTkFrame(row,fg_color='transparent')
            text.pack(side='left',fill='x',expand=True,pady=8)
            self.label(text,item['title'][:48],size=13,bold=True,anchor='w').pack(anchor='w')
            detail=item.get('error') or ' · '.join(item.get('formats') or item.get('requested_formats') or [])
            self.label(text,detail,size=11,color='#B35942' if item['status']=='failed' else MUTED,anchor='w',wraplength=620,justify='left').pack(anchor='w',pady=(5,0))
            self.label(row,STATUS.get(item['status'],item['status']),size=12,color=GREEN if item['status']=='done' else MUTED,width=80).pack(side='right',padx=10)
            self.button(row,'打开' if item['status']=='done' else '重试',lambda x=item:self.open_item(x) if x['status']=='done' else self.enqueue_items([x]),width=60,height=30).pack(side='right')
            ctk.CTkFrame(self.task_rows,height=1,fg_color=LINE).pack(fill='x',padx=12)

    def toggle_queue(self):
        if self.exports.paused.is_set():self.exports.paused.clear();self.pause_download_btn.configure(text='暂停队列');self.log('队列已继续。')
        else:self.exports.paused.set();self.pause_download_btn.configure(text='继续队列');self.log('当前文章完成后暂停，已排队项目会保留。')

    def retry_failed(self):
        items=[x for x in self.store.articles() if x['status'] in ('failed','paused','missing') and x.get('requested_formats')]
        if not items:messagebox.showinfo('无需重试','当前没有失败或未完成的任务。',parent=self.root);return
        try:
            total=0
            for item in items:total+=self.exports.enqueue([item],item['requested_formats'])[0]
            self.exports.paused.clear();self.pause_download_btn.configure(text='暂停队列');self.log(f'已继续 {total} 篇文章。')
        except DownloadError as exc:messagebox.showerror('无法重试',str(exc),parent=self.root)

    def toggle_connection(self):
        if self.operation_busy:return
        self.hint.configure(text='正在连接微信，请稍候…' if not self.engine.connected else '正在恢复网络设置…')
        self.run(self.engine.disconnect if self.engine.connected else self.engine.connect,
            lambda result:self.hint.configure(text='ⓘ  已连接。请在微信中打开文章，新公众号将自动出现在左侧。' if self.engine.connected else 'ⓘ  已断开微信连接，文章列表和已下载文件仍保留。'))

    def connection_guide(self):
        dialog=ctk.CTkToplevel(self.root);dialog.title('添加公众号');dialog.geometry('560x350');dialog.transient(self.root);dialog.grab_set();dialog.configure(fg_color=BG)
        self.label(dialog,'打开一篇文章，开始整理这个公众号',size=20,bold=True).pack(anchor='w',padx=26,pady=(25,14))
        self.label(dialog,'1. 点击主窗口右上角“连接微信”。\n2. 在电脑微信里打开目标公众号任意一篇文章。\n3. 公众号会出现在左侧，选中后点击“读取文章”。',size=13,color=MUTED,justify='left').pack(anchor='w',padx=26,pady=8)
        self.label(dialog,'没出现？在文章窗口按 ⌘R 刷新；也可以粘贴链接生成新入口。',size=12,color=MUTED).pack(anchor='w',padx=26,pady=(14,8))
        entry=ctk.CTkEntry(dialog,placeholder_text='粘贴公众号文章链接',height=36,font=(FONT,12));entry.pack(fill='x',padx=26)
        def copy():
            from urllib.parse import urlsplit,urlunsplit,parse_qsl,urlencode
            try:
                parsed=urlsplit(entry.get().strip())
                if parsed.scheme!='https' or parsed.hostname!='mp.weixin.qq.com':raise ValueError()
                parts=[(k,v) for k,v in parse_qsl(parsed.query) if k!='_download_reload']
                parts.append(('_download_reload',str(time.time_ns())))
                link=urlunsplit(parsed._replace(query=urlencode(parts),fragment=''))
                self.root.clipboard_clear();self.root.clipboard_append(link);self.root.update()
                copied.configure(text='已复制，请在微信中打开')
            except ValueError:messagebox.showerror('链接格式','请粘贴完整的微信公众号文章链接。',parent=dialog)
        copied=self.button(dialog,'复制新链接',copy,primary=True,width=160)
        copied.pack(anchor='e',padx=26,pady=17)

    def log(self,text):
        if self.closed:return
        def append():
            self.messages.append(time.strftime('%H:%M')+'  '+str(text));self.messages=self.messages[-80:]
            self.log_text.configure(state='normal');self.log_text.delete('1.0','end');self.log_text.insert('end','\n'.join(self.messages));self.log_text.configure(state='disabled');self.log_text.see('end')
        self.post(append)

    def open_directory(self):
        self.output_dir.mkdir(parents=True,exist_ok=True);subprocess.Popen(['open',str(self.output_dir)])

    def open_item(self,item):
        directory=item.get('directory')
        if directory and Path(directory).exists():subprocess.Popen(['open',directory])
        else:messagebox.showinfo('文件不存在','文件可能已移动，请重新下载。',parent=self.root)

    def choose_directory(self):
        selected=filedialog.askdirectory(initialdir=str(self.output_dir if self.output_dir.exists() else Path.home()),parent=self.root)
        if selected:
            self.output_dir=Path(selected);self.exports.output_dir=self.output_dir;self.engine.output=str(self.output_dir)
            self.store.set_setting('output_dir',str(self.output_dir));self.settings_path.configure(text=str(self.output_dir));self.footer_path.configure(text='保存位置：'+str(self.output_dir))

    def show_licenses(self):
        text=(resource_dir()/'THIRD_PARTY_NOTICES.md').read_text()
        messagebox.showinfo('第三方组件与许可',text,parent=self.root)

    def close(self):
        if self.closing:return
        self.closing=True;self.exports.stopped.set();self.engine.state='正在完成当前文章并恢复网络设置…';self._update_connection()
        self.connect_btn.configure(state='disabled');self.read_btn.configure(state='disabled');self.download_btn.configure(state='disabled')
        def cleanup():
            try:
                self.exports.close();self.engine.close()
                self.post(self._finish_close)
            except Exception:
                self.post(lambda:messagebox.showerror('退出未完成','请在设置中恢复连接后再退出。',parent=self.root))
                self.post(lambda:setattr(self,'closing',False))
        threading.Thread(target=cleanup,daemon=True).start()

    def _finish_close(self):
        self.closed=True;self.root.destroy()


def query_active(app):return bool(app.search.get().strip() or app.status_filter!='all')


def main():
    ctk.set_appearance_mode('Light')
    ctk.set_default_color_theme('green')
    root=ctk.CTk()
    app=DesktopApp(root)
    try:
        root.mainloop()
    finally:
        # Also covers a system Quit event that ends Tk without WM_DELETE_WINDOW.
        app.exports.close()
        app.engine.close()


if __name__=='__main__':main()
