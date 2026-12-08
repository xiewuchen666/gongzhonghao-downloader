(() => {
  if (window.__mp_desktop_article_tools__ || WXU.config.officialServerDisabled) return;
  window.__mp_desktop_article_tools__ = true;

  function get_api_origin() {
    if (typeof APIServerProtocol !== "undefined" && typeof FakeAPIServerAddr !== "undefined") {
      return APIServerProtocol + "://" + FakeAPIServerAddr;
    }
    if (WXU && WXU.config && WXU.config.apiServerHostname) {
      var origin = `${WXU.config.apiServerProtocol}://${WXU.config.apiServerHostname}`;
      if (WXU.config.apiServerPort !== 80) {
        origin += `:${WXU.config.apiServerPort}`;
      }
      return origin;
    }
    return "http://127.0.0.1:2122";
  }
  function get_ws_origin() {
    if (typeof WSServerProtocol !== "undefined" && typeof FakeAPIServerAddr !== "undefined") {
      return WSServerProtocol + "://" + FakeAPIServerAddr;
    }
    var apiOrigin = get_api_origin();
    return apiOrigin.replace(/^http:/, "ws:").replace(/^https:/, "wss:");
  }
  async function submit_credential(acct) {
    if (!acct.biz || !acct.key) {
      return false;
    }
    WXU.emit(WXU.Events.OfficialAccountRefresh, acct);
    var origin = get_api_origin();
    var [err, res] = await WXU.request({
      method: "POST",
      url: `${origin}/api/mp/refresh?token=${
        WXU.config.officialServerRefreshToken ?? ""
      }`,
      body: acct,
    });
    if (err) {
      WXU.error({
        msg: err.message,
      });
      return false;
    }
    return true;
  }

  async function register_account(acct) {
    if (!acct || !acct.biz || !acct.key) {
      return false;
    }
    var fingerprint = [acct.biz, acct.uin || "", acct.key].join("|");
    if (window.__mp_article_registered_credential === fingerprint) {
      return true;
    }
    if (
      window.__mp_article_registering_credential === fingerprint &&
      window.__mp_article_register_promise
    ) {
      return window.__mp_article_register_promise;
    }
    window.__mp_article_registering_credential = fingerprint;
    window.__mp_article_register_promise = submit_credential(acct).then(function (ok) {
      if (ok) {
        window.__mp_article_registered_credential = fingerprint;
      }
      return ok;
    });
    try {
      return await window.__mp_article_register_promise;
    } finally {
      if (window.__mp_article_registering_credential === fingerprint) {
        window.__mp_article_registering_credential = "";
        window.__mp_article_register_promise = null;
      }
    }
  }

  async function handle_api_call(msg, socket) {
    var { id, key, data } = msg;
    function resp(body) {
      socket.send(
        JSON.stringify({
          id,
          data: body,
        }),
      );
    }
    if (key === "key:fetch_account_home") {
      var [error, res] = await fetchAccountHome(data);
      if (error) {
        resp({
          errCode: 1001,
          errMsg: error.message,
        });
        return;
      }
      resp({
        errCode: 0,
        data: res,
      });
      return;
    }
    resp({
      errCode: 1000,
      errMsg: "未匹配的key",
      payload: msg,
    });
  }
  function connect(acct) {
    return new Promise((resolve, reject) => {
      if (window.__mp_article_batch_ws_connected) {
        register_account(acct).finally(function () {
          resolve(true);
        });
        return;
      }
      const ws = new WebSocket(get_ws_origin() + "/ws/mp");
      let ping_timer = null;
      ws.onopen = () => {
        window.__mp_article_batch_ws_connected = true;
        WXU.log({
          msg: "ws/mp connected",
        });
        register_account(acct);
        var page_title = document.title || acct.nickname || "公众号页面";
        try {
          ws.send(
            JSON.stringify({
              type: "ping",
              data: page_title,
            }),
          );
        } catch (e) {
          // ...
        }
        ping_timer = setInterval(() => {
          console.log("[]ping");
          if (ws.readyState === 1) {
            try {
              ws.send(
                JSON.stringify({
                  type: "ping",
                  data: page_title,
                }),
              );
            } catch (e) {
              // ...
            }
          }
        }, 5 * 1000);
        resolve(true);
      };
      ws.onclose = () => {
        window.__mp_article_batch_ws_connected = false;
        console.log("ws/mp disconnected");
        if (ping_timer) {
          clearInterval(ping_timer);
          ping_timer = null;
        }
      };
      ws.onerror = (e) => {
        console.error("ws/mp error", e);
        reject(e);
      };
      ws.onmessage = (ev) => {
        const [err, msg] = WXU.parseJSON(ev.data);
        if (err) {
          return;
        }
        if (msg.type === "api_call") {
          handle_api_call(msg.data, ws);
        }
      };
    });
  }
  async function fetchAccountHome(params) {
    console.log("[]fetchAccountHome", params);
    return new Promise((resolve) => {
      window.location.href = params.refresh_uri;
      resolve([null, params.refresh_uri]);
    });
  }
  function build_article_credentials() {
    const params = new URLSearchParams(window.location.search);
    const biz = params.get("__biz") || window.biz || window.__biz || "";
    const mid = params.get("mid") || "";
    const idx = params.get("idx") || "";
    const sn = params.get("sn") || "";
    return {
      nickname: (() => {
        if (window.nickname) return window.nickname;
        if (window.cgiData?.nick_name) return window.cgiData.nick_name;
        if (window.cgiDataNew?.nick_name) return window.cgiDataNew.nick_name;
        return document.title || "";
      })(),
      avatar_url: (() => {
        if (window.headimg) return window.headimg;
        if (window.cgiData?.round_head_img) return window.cgiData.round_head_img;
        if (window.cgiData?.hd_head_img) return window.cgiData.hd_head_img;
        if (window.cgiDataNew?.round_head_img) return window.cgiDataNew.round_head_img;
        if (window.cgiDataNew?.hd_head_img) return window.cgiDataNew.hd_head_img;
        return "";
      })(),
      biz,
      uin: window.uin,
      key: window.key,
      refresh_uri: biz && mid && idx && sn ? `https://mp.weixin.qq.com/s?__biz=${biz}&mid=${mid}&idx=${idx}&sn=${sn}` : location.href,
      pass_ticket: window.pass_ticket,
      appmsg_token: window.appmsg_token,
      author_id:
        window.cgiData?.authorId ||
        window.cgiData?.author_id ||
        window.cgiDataNew?.authorId ||
        window.cgiDataNew?.author_id ||
        window.cgiDataNew?.user_name ||
        "",
      cookie: document.cookie || "",
      cookie_expiration: Math.floor(Date.now() / 1000) + 24 * 60 * 60,
    };
  }

  function current_article_url() {
    const url = new URL(location.href);
    if (url.origin !== "https://mp.weixin.qq.com") return "";
    const completeQuery = url.pathname === "/s" &&
      ["__biz", "mid", "sn"].every((key) => url.searchParams.has(key));
    if (!completeQuery && !/^\/s\/[A-Za-z0-9_-]+$/.test(url.pathname)) return "";

    const clean = new URL(url.pathname, url.origin);
    for (const key of ["__biz", "mid", "idx", "sn", "chksm"]) {
      if (url.searchParams.get(key)) clean.searchParams.set(key, url.searchParams.get(key));
    }
    return clean.href;
  }

  async function request_download(suffix, body) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 8000);
    try {
      const response = await fetch(get_api_origin() + "/api/desktop/web-download" + suffix, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...body, token: WXU.config.officialServerRefreshToken ?? "" }),
        signal: controller.signal,
        credentials: "omit",
        cache: "no-store",
      });
      if (!response.ok) throw new Error("无法连接下载助手");
      const result = await response.json();
      if (result.code !== 0) throw new Error(result.msg || "请求未完成");
      return result.data;
    } finally {
      clearTimeout(timeout);
    }
  }

  const download_messages = {
    done: "本篇下载完成",
    saved: "本篇已下载",
    active: "本篇已在下载中心",
    failed: "下载失败，请到下载中心查看",
    unconfigured: "请先在下载助手里选择保存格式",
    rejected: "无法加入下载中心，请检查下载助手",
  };

  async function download_current_article(button, label) {
    const url = current_article_url();
    if (!url || button.disabled) return;
    button.disabled = true;
    label.textContent = "正在提交";
    try {
      let task = await request_download("", { url });
      const id = task.id;
      while (task.status === "pending" || task.status === "queued") {
        if (current_article_url() !== url) return;
        if (task.status === "queued") label.textContent = "已加入队列";
        await new Promise((resolve) => setTimeout(resolve, 1500));
        task = await request_download("/status", { id });
      }
      if (current_article_url() !== url) return;
      const message = download_messages[task.status] || "请到下载中心查看";
      if (task.status === "done" || task.status === "saved") {
        WXU.toast(message);
      } else {
        weui.topTips(message);
      }
    } catch (error) {
      weui.topTips("请检查下载助手连接，或到下载中心查看");
    } finally {
      button.disabled = false;
      label.textContent = "下载";
    }
  }

  let connecting = false;
  function discover_article() {
    const url = current_article_url();
    if (!url || !document.body) return;
    const account = build_article_credentials();
    if (account.biz && account.key) {
      register_account(account);
      if (!connecting && !window.__mp_article_batch_ws_connected) {
        connecting = true;
        connect(account).catch(() => {}).finally(() => { connecting = false; });
      }
    }

    const bars = document.querySelectorAll(".interaction_bar");
    const picture = window.cgiDataNew?.page_type === 2;
    const bar = bars[picture ? 0 : bars.length - 1];
    if (!bar) return;
    if (bar.querySelector("#__mp_download_entry__")) return;

    const button = document.createElement("button");
    button.id = "__mp_download_entry__";
    button.type = "button";
    button.style.cssText = "display:inline-flex;align-items:center;justify-content:center;gap:4px;margin-left:12px;padding:0;border:0;background:none;color:inherit;font:inherit;cursor:pointer;white-space:nowrap";
    if (picture) button.style.flexDirection = "column";
    const icon = document.createElement("span");
    icon.innerHTML = DownloadIcon8;
    icon.style.fontSize = "21px";
    icon.setAttribute("aria-hidden", "true");
    const label = document.createElement("span");
    label.textContent = "下载";
    button.append(icon, label);
    button.addEventListener("click", () => download_current_article(button, label));
    bar.insertBefore(button, bar.lastElementChild);
  }

  let scheduled = false;
  function schedule_discovery() {
    if (scheduled) return;
    scheduled = true;
    requestAnimationFrame(() => {
      scheduled = false;
      discover_article();
    });
  }

  function start_discovery() {
    if (!current_article_url()) return;
    const root = document.body;
    if (!root) return;
    new MutationObserver(() => {
      if (!document.getElementById("__mp_download_entry__")) schedule_discovery();
    }).observe(root, { childList: true, subtree: true });
    schedule_discovery();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start_discovery, { once: true });
  } else {
    start_discovery();
  }
  window.addEventListener("pageshow", schedule_discovery);
  window.addEventListener("load", schedule_discovery, { once: true });
  setTimeout(schedule_discovery, 1500);
})();
