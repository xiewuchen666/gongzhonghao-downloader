package api

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/gin-gonic/gin"
)

func TestWebDownloadBridge(t *testing.T) {
	router := gin.New()
	registerWebDownloads(router, func(token string) bool { return token == "page-token" }, "desktop-token")
	const articleOrigin = "https://mp.weixin.qq.com"
	const requestBody = `{"token":"page-token","url":"https://mp.weixin.qq.com/s?mid=123&__biz=test&sn=a&key=secret"}`

	post := func(path, body, origin, token string) (int, json.RawMessage) {
		t.Helper()
		req := httptest.NewRequest(http.MethodPost, "/api/desktop/web-download"+path, strings.NewReader(body))
		req.Header.Set("Content-Type", "application/json")
		req.Header.Set("Origin", origin)
		req.Header.Set("X-Desktop-Download-Token", token)
		response := httptest.NewRecorder()
		router.ServeHTTP(response, req)
		var payload struct {
			Code int
			Data json.RawMessage
		}
		if err := json.Unmarshal(response.Body.Bytes(), &payload); err != nil {
			t.Fatal(err)
		}
		return payload.Code, payload.Data
	}

	if code, _ := post("", requestBody, "https://example.com", ""); code != 403 {
		t.Fatalf("unexpected origin accepted: %d", code)
	}
	code, receipt := post("", requestBody, articleOrigin, "")
	var job webDownloadRequest
	if code != 0 || json.Unmarshal(receipt, &job) != nil || job.ID == "" || job.Status != "pending" {
		t.Fatalf("unexpected receipt: %d %s", code, receipt)
	}
	if _, duplicate := post("", requestBody, articleOrigin, ""); string(duplicate) != string(receipt) {
		t.Fatalf("duplicated request: %s != %s", duplicate, receipt)
	}
	if code, _ := post("/sync", "{}", articleOrigin, "desktop-token"); code != 403 {
		t.Fatalf("page can claim desktop jobs: %d", code)
	}
	code, queue := post("/sync", "{}", "", "desktop-token")
	var pending []webDownloadRequest
	if code != 0 || json.Unmarshal(queue, &pending) != nil || len(pending) != 1 ||
		pending[0].URL != "https://mp.weixin.qq.com/s?__biz=test&mid=123&sn=a" {
		t.Fatalf("unexpected queued article: %d %s", code, queue)
	}
	for _, status := range []string{"queued", "done", "failed"} {
		post("/sync", `{"`+job.ID+`":"`+status+`"}`, "", "desktop-token")
		_, data := post("/status", `{"token":"page-token","id":"`+job.ID+`"}`, articleOrigin, "")
		expected := status
		if status == "failed" {
			expected = "done" // An acknowledged completion is final.
		}
		if string(data) != `{"status":"`+expected+`"}` {
			t.Fatalf("unexpected job status %s", data)
		}
	}
}

func TestWebDownloadAcceptsOnlyArticleURLs(t *testing.T) {
	for _, raw := range []string{
		"https://attacker.example/s/link",
		"https://mp.weixin.qq.com:8000/s/link",
		"https://user@mp.weixin.qq.com/s/link",
		"https://mp.weixin.qq.com/s",
		"https://mp.weixin.qq.com/mp/profile_ext?__biz=test",
	} {
		if got := webArticleURL(raw); got != "" {
			t.Errorf("non-article URL accepted: %s", got)
		}
	}
	if got := webArticleURL("https://mp.weixin.qq.com/s/abc_X-1?from=chat#rd"); got != "https://mp.weixin.qq.com/s/abc_X-1" {
		t.Errorf("unexpected short article URL: %s", got)
	}
}
