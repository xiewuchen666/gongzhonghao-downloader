# 公众号下载助手 2.6 · macOS / Windows

深森绿侧栏 × 暖米白纸感浅色工作台，面向本地归档的微信公众号文章下载工具。同时支持 **macOS（Apple Silicon）** 与 **Windows**，提供公众号整号文章库、单条/批量链接下载、下载中心队列与断点续传，支持 **TXT / Markdown / 离线 HTML / 真实浏览器 PDF / 仅存图片** 导出，并支持采集**文章数据（阅读/点赞/在看/留言数）**与导出**精选留言（Markdown 与 Excel `.xlsx`）**。

## 2.6 版本主要特性

- **贴图/图片消息完整文案导出（2.6 新增）**：完整支持微信新版贴图/小绿书消息（`item_show_type = 8`）的配图与全文文案抓取，自动清理微信话题标签 HTML，TXT / Markdown / HTML / PDF 均可完整保存。
- **应用内检测与自动更新（2.6 新增）**：在「设置」中点击「检测更新」即可查询 GitHub Releases 最新版本、查看更新说明，并在应用内一键下载、自动替换安装包并重启（支持 macOS `.app` 与 Windows 免安装目录）。
- **GitHub Actions 双端自动构建（2.6 新增）**：推送 `v*` 标签后自动在云端构建并发布 macOS（ARM64 `.zip` / `.dmg`）与 Windows（x64 `.zip`）双端安装包。
- **纸感浅色视觉精修**：`ui_kit.py` 主题系统与 4x 超采样高清线性图标、莫兰迪色板公众号首字头像、悬浮轻提示 Toast、折叠日志抽屉与格式胶囊栏。
- **公众号文章库**：连接本机微信后自动识别公众号，支持全部历史、最近 30 篇或自定义日期范围读取，支持暂停/继续、关键词搜索、状态筛选、分页多选，以及移除公众号索引与会话（保留已下载文件）。
- **链接下载**：支持直接粘贴单条/多条公众号链接或带链接的微信聊天文本，自动提取并去重，支持全格式下载或仅保存配图。
- **文章数据与精选留言**：
  - 勾选「文章数据」后，阅读量、点赞、在看、转发、收藏、留言数会自动写入导出文章的作者/发布时间下方。
  - 勾选「下载精选留言」后，在同一文章目录生成独立的 `留言.md` 和/或 `留言.xlsx`（包含置顶、留言昵称、内容、点赞数、时间、IP 属地、作者回复及回复点赞数）。
  - 支持代理被动截获与会话主动拉取双通道获取，文章库与链接下载均可使用。
- **下载中心与异常保护**：独立本机守护进程在正常退出或异常中断时恢复系统网络代理设置；导出队列支持暂停/继续、失败重试与缺失文件检测。

## 安装与使用

### 直接下载安装包（推荐）

前往 GitHub **Releases** 页面下载对应平台安装包：

- **macOS（Apple Silicon / ARM64）**：
  - 下载 `.dmg`（打开后将 `公众号下载助手.app` 拖入「应用程序」）或下载 `.zip` 解压使用。
  - 应用采用本地临时签名、未经 Apple 公证；首次打开若被系统拦截，可右键点击应用选择「打开」，或在终端执行：
    ```bash
    xattr -cr /Applications/公众号下载助手.app
    ```
- **Windows（x64 免安装版）**：
  - 下载 Windows 压缩包后，**右键完整解压整个压缩包**（不要直接在压缩软件预览窗口中双击运行），进入解压出的 `公众号下载助手` 文件夹，双击 `公众号下载助手.exe` 即可使用。
  - 如需桌面图标，右键 `公众号下载助手.exe` →「发送到 → 桌面快捷方式」，不要把 `.exe` 单独移出目录。

### 快速上手

默认保存到桌面 `公众号下载结果`，可在「设置」中更换。

1. 点击右上角 **「连接微信」**，首次使用按系统提示确认本机连接证书（macOS 弹窗输入本机密码授权；Windows 在安全警告弹窗点击「是」即可，无需管理员权限）。
2. 在电脑微信中打开目标公众号任意文章，识别后公众号会自动出现在左侧栏。
3. 选中公众号，选择「全部历史」「最近 30 篇」或「自定义日期」，点击 **「读取文章」**（支持暂停与继续）。
4. 搜索、筛选并勾选文章，在底部栏选择导出格式（`TXT` / `Markdown` / `HTML` / `PDF`）及 **「附加项」**（文章数据 / 精选留言），点击下载即可。
5. 「下载中心」实时展示逐篇状态、失败原因、暂停/继续队列、一键重试失败与快速打开保存目录。

