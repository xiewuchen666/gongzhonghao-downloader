"""Desktop workflow for account history, isolated from single-link tasks."""
import json
import sys
import threading
from pathlib import Path
from tkinter import END, filedialog, messagebox

import customtkinter as ctk

from account_history import AccountArchive, HistoryClient, capture_cached_session, identify_account, load_history_file, wechat_url
from downloader import DownloadError, WechatDownloader

UI_FONT = "PingFang SC" if sys.platform == "darwin" else "Microsoft YaHei UI"


class HistoryWindow:
    def __init__(self, app):
        self.app = app
        self.account = None
        self.archive = None
        self.busy = False
        self.stop = threading.Event()
        self.window = ctk.CTkToplevel(app.root)
        self.window.title("公众号历史内容下载")
        self.window.geometry("800x700")
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        frame = ctk.CTkScrollableFrame(self.window)
        frame.pack(fill="both", expand=True, padx=14, pady=14)
        ctk.CTkLabel(frame, text="整号内容归档", font=(UI_FONT, 20, "bold")).pack(anchor="w")
        ctk.CTkLabel(frame, text="先识别公众号，再获取或导入历史列表，最后下载。文字、贴图按实际解析结果保存。",
                     wraplength=720, justify="left").pack(anchor="w", pady=8)
        ctk.CTkLabel(frame, text="该公众号任意一条内容的链接").pack(anchor="w")
        self.link = ctk.CTkEntry(frame)
        self.link.pack(fill="x", pady=4)
        urls = app.get_input_urls()
        if urls:
            self.link.insert(0, urls[0])
        self.buttons = []
        self.button(frame, "① 识别公众号", self.identify)
        self.identity = ctk.CTkLabel(frame, text="尚未识别公众号", wraplength=720, justify="left")
        self.identity.pack(anchor="w", pady=4)
        ctk.CTkLabel(frame, text="历史页入口（复制到微信中打开；公开入口本身不能获取完整历史）").pack(anchor="w")
        self.home = ctk.CTkEntry(frame)
        self.home.pack(fill="x", pady=4)
        self.home.configure(state="readonly")
        ctk.CTkLabel(frame, text="在微信打开上面的入口后，可尝试读取最近一小时的网页缓存；不读取聊天数据库。",
                     wraplength=720, justify="left").pack(anchor="w", pady=4)
        self.button(frame, "尝试从本机微信网页缓存获取历史列表", self.capture)
        ctk.CTkLabel(frame, text="② 获取列表：可导入历史响应 JSON / HAR；也可使用下面的有效会话。",
                     wraplength=720, justify="left").pack(anchor="w", pady=(12, 4))
        self.button(frame, "从文件导入历史列表…", self.import_file)
        ctk.CTkLabel(frame, text="高级：带临时会话参数的历史页地址（仅保留在内存中）").pack(anchor="w", pady=(8, 0))
        self.session_url = ctk.CTkEntry(frame, show="•")
        self.session_url.pack(fill="x", pady=4)
        ctk.CTkLabel(frame, text="Cookie（可选，仅当该历史请求需要时提供；不写入清单）").pack(anchor="w")
        self.cookie = ctk.CTkEntry(frame, show="•")
        self.cookie.pack(fill="x", pady=4)
        self.button(frame, "读取历史列表（需要有效会话）", self.collect)
        self.coverage = ctk.CTkLabel(frame, text="尚无列表。导入文件不能自动证明全部历史已收齐。", wraplength=720, justify="left")
        self.coverage.pack(anchor="w", pady=8)
        self.button(frame, "③ 下载已获取内容 / 继续上次任务", self.download)
        ctk.CTkButton(frame, text="停止", command=self.stop.set, fg_color="#795548").pack(anchor="w", pady=6)
        ctk.CTkLabel(frame, text="保存在主窗口选择的目录；每条内容保存文字、HTML、图片和来源。\n"
                     "暂不支持的音视频或其他消息会保留原始消息数据并列为未支持，不计作成功。",
                     wraplength=720, justify="left").pack(anchor="w", pady=8)
        self.window.after(100, self.window.lift)

    def button(self, frame, title, command):
        button = ctk.CTkButton(frame, text=title, command=command, width=300)
        button.pack(anchor="w", pady=4)
        self.buttons.append(button)

    def close(self):
        self.stop.set()
        if self.busy:
            messagebox.showinfo("正在停止", "会在当前网络请求结束后停止，再关闭此窗口。", parent=self.window)
            return
        self.app.history_window = None
        self.window.destroy()

    def launch(self, operation):
        if self.busy or self.app.downloading:
            return
        self.busy = True
        self.stop.clear()
        self.app.set_downloading(True)
        for button in self.buttons:
            button.configure(state="disabled")
        def worker():
            try:
                operation()
            except Exception as exc:
                # No traceback or raw request URLs in user logs.
                error = str(exc) if isinstance(exc, DownloadError) else "处理失败，请检查文件、网络和保存目录。"
                self.app.log(error)
                self.app.post_ui(lambda: messagebox.showerror("未完成", error, parent=self.window))
            finally:
                self.app.post_ui(self.finished)
        threading.Thread(target=worker, daemon=True).start()

    def finished(self):
        self.busy = False
        self.app.set_downloading(False)
        for button in self.buttons:
            button.configure(state="normal")
        if self.archive:
            items = self.archive.data["items"]
            saved = sum(item["status"] == "saved" for item in items)
            failed = sum(item["status"] == "failed" for item in items)
            unsupported = sum(item["status"] == "unsupported" for item in items)
            self.coverage.configure(text=f"列表 {len(items)} 条；已保存 {saved}，失败 {failed}，未支持 {unsupported}。\n" +
                                    self.archive.data["coverage_note"])

    def identify(self):
        url = self.link.get().strip()
        output = self.app.output_var.get().strip()
        if not output:
            messagebox.showerror("缺少目录", "请先在主窗口选择保存目录。", parent=self.window)
            return
        def operation():
            client = WechatDownloader()
            try:
                wechat_url(url)
                try:
                    account = identify_account(url)
                except DownloadError:
                    # Short links need public HTML to discover __biz.
                    source = client.fetch_article(url)
                    account = identify_account(url, source)
                self.account = account
                self.archive = AccountArchive(Path(output).expanduser(), account, log=self.app.log)
                self.archive.save()
                self.app.post_ui(self.show_identity)
                self.app.log("已识别公众号。历史页入口已显示在整号下载窗口。")
            finally:
                client.session.close()
        self.launch(operation)

    def show_identity(self):
        self.identity.configure(text="公众号：" + (self.account["name"] or "名称未知") + "\n标识：" + self.account["biz"])
        self.home.configure(state="normal")
        self.home.delete(0, END)
        self.home.insert(0, self.account["home_url"])
        self.home.configure(state="readonly")

    def ready(self):
        if not self.archive:
            messagebox.showinfo("先识别公众号", "请先输入链接并点击①识别公众号。", parent=self.window)
            return False
        return True

    def import_file(self):
        if not self.ready():
            return
        path = filedialog.askopenfilename(parent=self.window, filetypes=[("历史 JSON / HAR", "*.json *.har")])
        if not path:
            return
        def operation():
            records = load_history_file(path, self.account["biz"])
            self.archive.merge(records)
            if not self.archive.data["history_complete"]:
                self.archive.set_coverage(False, "已导入文件；不能确认历史是否完整，请核对日期范围。")
            self.app.log(f"导入 {len(records)} 条历史消息，重复消息已合并。")
        self.launch(operation)

    def collect(self):
        if not self.ready():
            return
        url, cookie = self.session_url.get().strip(), self.cookie.get().strip()
        def operation():
            client = WechatDownloader()
            try:
                history = HistoryClient(client.session, self.account, url, cookie)
                history.collect(self.archive, lambda: self.stop.is_set() or self.app.closed)
            finally:
                client.session.close()
        self.launch(operation)

    def capture(self):
        if not self.ready():
            return
        def operation():
            url = capture_cached_session(self.account["biz"])
            client = WechatDownloader()
            try:
                self.app.log("找到当前公众号的候选会话，正在向微信验证并读取列表；候选不等于验证成功。")
                HistoryClient(client.session, self.account, url).collect(self.archive,
                    lambda: self.stop.is_set() or self.app.closed)
            finally:
                client.session.close()
        self.launch(operation)

    def download(self):
        if not self.ready():
            return
        if not self.archive.data["items"]:
            messagebox.showinfo("列表为空", "请先获取或导入历史列表。", parent=self.window)
            return
        def operation():
            client = WechatDownloader()
            try:
                self.archive.download(client, lambda: self.stop.is_set() or self.app.closed)
                self.app.log("本次下载结束。完整情况请查看历史清单；可再次点击下载，跳过已完成内容。")
            finally:
                client.session.close()
        self.launch(operation)
