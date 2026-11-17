# 公众号下载助手 2.0 · macOS

深绿侧栏与浅色文章区的新工作台。支持公众号文章库、链接下载、下载中心和设置，保留 TXT、图片及真实浏览器 PDF 导出，并加入 Markdown、离线 HTML、搜索筛选、多选下载、失败重试和任务续传。

## 使用

正式使用版安装在 `~/Applications/公众号下载助手.app`。项目 `dist/` 保留发布压缩包；旧版可执行备份已压缩，避免系统搜索出现多个应用。默认保存到桌面“公众号下载结果”，可在设置中更换。

1. 右上角点击“连接微信”，首次使用按系统提示确认本机连接证书。
2. 在电脑微信里打开目标公众号任意文章。识别后公众号出现在左侧。
3. 选中公众号，选择全部历史、最近 30 篇或日期范围，再点击“读取文章”。读取可暂停，未完成时可以继续。
4. 搜索、筛选并勾选文章，选择 TXT / Markdown / HTML / PDF，下载所选或全部筛选结果。
5. 下载中心提供逐篇状态、失败原因、暂停队列、继续未完成和打开保存目录。

“链接下载”可粘贴单条或多条公众号文章链接，也可以仅保存图片。PDF 导出需要本机 Google Chrome / Edge 等 Chromium 浏览器。

微信有时会直接使用缓存正文。本版会尝试从文章附带的认证请求恢复公众号识别；未识别时，文章窗口按 `⌘R` 刷新。侧栏“＋”提供指引和生成新链接的入口，不自动发送微信消息。

## 输出与数据

```text
公众号下载结果/
  公众号名称/
    文章标题-稳定标识/
      文章标题.txt
      文章标题.md
      文章标题.html
      文章标题.pdf
      images/
```

只生成所选格式；Markdown / HTML / PDF 会保存所需图片。图片下载不完整、正文为空或包含未支持的音视频时，明确标记失败，不把残缺内容计为成功。只含图片的文章可保存为 Markdown / HTML / PDF / 图片；与 HTML 等共同保存的 TXT 会说明查看图片。

配置及公共文章索引位于 `~/Library/Application Support/WechatDownloader/library.json`；连接组件数据位于同目录 `connection/`。微信临时会话保存在本机私有权限的组件会话文件中，用于后续接口访问，不写入公共文章库或界面日志。公开来源链接会剔除会话参数。不同于仅粘贴公开链接，历史读取需要有效微信会话；列表代表本次接口可见内容，不保证包含已删除、付费或受限内容。

连接组件使用本机端口 2232 / 2233，与原测试工具的 2132 / 2133 分开。如果原工具仍连接微信，先在原工具断开或退出，再连接新版。断开及正常退出会恢复原网络设置；独立本机连接断开守护在应用崩溃或被强制结束时尝试恢复本次拥有的代理设置，不覆盖其他工具后续修改；退出时会完成当前文章并保留其余任务，重开后可继续。

已有下载文件保留。相同来源、已完成且所需文件仍在的任务会跳过；修改保存位置仅影响新加入的任务。

## 来源与许可

本机连接和历史列表使用已实测的第三方 Go 引擎，并通过本项目的连接管理器接入。引擎来源、原始源码、完整版权及 Commons Clause + MIT 许可随项目保留，见 `THIRD_PARTY_NOTICES.md` 和 `vendor/wechat_engine/LICENSE`。相关组件禁止销售软件或以主要功能提供收费产品、服务，商业使用须取得原作者另行许可。本次版本用于本地使用。

## 开发与打包

Python 3.10+，含 Tk。使用项目 `.venv` 安装 `requirements.txt`。启动入口仍为 `app.py`，新工作台在 `desktop_ui.py`，文章库和队列在 `desktop_core.py`，微信连接在 `wechat_engine.py`。原 `App` 类与旧导出代码保留用于兼容和回归验证。

```bash
.venv/bin/python app.py
.venv/bin/python -m unittest discover -s tests -q
.venv/bin/python scripts/engine_integration.py
.venv/bin/python scripts/smoke_test.py
```

使用 Command Line Tools 的 Swift 编译证书确认辅助程序：

```bash
swiftc auth_helper/TrustCertificate.swift -o assets/trust_certificate -framework Security
```

`macOS.spec` 将连接引擎、辅助程序、CustomTkinter 资源及第三方许可一并打包。M 系列 macOS 应用使用本地临时签名，未进行 Apple 公证。Intel 和旧系统未验证。

## GitHub 源码仓库说明

此仓库只包含源码和必要的静态资源，不包含已安装 App、发布 ZIP、Python 虚拟环境、构建缓存、个人文章下载记录或二进制程序。

首次从源码构建需安装 Python 3.10+（含 Tk）、Go 1.21+、Xcode Command Line Tools，并联网安装 Python/Go 依赖。执行 `bash scripts/build_wechat_engine.sh` 将第三方 Go 引擎编译至 `vendor/wechat_engine/mp_article_batch_downloader`，再执行 `bash 打包macOS应用.command`。编译所得程序不纳入版本控制。

第三方 Go 引擎保留其原始源码及 LICENSE，授权限制见 THIRD_PARTY_NOTICES.md；本仓库为私有源码备份，不代表取得了额外的商业授权。
