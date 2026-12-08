package officialaccount

import (
	"encoding/json"
	"fmt"
	"net/url"
	"regexp"
	"strings"

	"mp_article_batch_downloader/internal/interceptor"
	"mp_article_batch_downloader/internal/interceptor/proxy"
)

var cspNonceReg = regexp.MustCompile(`'nonce-([^']+)'`)

func rememberAuthorID(biz, authorID string) {
	biz = strings.TrimSpace(biz)
	authorID = strings.TrimSpace(authorID)
	if biz == "" || authorID == "" {
		return
	}
	changed := false
	acct_mu.Lock()
	if acct := accounts[biz]; acct != nil && acct.AuthorId != authorID {
		acct.AuthorId = authorID
		accounts[biz] = acct
		changed = true
	}
	acct_mu.Unlock()
	if changed {
		save_accounts()
	}
}

func CreateOfficialAccountInterceptorPlugin(cfg *OfficialAccountConfig, files *interceptor.ChannelInjectedFiles) *proxy.Plugin {
	return &proxy.Plugin{
		Match: "qq.com",
		OnRequest: func(ctx proxy.Context) {
			request := ctx.Req()
			if request.URL.Hostname() != "mp.weixin.qq.com" {
				return
			}
			if !cfg.Disabled && isArticlePage(request.URL.Path) && request.Header != nil {
				// A conditional 304 has no document body to attach the download button to.
				request.Header.Del("If-None-Match")
				request.Header.Del("If-Modified-Since")
			}
			query, err := url.ParseQuery(request.URL.RawQuery)
			if err != nil {
				return
			}
			rememberSessionFromRequest(query, request.Header.Get("Cookie"))
		},
		OnResponse: func(ctx proxy.Context) {
			resp_content_type := strings.ToLower(ctx.GetResponseHeader("Content-Type"))
			hostname := ctx.Req().URL.Hostname()
			pathname := ctx.Req().URL.Path
			if !cfg.Disabled && hostname == "mp.weixin.qq.com" && (pathname == "/mp/getappmsgext" || pathname == "/mp/appmsg_comment") {
				if resp_body, err := ctx.GetResponseBody(); err == nil && len(resp_body) > 0 {
					if query, qerr := url.ParseQuery(ctx.Req().URL.RawQuery); qerr == nil {
						if pathname == "/mp/getappmsgext" {
							CaptureAppmsgExtResponse(query, ctx.Req().Header.Get("Referer"), resp_body)
						} else {
							CaptureCommentResponse(query, resp_body)
						}
					}
				}
				return
			}
			if !cfg.Disabled && hostname == "mp.weixin.qq.com" && strings.Contains(resp_content_type, "text/html") {
				fmt.Printf("[mp inject] %s %s\n", hostname, pathname)
				resp_body, err := ctx.GetResponseBody()
				if err != nil {
					return
				}
				variables := map[string]interface{}{}
				html := string(resp_body)
				csp := ctx.GetResponseHeader("Content-Security-Policy-Report-Only")
				script_attr := ""
				if match := cspNonceReg.FindStringSubmatch(csp); len(match) > 1 {
					script_attr = fmt.Sprintf(` nonce="%s" reportloaderror`, match[1])
				}
				inserted_scripts := ""
				if cfg.DebugShowError {
					/** 全局错误捕获并展示弹窗 */
					script_error := fmt.Sprintf(`<script%s>%s</script>`, script_attr, files.JSError)
					inserted_scripts += script_error
				}
				cfg_byte, _ := json.Marshal(cfg)
				script_config := fmt.Sprintf(`<script%s>var __wx_channels_config__ = %s</script>`, script_attr, string(cfg_byte))
				inserted_scripts += script_config
				variable_byte, _ := json.Marshal(variables)
				script_variable := fmt.Sprintf(`<script%s>var WXVariable = %s;</script>`, script_attr, string(variable_byte))
				inserted_scripts += script_variable
				inserted_scripts += fmt.Sprintf(`<script%s>%s</script>`, script_attr, files.JSMitt)
				inserted_scripts += fmt.Sprintf(`<script%s>%s</script>`, script_attr, files.JSTimelessReactive)
				inserted_scripts += fmt.Sprintf(`<script%s>%s</script>`, script_attr, files.JSTimelessUtils)
				inserted_scripts += fmt.Sprintf(`<script%s>%s</script>`, script_attr, files.JSTimelessUI)
				inserted_scripts += fmt.Sprintf(`<script%s>%s</script>`, script_attr, files.JSTimelessKit)
				inserted_scripts += fmt.Sprintf(`<script%s>%s</script>`, script_attr, files.JSTimelessHeadless)
				inserted_scripts += fmt.Sprintf(`<script%s>%s</script>`, script_attr, files.JSTimelessIcons)
				inserted_scripts += fmt.Sprintf(`<script%s>%s</script>`, script_attr, files.JSTimelessProviderWeb)
				inserted_scripts += fmt.Sprintf(`<script%s>%s</script>`, script_attr, files.JSFloatingUICore)
				inserted_scripts += fmt.Sprintf(`<script%s>%s</script>`, script_attr, files.JSFloatingUIDOM)
				inserted_scripts += fmt.Sprintf(`<style>%s</style>`, files.CSSWeui)
				inserted_scripts += fmt.Sprintf(`<script%s>%s</script>`, script_attr, files.JSWeui)
				inserted_scripts += fmt.Sprintf(`<script%s>%s</script>`, script_attr, files.JSWui)
				inserted_scripts += fmt.Sprintf(`<script%s>%s</script>`, script_attr, files.JSEventBus)
				inserted_scripts += fmt.Sprintf(`<script%s>%s</script>`, script_attr, files.JSUtils)
				inserted_scripts += fmt.Sprintf(`<script%s>%s</script>`, script_attr, files.JSComponents)
				inserted_scripts += fmt.Sprintf(`<script%s>%s</script>`, script_attr, files.JSDownloader)
				inserted_scripts += fmt.Sprintf(`<script%s>%s</script>`, script_attr, files.JSWechatOfficialAccount)
				if cfg.PagespyEnabled {
					/** 在线调试 */
					script_pagespy := fmt.Sprintf(`<script%s>%s</script>`, script_attr, files.JSPageSpy)
					script_pagespy2 := fmt.Sprintf(`<script%s>%s</script>`, script_attr, files.JSDebug)
					inserted_scripts += script_pagespy + script_pagespy2
				}
				injected := strings.Replace(html, "</body>", inserted_scripts+"</body>", 1)
				if injected != html && isArticlePage(pathname) {
					ctx.SetResponseHeader("Cache-Control", "private, no-store")
				}
				ctx.SetResponseBody(injected)
				return
			}
		},
	}
}

func isArticlePage(path string) bool {
	return path == "/s" || strings.HasPrefix(path, "/s/")
}
