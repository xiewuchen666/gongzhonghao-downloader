package api

import (
	"crypto/rand"
	"crypto/subtle"
	"encoding/hex"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"sort"
	"sync"
	"time"

	"github.com/gin-gonic/gin"
	result "mp_article_batch_downloader/internal/util"
)

var shortArticlePath = regexp.MustCompile(`^/s/[A-Za-z0-9_-]+$`)

func webArticleURL(raw string) string {
	u, err := url.Parse(raw)
	if err != nil || u.Scheme != "https" || u.Host != "mp.weixin.qq.com" || u.User != nil {
		return ""
	}
	query := u.Query()
	if !shortArticlePath.MatchString(u.Path) {
		if u.Path != "/s" || query.Get("__biz") == "" || query.Get("mid") == "" || query.Get("sn") == "" {
			return ""
		}
	}
	public := url.Values{}
	for _, name := range []string{"__biz", "mid", "idx", "sn", "chksm"} {
		if value := query.Get(name); value != "" {
			public.Set(name, value)
		}
	}
	return (&url.URL{Scheme: "https", Host: u.Host, Path: u.Path, RawQuery: public.Encode()}).String()
}

type webDownloadRequest struct {
	ID        string    `json:"id"`
	URL       string    `json:"url"`
	Status    string    `json:"status"`
	UpdatedAt time.Time `json:"-"`
}

func (c *APIClient) setupWebDownloads() {
	if token := os.Getenv("MP_ARCHIVE_WEB_DOWNLOAD_TOKEN"); token != "" {
		registerWebDownloads(c.engine, c.official.ValidateToken, token)
	}
}

func registerWebDownloads(router *gin.Engine, validatePageToken func(string) bool, desktopToken string) {
	var mu sync.Mutex
	requests := make(map[string]webDownloadRequest)
	validPage := func(ctx *gin.Context, token string) bool {
		return ctx.GetHeader("Origin") == "https://mp.weixin.qq.com" && token != "" && validatePageToken(token)
	}

	router.POST("/api/desktop/web-download", func(ctx *gin.Context) {
		var body struct{ Token, URL string }
		ctx.Request.Body = http.MaxBytesReader(ctx.Writer, ctx.Request.Body, 4096)
		if ctx.ShouldBindJSON(&body) != nil || !validPage(ctx, body.Token) {
			result.Err(ctx, 403, "下载助手连接已失效")
			return
		}
		articleURL := webArticleURL(body.URL)
		if articleURL == "" {
			result.Err(ctx, 400, "未识别到公众号文章链接")
			return
		}
		mu.Lock()
		defer mu.Unlock()
		now := time.Now()
		for id, request := range requests {
			if now.Sub(request.UpdatedAt) > 30*time.Minute {
				delete(requests, id)
				continue
			}
			if request.URL == articleURL && (request.Status == "pending" || request.Status == "queued") {
				result.Ok(ctx, gin.H{"id": id, "status": request.Status})
				return
			}
		}
		if len(requests) >= 128 {
			result.Err(ctx, 429, "下载请求过多，请稍后重试")
			return
		}
		var random [16]byte
		if _, err := rand.Read(random[:]); err != nil {
			result.Err(ctx, 500, "无法创建下载请求")
			return
		}
		id := hex.EncodeToString(random[:])
		requests[id] = webDownloadRequest{ID: id, URL: articleURL, Status: "pending", UpdatedAt: now}
		result.Ok(ctx, gin.H{"id": id, "status": "pending"})
	})

	router.POST("/api/desktop/web-download/status", func(ctx *gin.Context) {
		var body struct{ Token, ID string }
		ctx.Request.Body = http.MaxBytesReader(ctx.Writer, ctx.Request.Body, 1024)
		if ctx.ShouldBindJSON(&body) != nil || !validPage(ctx, body.Token) {
			result.Err(ctx, 403, "下载助手连接已失效")
			return
		}
		mu.Lock()
		request, ok := requests[body.ID]
		mu.Unlock()
		if !ok {
			result.Err(ctx, 404, "下载请求已失效，请到下载中心查看")
			return
		}
		result.Ok(ctx, gin.H{"status": request.Status})
	})

	router.POST("/api/desktop/web-download/sync", func(ctx *gin.Context) {
		if ctx.GetHeader("Origin") != "" ||
			subtle.ConstantTimeCompare([]byte(ctx.GetHeader("X-Desktop-Download-Token")), []byte(desktopToken)) != 1 {
			result.Err(ctx, 403, "仅供本机下载助手使用")
			return
		}
		var statuses map[string]string
		ctx.Request.Body = http.MaxBytesReader(ctx.Writer, ctx.Request.Body, 16384)
		if ctx.ShouldBindJSON(&statuses) != nil {
			result.Err(ctx, 400, "下载状态无效")
			return
		}
		mu.Lock()
		pending := make([]webDownloadRequest, 0)
		for id, request := range requests {
			if request.Status != "pending" && request.Status != "queued" {
				continue
			}
			switch statuses[id] {
			case "queued", "done", "failed", "saved", "active", "unconfigured", "rejected":
				request.Status = statuses[id]
				request.UpdatedAt = time.Now()
				requests[id] = request
			}
			if request.Status == "pending" {
				pending = append(pending, request)
			}
		}
		mu.Unlock()
		sort.Slice(pending, func(i, j int) bool { return pending[i].UpdatedAt.Before(pending[j].UpdatedAt) })
		result.Ok(ctx, pending)
	})
}
