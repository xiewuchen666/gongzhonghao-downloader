package officialaccount

import (
	"encoding/json"
	"net/url"
	"strings"
	"sync"
	"time"
)

// ArticleStats 保存被动截获到的单篇文章互动数据（阅读、点赞、在看、留言数等）。
type ArticleStats struct {
	ReadNum      int   `json:"read_num"`
	OldLikeNum   int   `json:"old_like_num"`
	LikeNum      int   `json:"like_num"`
	ShareNum     int   `json:"share_num"`
	CollectNum   int   `json:"collect_num"`
	CommentCount int   `json:"comment_count"`
	UpdatedAt    int64 `json:"updated_at"`
}

// CommentReply 保存留言下的一条作者或用户回复。
type CommentReply struct {
	Content    string `json:"content"`
	CreateTime int64  `json:"create_time"`
	LikeNum    int    `json:"like_num"`
	IsFromAuthor bool `json:"is_from_author"`
	Nickname   string `json:"nick_name"`
}

// ArticleComment 保存单条精选留言（含点赞数、置顶、IP属地与回复列表）。
type ArticleComment struct {
	ContentID  string         `json:"content_id"`
	Nickname   string         `json:"nick_name"`
	Content    string         `json:"content"`
	CreateTime int64          `json:"create_time"`
	LikeNum    int            `json:"like_num"`
	IsTop      bool           `json:"is_top"`
	IPWording  string         `json:"ip_wording"`
	Replies    []CommentReply `json:"replies"`
}

type cachedComments struct {
	TotalCount int                        `json:"total_count"`
	UpdatedAt  int64                      `json:"updated_at"`
	ByID       map[string]ArticleComment  `json:"-"`
	Order      []string                   `json:"-"`
}

// ArticleExtrasResult 是本机接口 /api/desktop/article-extras 的返回载荷。
type ArticleExtrasResult struct {
	Stats        *ArticleStats    `json:"stats,omitempty"`
	Comments     []ArticleComment `json:"comments,omitempty"`
	CommentTotal int              `json:"comment_total"`
}

var (
	extrasMu       sync.RWMutex
	statsCache     = make(map[string]*ArticleStats)
	commentsCache  = make(map[string]*cachedComments)
)

func statsKey(biz, mid, idx string) string {
	biz = strings.TrimSpace(biz)
	mid = strings.TrimSpace(mid)
	idx = strings.TrimSpace(idx)
	if idx == "" {
		idx = "1"
	}
	if biz == "" || mid == "" {
		return ""
	}
	return biz + ":" + mid + ":" + idx
}

// rememberSessionFromRequest 在代理转发请求时被动补齐公众号会话的 token 与 Cookie。
func rememberSessionFromRequest(query url.Values, cookieHeader string) {
	biz := strings.TrimSpace(query.Get("__biz"))
	if biz == "" {
		return
	}
	authorID := strings.TrimSpace(query.Get("author_id"))
	appmsgToken := strings.TrimSpace(query.Get("appmsg_token"))
	passTicket := strings.TrimSpace(query.Get("pass_ticket"))
	uin := strings.TrimSpace(query.Get("uin"))
	key := strings.TrimSpace(query.Get("key"))
	cookie := strings.TrimSpace(cookieHeader)

	changed := false
	acct_mu.Lock()
	if acct := accounts[biz]; acct != nil {
		if authorID != "" && acct.AuthorId != authorID {
			acct.AuthorId = authorID
			changed = true
		}
		if appmsgToken != "" && acct.AppmsgToken != appmsgToken {
			acct.AppmsgToken = appmsgToken
			changed = true
		}
		if passTicket != "" && acct.PassTicket != passTicket {
			acct.PassTicket = passTicket
			changed = true
		}
		if uin != "" && acct.Uin != uin {
			acct.Uin = uin
			changed = true
		}
		if key != "" && acct.Key != key {
			acct.Key = key
			changed = true
		}
		// 仅保存含核心登录态 Cookie 的请求头，避免用无鉴权静态请求覆盖有效 Cookie。
		if cookie != "" && (strings.Contains(cookie, "wap_sid2=") || strings.Contains(cookie, "pass_ticket=")) && acct.Cookie != cookie {
			acct.Cookie = cookie
			changed = true
		}
	}
	acct_mu.Unlock()
	if changed {
		save_accounts()
	}
}

func extractArticleIDs(reqQuery url.Values, referer string) (biz, mid, idx string) {
	biz = strings.TrimSpace(reqQuery.Get("__biz"))
	mid = strings.TrimSpace(reqQuery.Get("mid"))
	if mid == "" {
		mid = strings.TrimSpace(reqQuery.Get("appmsgid"))
	}
	idx = strings.TrimSpace(reqQuery.Get("idx"))
	if idx == "" {
		idx = strings.TrimSpace(reqQuery.Get("itemidx"))
	}
	if referer != "" && (biz == "" || mid == "" || idx == "") {
		if parsed, err := url.Parse(referer); err == nil {
			rq := parsed.Query()
			if biz == "" {
				biz = strings.TrimSpace(rq.Get("__biz"))
			}
			if mid == "" {
				mid = strings.TrimSpace(rq.Get("mid"))
			}
			if idx == "" {
				idx = strings.TrimSpace(rq.Get("idx"))
			}
		}
	}
	if idx == "" {
		idx = "1"
	}
	return biz, mid, idx
}

