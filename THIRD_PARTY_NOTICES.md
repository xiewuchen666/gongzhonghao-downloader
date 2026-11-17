# 第三方组件

本软件的微信本机连接和历史列表接口使用 `dingaiminGIT/wechat-article-batch-downloader` v1.0.3（提交 b723c35）的 Go 后端组件，基于 `ltaoo/wx_channels_download`，作者及来源：https://github.com/dingaiminGIT/wechat-article-batch-downloader 。

原始后端源码随项目保留于 `vendor/wechat_engine/source/mp_article_downloader_src`，二进制源于该项目官方 v1.0.3 Apple Silicon 安装包。原版权和 Commons Clause + MIT 许可完整保留于 `vendor/wechat_engine/LICENSE`。该组件禁止销售软件或以其主要功能提供收费产品、服务；相关商业使用需要取得原作者的另行许可。

新版文章管理、导出队列、缓存识别补偿、连接管理及 Python 桌面界面在本项目中实现。
