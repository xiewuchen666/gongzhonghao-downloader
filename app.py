"""macOS desktop interface for the WeChat article downloader."""
import hashlib
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import traceback
from pathlib import Path
from tkinter import BOTH, END, LEFT, RIGHT, filedialog, messagebox
import tkinter as tk
import customtkinter as ctk

from downloader import ArticleExporter, DownloadError, WechatDownloader, extract_article_urls, sanitize_filename

UI_FONT = "PingFang SC" if sys.platform == "darwin" else "Microsoft YaHei UI"
MONO_FONT = "Menlo" if sys.platform == "darwin" else "Consolas"

class App(ArticleExporter):
    def __init__(self, root: ctk.CTk):
        super().__init__(log=self.log)
        self.root = root
        self.root.title("公众号下载助手 · macOS" if sys.platform == "darwin" else "公众号下载助手 · Windows")
        self.root.geometry("880x760")
        self.root.minsize(800, 680)
        if sys.platform == "win32":
            icon_path = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)) / "assets" / "wechat_downloader.ico"
            if icon_path.is_file():
                try:
                    self.root.iconbitmap(str(icon_path))
                except tk.TclError:
                    pass

        self.output_var = tk.StringVar(value=str(Path.home() / "Desktop" / "公众号下载结果"))
        self.downloading = False
        self.action_buttons = []
        self.history_window = None

        self.events = queue.Queue()
        self.closed = False
        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(100, self.drain_events)
        shortcut_mod = "Command" if sys.platform == "darwin" else "Control"
        self.root.bind(f"<{shortcut_mod}-Return>", lambda event: self.start_task("pdf"))
        self.root.bind(f"<{shortcut_mod}-o>", lambda event: self.choose_output_dir())

    def _build_ui(self):
        # 整体容器，设置内边距
        wrapper = ctk.CTkFrame(self.root, fg_color="transparent")
        wrapper.pack(fill=BOTH, expand=True, padx=20, pady=20)

        # 1. 头部区域
        header = ctk.CTkFrame(wrapper, fg_color="transparent")
        header.pack(fill="x", pady=(0, 10))

        title_label = ctk.CTkLabel(
            header,
            text="微信公众号下载助手",
            font=(UI_FONT, 20, "bold")
        )
        title_label.pack(side=LEFT, anchor="w")

        # 深浅色主题切换开关
        def toggle_theme():
            if theme_switch.get() == 1:
                ctk.set_appearance_mode("dark")
            else:
                ctk.set_appearance_mode("light")

        theme_switch = ctk.CTkSwitch(
            header,
            text="深色模式",
            font=(UI_FONT, 12),
            command=toggle_theme,
            onvalue=1,
            offvalue=0
        )
        theme_switch.pack(side=RIGHT, anchor="e")
        if ctk.get_appearance_mode() == "Dark":
            theme_switch.select()

        # 提示标签
        hint_label = ctk.CTkLabel(
            wrapper,
            text="支持单条或批量公众号文章链接（每行一条）。支持 Chrome / Edge Cookie；PDF 使用本机浏览器。",
            font=(UI_FONT, 12),
            text_color=("#555555", "#aaaaaa")
        )
        hint_label.pack(anchor="w", pady=(0, 15))

        # 2. 配置卡片区域 (输入链接与保存路径)
        config_card = ctk.CTkFrame(wrapper, corner_radius=12)
        config_card.pack(fill="x", pady=(0, 15), ipady=5)

        # 链接输入部分
        url_label = ctk.CTkLabel(
            config_card,
            text="文章链接",
            font=(UI_FONT, 13, "bold")
        )
        url_label.grid(row=0, column=0, sticky="nw", padx=15, pady=(15, 5))

        self.url_text = ctk.CTkTextbox(
            config_card,
            height=120,
            font=(MONO_FONT, 12),
            border_width=1,
            corner_radius=8
        )
        self.url_text.grid(row=0, column=1, columnspan=2, sticky="ew", padx=(0, 15), pady=(15, 5))

        # 保存路径部分
        path_label = ctk.CTkLabel(
            config_card,
            text="保存目录",
            font=(UI_FONT, 13, "bold")
        )
        path_label.grid(row=1, column=0, sticky="w", padx=15, pady=(10, 15))

        output_entry = ctk.CTkEntry(
            config_card,
            textvariable=self.output_var,
            font=(UI_FONT, 12),
            corner_radius=8
        )
        output_entry.grid(row=1, column=1, sticky="ew", padx=(0, 10), pady=(10, 15))

        choose_btn = ctk.CTkButton(
            config_card,
            text="选择目录",
            width=90,
            font=(UI_FONT, 12),
            command=self.choose_output_dir,
            corner_radius=8,
            fg_color=("#3B8ED0", "#1F6AA5"),
            hover_color=("#2C73B0", "#144870")
        )
        choose_btn.grid(row=1, column=2, sticky="e", padx=(0, 15), pady=(10, 15))

        config_card.columnconfigure(1, weight=1)

        options = ctk.CTkFrame(wrapper, fg_color="transparent")
        options.pack(fill="x", pady=(0, 12))
        self.cookie_var = tk.BooleanVar(value=True)
        ctk.CTkCheckBox(options, text="尝试读取 Chrome / Edge 的微信 Cookie", variable=self.cookie_var,
                       font=(UI_FONT, 12)).pack(side=LEFT)
        ctk.CTkButton(options, text="打开保存目录", width=110,
                      command=self.open_output_dir).pack(side=RIGHT)

        # 3. 动作操作栏
        actions = ctk.CTkFrame(wrapper, fg_color="transparent")
        actions.pack(fill="x", pady=(0, 12))

        # 高亮的“输出 PDF”按钮 (作为推荐的核心功能)
        self.pdf_btn = ctk.CTkButton(
            actions,
            text="输出 PDF",
            font=(UI_FONT, 13, "bold"),
            command=lambda: self.start_task("pdf"),
            corner_radius=8,
            fg_color=("#1A8CFF", "#0080FF"),
            hover_color=("#0073E6", "#0066CC"),
            text_color="white"
        )
        self.pdf_btn.pack(side=LEFT, expand=True, fill="x", padx=(0, 6))

        # 普通“下载文章”按钮
        self.article_btn = ctk.CTkButton(
            actions,
            text="下载文章",
            font=(UI_FONT, 13, "bold"),
            command=lambda: self.start_task("text"),
            corner_radius=8,
            fg_color=("#2B719E", "#1F538D"),
            hover_color=("#1E4E6D", "#1A4475"),
            text_color="white"
        )
        self.article_btn.pack(side=LEFT, expand=True, fill="x", padx=6)

        # 普通“下载图片”按钮
        self.image_btn = ctk.CTkButton(
            actions,
            text="下载图片",
            font=(UI_FONT, 13, "bold"),
            command=lambda: self.start_task("images"),
            corner_radius=8,
            fg_color=("#2B719E", "#1F538D"),
            hover_color=("#1E4E6D", "#1A4475"),
            text_color="white"
        )
        self.image_btn.pack(side=LEFT, expand=True, fill="x", padx=6)

        # “清空日志”辅助按钮
        clear_btn = ctk.CTkButton(
            actions,
            text="清空日志",
            font=(UI_FONT, 13),
            command=self.clear_log,
            corner_radius=8,
            fg_color=("#808080", "#505050"),
            hover_color=("#707070", "#404040"),
            text_color="white"
        )
        clear_btn.pack(side=LEFT, expand=True, fill="x", padx=(6, 0))

        self.action_buttons = [self.image_btn, self.article_btn, self.pdf_btn]
        history_btn = ctk.CTkButton(wrapper, text="整号下载…（识别公众号 / 历史列表 / 继续下载）",
                                    command=self.open_history_window, font=(UI_FONT, 13))
        history_btn.pack(fill="x", pady=(0, 12))
        self.action_buttons.append(history_btn)

        # 4. 进度条 (细边流光风格)
        self.progress = ctk.CTkProgressBar(wrapper, height=6, corner_radius=3)
        self.progress.pack(fill="x", pady=(0, 15))
        self.progress.set(0)

        # 5. 终端样式日志区域
        log_card = ctk.CTkFrame(wrapper, corner_radius=12)
        log_card.pack(fill=BOTH, expand=True)

        log_title = ctk.CTkLabel(
            log_card,
            text="任务执行日志",
            font=(UI_FONT, 12, "bold")
        )
        log_title.pack(anchor="w", padx=15, pady=(8, 4))

        self.log_text = ctk.CTkTextbox(
            log_card,
            font=(MONO_FONT, 11),
            fg_color=("#222222", "#181818"),
            text_color="#00FF00",
            border_width=1,
            corner_radius=8
        )
        self.log_text.pack(fill=BOTH, expand=True, padx=15, pady=(0, 15))

    def choose_output_dir(self):
        initial = Path(self.output_var.get()).expanduser()
        selected = filedialog.askdirectory(initialdir=str(initial if initial.is_dir() else Path.home()), parent=self.root)
        if selected:
            self.output_var.set(selected)

    def open_history_window(self):
        if self.history_window:
            self.history_window.window.lift()
            return
        from history_ui import HistoryWindow
        self.history_window = HistoryWindow(self)

    def post_ui(self, callback):
        if not self.closed:
            self.events.put(callback)

    def drain_events(self):
        if self.closed:
            return
        for _ in range(100):
            try:
                callback = self.events.get_nowait()
            except queue.Empty:
                break
            callback()
        self.root.after(100, self.drain_events)

    def on_close(self):
        if self.downloading and not messagebox.askyesno("任务仍在运行", "关闭窗口会中断当前任务，确定退出？", parent=self.root):
            return
        self.closed = True
        self.root.destroy()

    def open_output_dir(self):
        path = Path(self.output_var.get()).expanduser()
        try:
            path.mkdir(parents=True, exist_ok=True)
            resolved = str(path.resolve())
            if sys.platform == "win32":
                os.startfile(resolved)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", resolved])
            else:
                subprocess.Popen(["xdg-open", resolved])
        except OSError as exc:
            messagebox.showerror("无法打开目录", str(exc), parent=self.root)

    def log(self, message: str):
        if self.closed:
            return
        if threading.current_thread() is threading.main_thread():
            self.log_text.insert(END, message + "\n")
            self.log_text.see(END)
        else:
            self.post_ui(lambda: self.log(message))

    def clear_log(self):
        self.log_text.delete("1.0", END)

    def get_input_urls(self) -> list:
        raw_text = self.url_text.get("1.0", END).strip()
        return extract_article_urls(raw_text)

    def set_downloading(self, downloading: bool):
        self.downloading = downloading
        if downloading:
            for button in self.action_buttons:
                button.configure(state="disabled")
            self.progress.configure(mode="indeterminate")
            self.progress.start()
        else:
            for button in self.action_buttons:
                button.configure(state="normal")
            self.progress.stop()
            self.progress.configure(mode="determinate")
            self.progress.set(0)

    def start_task(self, task_type: str):
        if self.downloading:
            return

        urls = self.get_input_urls()
        if not urls:
            messagebox.showerror("缺少链接", "请先输入公众号文章链接，每行一条。")
            return

        output_dir = str(Path(self.output_var.get().strip()).expanduser()) if self.output_var.get().strip() else ""
        if not output_dir:
            messagebox.showerror("缺少目录", "请先选择保存目录。")
            return

        if task_type == "pdf":
            try:
                if not self.find_pdf_browser():
                    raise DownloadError("请先安装 Google Chrome 或 Microsoft Edge。")
            except DownloadError as exc:
                messagebox.showerror("需要浏览器", str(exc), parent=self.root)
                return
        self.clear_log()
        self.set_downloading(True)
        thread = threading.Thread(target=self._download_worker, args=(urls, output_dir, task_type, self.cookie_var.get()), daemon=True)
        thread.start()

    @staticmethod
    def article_directory(output_dir: Path, title: str, url: str) -> Path:
        target = output_dir / title
        identity = target / ".article.json"
        if target.exists():
            try:
                same_article = json.loads(identity.read_text(encoding="utf-8")).get("url") == url
            except (OSError, ValueError):
                same_article = False
            if not same_article:
                target = output_dir / f"{title}-{hashlib.sha256(url.encode()).hexdigest()[:12]}"
        target.mkdir(parents=True, exist_ok=True)
        (target / ".article.json").write_text(json.dumps({"url": url}, ensure_ascii=False), encoding="utf-8")
        return target

    def _download_worker(self, urls: list, output_dir: str, task_type: str, use_cookies: bool):
        try:
            task_names = {
                "images": "下载图片",
                "text": "下载文章",
                "pdf": "输出 PDF"
            }
            task_name = task_names.get(task_type, "下载")

            self.log(f"正在初始化{task_name}任务...")
            downloader = WechatDownloader()

            self.log("正在读取浏览器 Cookie..." if use_cookies else "已关闭 Cookie 读取，直接访问文章。")
            has_cookies = downloader.load_browser_cookies() if use_cookies else False
            if has_cookies:
                self.log("已读取 Chrome/Edge Cookie。")
            elif use_cookies:
                self.log("未能读取 Chrome/Edge Cookie，将继续尝试直接访问；必要时请先在浏览器中打开文章。")

            total = len(urls)
            success_count = 0
            failed_items = []

            for article_index, url in enumerate(urls, start=1):
                if self.closed:
                    return
                try:
                    self.log("")
                    self.log(f"===== [{article_index}/{total}] 开始{task_name} =====")
                    self.log(url)
                    self.log("正在抓取文章页面...")
                    html_text = downloader.fetch_article(url)
                    article = downloader.parse_article(url, html_text)

                    article_title = sanitize_filename(article["title"])
                    target_dir = self.article_directory(Path(output_dir), article_title, url)
                    images_dir = target_dir / "images"
                    target_dir.mkdir(parents=True, exist_ok=True)
                    if task_type == "images":
                        images_dir.mkdir(parents=True, exist_ok=True)

                    self.log(f"文章标题: {article['title']}")
                    self.log(f"公众号: {article['account_name'] or '未知'}")
                    self.log(f"发布时间: {article['publish_time'] or '未知'}")
                    self.log(f"发现图片数量: {len(article['image_items'])}")

                    if task_type == "images":
                        saved = self.download_article_images(downloader, url, article, images_dir)
                        if len(saved) != len(article["image_items"]):
                            raise DownloadError(f"图片未全部下载：{len(saved)}/{len(article['image_items'])}；已下载的图片已保留。")
                        self.log(f"图片已保存到: {images_dir}")
                    elif task_type == "text":
                        plain_text = self.build_plain_text(article)
                        text_path = target_dir / f"{article_title}.txt"
                        text_path.write_text(plain_text, encoding="utf-8")
                        self.log(f"已导出纯文字: {text_path.name}")
                    elif task_type == "pdf":
                        pdf_path = target_dir / f"{article_title}.pdf"
                        with tempfile.TemporaryDirectory(prefix="wechat_pdf_assets_") as assets_dir:
                            temp_article_dir = Path(assets_dir)
                            temp_images_dir = temp_article_dir / "images"
                            temp_images_dir.mkdir(parents=True, exist_ok=True)
                            resolved_to_local = self.download_article_images(downloader, url, article, temp_images_dir)
                            if len(resolved_to_local) != len(article["image_items"]):
                                raise DownloadError("部分图片下载失败，未输出不完整的 PDF，请重试。")
                            local_content_html = self.replace_html_image_sources(url, article["content_html"], resolved_to_local)
                            local_content_html = self.make_html_image_sources_absolute(local_content_html, temp_article_dir)
                            printable_html = self.build_pdf_html(article, local_content_html)
                            self.export_pdf_from_html(printable_html, pdf_path)
                        self.log(f"已导出 PDF: {pdf_path.name}")
                    else:
                        raise DownloadError(f"未知任务类型: {task_type}")

                    success_count += 1
                    self.log(f"当前文章处理完成，保存在: {target_dir}")
                except Exception as article_exc:
                    failed_items.append((url, str(article_exc)))
                    self.log(f"当前文章处理失败: {article_exc}")

            self.log("")
            self.log(f"===== 批量{task_name}结束 =====")
            self.log(f"成功: {success_count}/{total}")
            if failed_items:
                self.log(f"失败: {len(failed_items)}")
                for failed_url, reason in failed_items:
                    self.log(f"失败链接: {failed_url}")
                    self.log(f"失败原因: {reason}")

            summary_lines = [f"成功: {success_count}/{total}", f"保存目录: {Path(output_dir)}"]
            if failed_items:
                summary_lines.append(f"失败: {len(failed_items)}")

            summary = "\n".join(summary_lines)
            if failed_items:
                summary += "\n失败原因请查看下载日志。"
                if success_count:
                    self.post_ui(lambda: messagebox.showwarning("部分完成", summary))
                else:
                    self.post_ui(lambda: messagebox.showerror("下载失败", summary))
            else:
                self.post_ui(lambda: messagebox.showinfo("下载完成", summary))
        except Exception as exc:
            error_text = f"{exc}\n\n{traceback.format_exc()}"
            self.log("下载失败:")
            self.log(error_text)
            self.post_ui(lambda error=str(exc): messagebox.showerror("下载失败", error))
        finally:
            if "downloader" in locals():
                downloader.session.close()
            self.post_ui(lambda: self.set_downloading(False))


def main():
    if sys.argv[1:2] == ['--connection-guard']:
        from connection_guard import run
        raise SystemExit(run(*sys.argv[2:]))
    from desktop_ui import main as workspace_main
    workspace_main()


if __name__ == "__main__":
    main()