// CaptureAppmsgExtResponse 解析并缓存 /mp/getappmsgext 响应中的阅读量与互动数据。
func CaptureAppmsgExtResponse(reqQuery url.Values, referer string, body []byte) bool {
	biz, mid, idx := extractArticleIDs(reqQuery, referer)
	key := statsKey(biz, mid, idx)
	if key == "" || len(body) == 0 {
		return false
	}
	var payload struct {
		AppmsgStat *struct {
			ReadNum     int `json:"read_num"`
			OldLikeNum  int `json:"old_like_num"`
			LikeNum     int `json:"like_num"`
			ShareNum    int `json:"share_num"`
			CollectNum  int `json:"collect_num"`
			RealReadNum int `json:"real_read_num"`
		} `json:"appmsgstat"`
		CommentCount int `json:"comment_count"`
	}
	if err := json.Unmarshal(body, &payload); err != nil || payload.AppmsgStat == nil {
		return false
	}
	readNum := payload.AppmsgStat.ReadNum
	if readNum == 0 && payload.AppmsgStat.RealReadNum > 0 {
		readNum = payload.AppmsgStat.RealReadNum
	}
	stats := &ArticleStats{
		ReadNum:      readNum,
		OldLikeNum:   payload.AppmsgStat.OldLikeNum,
		LikeNum:      payload.AppmsgStat.LikeNum,
		ShareNum:     payload.AppmsgStat.ShareNum,
		CollectNum:   payload.AppmsgStat.CollectNum,
		CommentCount: payload.CommentCount,
		UpdatedAt:    time.Now().Unix(),
	}
	extrasMu.Lock()
	statsCache[key] = stats
	extrasMu.Unlock()
	return true
}

// CaptureCommentResponse 解析并合并缓存 /mp/appmsg_comment 响应中的精选留言与点赞数。
func CaptureCommentResponse(reqQuery url.Values, body []byte) bool {
	commentID := strings.TrimSpace(reqQuery.Get("comment_id"))
	if commentID == "" || commentID == "0" || len(body) == 0 {
		return false
	}
	var payload struct {
		BaseResp struct {
			Ret int `json:"ret"`
		} `json:"base_resp"`
		TotalCount     int `json:"elected_comment_total_cnt"`
		ElectedComment []struct {
			ContentID  json.RawMessage `json:"content_id"`
			Nickname   string          `json:"nick_name"`
			Content    string          `json:"content"`
			CreateTime int64           `json:"create_time"`
			LikeNum    int             `json:"like_num"`
			IsTop      int             `json:"is_top"`
			IPWording  struct {
				ProvinceName string `json:"province_name"`
				CountryName  string `json:"country_name"`
			} `json:"ip_wording"`
			ReplyNew struct {
				ReplyList []struct {
					Content      string `json:"content"`
					CreateTime   int64  `json:"create_time"`
					ReplyLikeNum int    `json:"reply_like_num"`
					IsFrom       int    `json:"is_from"`
					Nickname     string `json:"nick_name"`
				} `json:"reply_list"`
			} `json:"reply_new"`
		} `json:"elected_comment"`
	}
	if err := json.Unmarshal(body, &payload); err != nil || payload.BaseResp.Ret != 0 {
		return false
	}
	extrasMu.Lock()
	defer extrasMu.Unlock()
	entry := commentsCache[commentID]
	if entry == nil {
		entry = &cachedComments{ByID: make(map[string]ArticleComment)}
		commentsCache[commentID] = entry
	}
	if payload.TotalCount > entry.TotalCount {
		entry.TotalCount = payload.TotalCount
	}
	entry.UpdatedAt = time.Now().Unix()
	for _, raw := range payload.ElectedComment {
		cid := strings.Trim(string(raw.ContentID), `" `)
		if cid == "" {
			cid = raw.Nickname + ":" + raw.Content
		}
		ip := strings.TrimSpace(raw.IPWording.ProvinceName)
		if ip == "" {
			ip = strings.TrimSpace(raw.IPWording.CountryName)
		}
		replies := make([]CommentReply, 0, len(raw.ReplyNew.ReplyList))
		for _, rep := range raw.ReplyNew.ReplyList {
			if strings.TrimSpace(rep.Content) == "" {
				continue
			}
			replies = append(replies, CommentReply{
				Content:      rep.Content,
				CreateTime:   rep.CreateTime,
				LikeNum:      rep.ReplyLikeNum,
				IsFromAuthor: rep.IsFrom == 1 || strings.TrimSpace(rep.Nickname) == "",
				Nickname:     rep.Nickname,
			})
		}
		if _, exists := entry.ByID[cid]; !exists {
			entry.Order = append(entry.Order, cid)
		}
		entry.ByID[cid] = ArticleComment{
			ContentID:  cid,
			Nickname:   raw.Nickname,
			Content:    raw.Content,
			CreateTime: raw.CreateTime,
			LikeNum:    raw.LikeNum,
			IsTop:      raw.IsTop != 0,
			IPWording:  ip,
			Replies:    replies,
		}
	}
	return true
}

// GetCachedArticleExtras 查询指定文章被动截获到的统计数据与评论列表。
func GetCachedArticleExtras(biz, mid, idx, commentID string) ArticleExtrasResult {
	extrasMu.RLock()
	defer extrasMu.RUnlock()
	var res ArticleExtrasResult
	if key := statsKey(biz, mid, idx); key != "" {
		if st := statsCache[key]; st != nil {
			copied := *st
			res.Stats = &copied
		}
	}
	if cid := strings.TrimSpace(commentID); cid != "" && cid != "0" {
		if entry := commentsCache[cid]; entry != nil {
			res.CommentTotal = entry.TotalCount
			comments := make([]ArticleComment, 0, len(entry.Order))
			for _, id := range entry.Order {
				comments = append(comments, entry.ByID[id])
			}
			res.Comments = comments
		}
	}
	return res
}