微信文章页识别成功后，底部「下载」按钮会使用桌面助手当前的链接下载设置，把本篇加入下载中心。选中的正文格式和附加内容全部保存成功后，文章页会显示完成提示。

> 微信有时会直接使用缓存正文。本版会尝试从文章附带的认证请求自动恢复公众号识别；若仍未出现，请在微信文章窗口按 `⌘R`（macOS）或 `F5`（Windows）刷新，或点击侧栏「＋」生成重载链接。PDF 导出依赖本机 Google Chrome / Microsoft Edge 等 Chromium 内核浏览器。

## 输出目录与本地数据

```text
公众号下载结果/
  公众号名称/                 # 从「文章库」整号下载时按公众号分组；「链接下载」直接平铺在保存目录下
    2026-12-12 1804 文章标题/
      封面.jpg
      文章标题.txt
      文章标题.md
      文章标题.html
      文章标题.pdf
      留言.md
      留言.xlsx
      配图/
```

- 仅生成所选格式；Markdown / HTML / PDF 会保存所需本地图片。
- 图片下载不完整、正文为空或包含暂未支持的音视频内容时，明确标记失败，不将残缺结果计为成功。仅含图片的文章可保存为 Markdown / HTML / PDF / 图片。
- 新建文章文件夹默认使用 `YYYY-MM-DD HHMM 文章标题`，时间按北京时间显示。只有日期时使用 `YYYY-MM-DD 文章标题`，查不到发布日期时使用文章标题。
- 补下其他格式或修复缺失文件时沿用已有文章文件夹。相同来源、已完成且所需文件完好的任务自动跳过。

配置文件与公共文章索引位于本机：
- **macOS**：`~/Library/Application Support/WechatDownloader/library.json`
- **Windows**：`%LOCALAPPDATA%\WechatDownloader\library.json`

连接组件数据位于同目录 `connection/`。微信临时会话仅保存在本机私有权限（`0600`）的会话文件中，不写入公共文章索引或界面日志，不上传云端。连接组件使用本机端口 `2232 / 2233`，断开连接、正常退出或异常崩溃时会自动恢复原始系统网络代理，不覆盖其他工具的后续修改。

## 从源码运行与打包

环境要求：**Python 3.10+**（macOS 需含 Tk）、**Go 1.21+**；macOS 另需 **Xcode Command Line Tools**（用于 `swiftc` 编译证书信任辅助程序）。

### macOS

```bash
# 1. 安装依赖（或双击 首次安装依赖.command）
bash 首次安装依赖.command
.venv/bin/python -m pip install -r requirements-build.txt

# 2. 编译第三方 Go 连接引擎与 Swift 证书辅助程序
bash scripts/build_wechat_engine.sh
bash scripts/build_connection_helper.sh

# 3. 源码启动与测试
.venv/bin/python app.py
.venv/bin/python -m unittest discover -s tests -q
(cd vendor/wechat_engine/source/mp_article_downloader_src && go test ./...)
.venv/bin/python scripts/engine_integration.py
.venv/bin/python scripts/smoke_test.py

# 4. 一键打包 dist/公众号下载助手.app（或双击 打包macOS应用.command）
bash 打包macOS应用.command
```

### Windows

```powershell
# 首次安装依赖与源码运行（或直接双击 首次安装依赖.bat / 启动工具.bat）
powershell -ExecutionPolicy Bypass -File scripts\build_wechat_engine.ps1
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
.\.venv\Scripts\python.exe scripts\engine_integration.py
.\.venv\Scripts\python.exe scripts\smoke_test.py
```

直接双击 `打包Windows应用.bat` 会自动安装构建依赖、编译 `mp_article_batch_downloader.exe`，并使用 `Windows.spec` 打包输出至 `dist\公众号下载助手\`。

## 仓库说明与第三方许可

本仓库仅包含源码与必要静态资源，不包含打包产物、虚拟环境、构建缓存、个人下载记录或编译生成的二进制程序。

本机连接与历史列表使用第三方 Go 引擎并通过本项目的连接管理器接入。引擎原始源码、完整版权及 Commons Clause + MIT 许可随项目保留，详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 与 [vendor/wechat_engine/LICENSE](vendor/wechat_engine/LICENSE)。相关组件禁止销售软件或以主要功能提供收费产品、服务，商业使用须取得原作者另行许可；本项目仅用于个人本地归档与学习。
