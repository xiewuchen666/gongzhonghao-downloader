package officialaccount

import (
	"net/url"
	"testing"
)

func TestCaptureStatsAndComments(t *testing.T) {
	q := url.Values{"__biz": {"MzTest=="}, "mid": {"1001"}, "idx": {"1"}}
	extBody := []byte(`{"appmsgstat":{"read_num":12345,"old_like_num":88,"like_num":21,"share_num":15},"comment_count":2}`)
	if !CaptureAppmsgExtResponse(q, "", extBody) {
		t.Fatal("expected stats capture to succeed")
	}

	cq := url.Values{"__biz": {"MzTest=="}, "comment_id": {"999999"}}
	commentBody := []byte(`{
		"base_resp":{"ret":0},
		"elected_comment_total_cnt":2,
		"elected_comment":[
			{
				"content_id":101,
				"nick_name":"读者A",
				"content":"写得真好",
				"create_time":1700000000,
				"like_num":42,
				"is_top":1,
				"ip_wording":{"province_name":"浙江"},
				"reply_new":{"reply_list":[{"content":"谢谢支持","create_time":1700000100,"reply_like_num":7,"is_from":1}]}
			}
		]
	}`)
	if !CaptureCommentResponse(cq, commentBody) {
		t.Fatal("expected comment capture to succeed")
	}

	extras := GetCachedArticleExtras("MzTest==", "1001", "1", "999999")
	if extras.Stats == nil || extras.Stats.ReadNum != 12345 || extras.Stats.OldLikeNum != 88 || extras.Stats.LikeNum != 21 {
		t.Fatalf("unexpected stats: %+v", extras.Stats)
	}
	if extras.CommentTotal != 2 || len(extras.Comments) != 1 {
		t.Fatalf("unexpected comments: %+v", extras)
	}
	c := extras.Comments[0]
	if c.LikeNum != 42 || !c.IsTop || c.IPWording != "浙江" || len(c.Replies) != 1 || c.Replies[0].LikeNum != 7 {
		t.Fatalf("unexpected comment detail: %+v", c)
	}
}
