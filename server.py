#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
IPA资源助手 · 动态抓取代理服务（零第三方依赖）

解决手机端 H5 的 CORS 限制：浏览器无法直连各 AList 站点 API，
由本服务在服务端聚合抓取，手机端只需同源访问 /api/*。

接口：
  GET  /                  -> index.html（同源托管）
  GET  /api/status        -> 当前缓存状态、上次刷新时间、是否刷新中
  GET  /api/data          -> 完整数据（站点 + 密码 + 本月更新文件）
  GET  /api/password      -> 实时抓取全部站点密码（轻量，每次调用实时抓）
  GET  /api/password?site=xxx -> 单站实时密码
  POST /api/refresh       -> 触发后台刷新文件列表
  GET  /health            -> 健康检查

用法：
  python server.py --port 8765
手机访问：http://<本机局域网IP>:8765/
"""
import os, sys, json, re, time, subprocess, threading, urllib.parse, argparse
from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(BASE, "data.json")
INDEX_FILE = os.path.join(BASE, "index.html")
UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15"

# ---- 站点元数据（顺序 = 应用内顺序）----
SITES = [
    "gfm.zgios.cn", "alist.aifengzhushou.cn", "pan.yeziku.cn", "ios.lewsky.top",
    "pan.qlam.cc", "pan.iossq.top", "wp.iosqh.top", "pan.iosi.vip",
    "alist.jiejingfan.vip", "alist.5-6.vip", "share.nyxz166.com",
]
NAMES = {
    "gfm.zgios.cn": "宅哥技术网盘", "alist.aifengzhushou.cn": "爱锋助手ios网盘",
    "pan.yeziku.cn": "叶子库网盘", "ios.lewsky.top": "乐玩iOS资源站",
    "pan.qlam.cc": "清烟资源库", "pan.iossq.top": "IOS神器",
    "wp.iosqh.top": "情海网盘", "pan.iosi.vip": "平凡网盘",
    "alist.jiejingfan.vip": "晴天网盘", "alist.5-6.vip": "小胡爱折腾工具箱",
    "share.nyxz166.com": "An南拥夏栀",
}
FIXED_PW = {
    "alist.aifengzhushou.cn": ("9999", "前端硬编码 / 固定"),
    "pan.yeziku.cn": ("79326", "前端硬编码 / 固定"),
    "ios.lewsky.top": ("9188", "前端硬编码 / 会不定时更新"),
    "pan.iossq.top": ("1017", "前端硬编码 / 固定"),
    "alist.jiejingfan.vip": ("0000", "前端硬编码 / 固定"),
}
NO_PW = {
    "wp.iosqh.top": (None, "会员专区为后端目录密码 / 根目录公开"),
    "pan.iosi.vip": (None, "未发现密码门 / 直接访问"),
    "share.nyxz166.com": (None, "未发现密码门 / 直接访问"),
}

# ---- 刷新策略 ----
WINDOW_DAYS = 90          # 软件更新：最近 90 天新增
PERIOD_LABEL = "最近90天新增"

def since_date():
    """最近 WINDOW_DAYS 天的起始日期（含），YYYY-MM-DD"""
    return (datetime.now() - timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%d")

# ---- 全局缓存 ----
STATE = {
    "data": None,
    "refreshed_at": None,
    "refreshing": False,
    "refreshing_passwords": False,
    "last_error": None,
    "month": datetime.now().strftime("%Y-%m"),  # 兼容旧字段
    "since": since_date(),
}
STATE_LOCK = threading.Lock()


def curl(url, method="GET", body=None, headers=None, timeout=14):
    """用 curl 子进程请求，返回 (stdout str, ok bool)。规避 urllib SSL 卡死。"""
    cmd = ["curl", "-s", "-k", "--max-time", str(timeout), "-X", method, url]
    for k, v in (headers or {}).items():
        cmd += ["-H", f"{k}: {v}"]
    if body is not None:
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False)
        cmd += ["--data-binary", body]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout + 3)
        out = (p.stdout or b"").decode("utf-8", errors="replace")
        return out, True
    except Exception as e:
        return "", False


def curl_json(url, method="GET", body=None, headers=None, timeout=14):
    out, ok = curl(url, method, body, headers, timeout)
    if not ok:
        return None
    try:
        return json.loads(out)
    except Exception:
        return None


# ---------------- 密码抓取 ----------------
def pw_gfm():
    # 后台登录需要保持 cookie：用 curl -c/-b 共享 cookie jar
    cookie = os.path.join(BASE, ".gfm_cookie")
    cmd_login = ["curl", "-s", "-k", "--max-time", "16", "-c", cookie, "-b", cookie, "-X", "POST",
                 "https://xinsu.pgbug.com/backend/admin.php",
                 "-H", "Content-Type: application/x-www-form-urlencoded",
                 "-H", "User-Agent: " + UA, "--data-binary", "login_key=hanjiajia520"]
    cmd_get = ["curl", "-s", "-k", "--max-time", "16", "-c", cookie, "-b", cookie,
               "https://xinsu.pgbug.com/backend/admin.php", "-H", "User-Agent: " + UA]
    try:
        subprocess.run(cmd_login, capture_output=True, timeout=20)
        p = subprocess.run(cmd_get, capture_output=True, timeout=20)
        page = (p.stdout or b"").decode("utf-8", errors="replace")
        m = re.search(r'id="curPwd"[^>]*>\s*([^<\s]+)\s*<', page)
        return m.group(1) if m else None
    except Exception:
        return None


def pw_from_home(site, pattern):
    html, ok = curl(f"https://{site}/", "GET", None, {"User-Agent": UA}, 16)
    if not ok:
        return None
    m = re.search(pattern, html or "")
    return m.group(1) if m else None


def pw_qlam():
    html, ok = curl("https://pan.qlam.cc/", "GET", None, {"User-Agent": UA}, 16)
    if not ok:
        return None
    m = re.search(r'const\s+API_URL\s*=\s*["\']([^"\']+)["\']', html or "")
    if not m:
        return None
    d = curl_json(m.group(1) + "?t=" + str(int(time.time() * 1000)), "GET", None,
                  {"User-Agent": UA, "Referer": "https://pan.qlam.cc/"}, 16)
    return d.get("password") if isinstance(d, dict) else None


def pw_56():
    html, ok = curl("https://alist.5-6.vip/", "GET", None, {"User-Agent": UA}, 16)
    if not ok:
        return None
    m = re.search(r'var PWD_URL="([^"]+)"', html or "")
    url = ("https://alist.5-6.vip" + m.group(1)) if m and m.group(1).startswith("/") else (m.group(1) if m else None)
    if not url:
        return None
    d = curl_json(url + "&t=" + str(int(time.time() * 1000)), "GET", None, {"User-Agent": UA}, 16)
    return d.get("password") if isinstance(d, dict) else None


def fetch_one_password(site):
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if site in FIXED_PW:
        return {"site": site, "password": FIXED_PW[site][0], "note": FIXED_PW[site][1], "at": now}
    if site in NO_PW:
        return {"site": site, "password": NO_PW[site][0], "note": NO_PW[site][1], "at": now}
    val, note = None, ""
    try:
        if site == "gfm.zgios.cn":
            val, note = pw_gfm(), "服务端周期生成 / 约每3天轮换"
        elif site == "pan.qlam.cc":
            val, note = pw_qlam(), "后端接口 / 每日轮换"
        elif site == "alist.5-6.vip":
            val, note = pw_56(), "密码接口 / 每日轮换"
    except Exception as e:
        note = f"抓取异常: {type(e).__name__}"
    if val is None:
        note += " / 本次抓取失败，显示上次缓存值"
    return {"site": site, "password": val, "note": note.strip(" /"), "at": now}


def fetch_all_passwords():
    from concurrent.futures import ThreadPoolExecutor, as_completed
    out = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(fetch_one_password, s): s for s in SITES}
        for f in as_completed(futs):
            r = f.result()
            out[r["site"]] = r
    return [out[s] for s in SITES]


# ---------------- 文件列举 ----------------
def api_list(site, path, since, timeout=10):
    body = {"path": path, "password": "", "page": 1, "per_page": 0, "refresh": False}
    return curl_json(f"https://{site}/api/fs/list", "POST", body,
                     {"Content-Type": "application/json", "User-Agent": UA}, timeout)


def crawl_site(site, since="", max_dirs=900, depth_cap=4, workers=10):
    """抓取 site 最近 90 天新增文件。since 为起始日期 YYYY-MM-DD（含）。"""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    since = since or STATE.get("since") or since_date()
    seen, items, errs = set(), [], []
    frontier = [("/", 0)]
    lock = threading.Lock()

    def work(path, d):
        return path, d, api_list(site, path, since)

    while frontier and len(seen) < max_dirs:
        batch, frontier = frontier[:workers], frontier[workers:]
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for f in as_completed([ex.submit(work, p, d) for p, d in batch]):
                path, d, j = f.result()
                with lock:
                    if path in seen:
                        continue
                    seen.add(path)
                    if not isinstance(j, dict) or j.get("code") != 200:
                        errs.append(f"{path}:{j.get('code') if isinstance(j, dict) else 'err'}")
                        continue
                    for x in (j.get("data") or {}).get("content") or []:
                        nm = x.get("name") or ""
                        full = path.rstrip("/") + "/" + nm
                        mod = (x.get("modified") or "")[:10]
                        if x.get("is_dir"):
                            if d < depth_cap:
                                frontier.append((full, d + 1))
                        elif mod >= since:
                            items.append({
                                "name": nm, "date": mod, "path": full,
                                "url": f"https://{site}/d/" + urllib.parse.quote(full),
                                "size": x.get("size"),
                            })
    items.sort(key=lambda z: (z["date"], z["name"]), reverse=True)
    return items, len(seen), errs[:5]


def _merge_password_map(sites, pwmap):
    """把最新密码合并进站点列表（密码每日刷新，独立通道也复用）。"""
    for site_obj in sites:
        p = pwmap.get(site_obj["site"], {})
        if p.get("password") is not None:
            site_obj["password"] = p.get("password")
        site_obj["password_note"] = p.get("note", site_obj.get("password_note", ""))
    return sites


def refresh_passwords_only():
    """仅刷新网盘密码：读现有 data.json，更新密码字段，写回。"""
    with STATE_LOCK:
        if STATE["refreshing_passwords"]:
            return False
        STATE["refreshing_passwords"] = True
    try:
        pwmap = {p["site"]: p for p in fetch_all_passwords()}
        with open(DATA_FILE, encoding="utf-8") as fp:
            data = json.load(fp)
        data["sites"] = _merge_password_map(data.get("sites", []), pwmap)
        data["password_updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(DATA_FILE, "w", encoding="utf-8") as fp:
            json.dump(data, fp, ensure_ascii=False, indent=2)
        with STATE_LOCK:
            STATE["data"] = data
            STATE["last_error"] = None
        print(f"[{data['password_updated_at']}] passwords refreshed", flush=True)
        return True
    except Exception as e:
        with STATE_LOCK:
            STATE["last_error"] = f"{type(e).__name__}: {e}"
        print("password refresh error:", e, flush=True)
        return False
    finally:
        with STATE_LOCK:
            STATE["refreshing_passwords"] = False


def do_refresh(kind="all"):
    """后台刷新。kind=items 只刷软件列表；password 只刷密码；all 全部。"""
    if kind == "password":
        return refresh_passwords_only()
    with STATE_LOCK:
        if STATE["refreshing"]:
            return False
        STATE["refreshing"] = True
    try:
        since = since_date()
        STATE["since"] = since
        pwmap = {p["site"]: p for p in fetch_all_passwords()}
        sites = []
        from concurrent.futures import ThreadPoolExecutor, as_completed
        with ThreadPoolExecutor(max_workers=4) as ex:
            futs = {ex.submit(crawl_site, s, since): s for s in SITES}
            for f in as_completed(futs):
                s = futs[f]
                items, ndirs, errs = f.result()
                p = pwmap.get(s, {})
                sites.append({
                    "site": s, "name": NAMES[s], "homepage": f"https://{s}/",
                    "password": p.get("password"), "password_note": p.get("note", ""),
                    "count": len(items), "items": items,
                    "errors": errs, "dirs_scanned": ndirs,
                })
        sites.sort(key=lambda x: SITES.index(x["site"]) if x["site"] in SITES else 99)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        data = {
            "updated_at": now,
            "password_updated_at": now,
            "month": datetime.now().strftime("%Y-%m"),  # 兼容字段
            "window_days": WINDOW_DAYS,
            "since": since,
            "period_label": PERIOD_LABEL,
            "sites": sites,
        }
        with open(DATA_FILE, "w", encoding="utf-8") as fp:
            json.dump(data, fp, ensure_ascii=False, indent=2)
        with STATE_LOCK:
            STATE["data"] = data
            STATE["refreshed_at"] = now
            STATE["last_error"] = None
        print(f"[{now}] refreshed: {sum(x['count'] for x in sites)} items since {since}", flush=True)
        return True
    except Exception as e:
        with STATE_LOCK:
            STATE["last_error"] = f"{type(e).__name__}: {e}"
        print("refresh error:", e, flush=True)
        return False
    finally:
        with STATE_LOCK:
            STATE["refreshing"] = False


def load_cached():
    try:
        with open(DATA_FILE, encoding="utf-8") as fp:
            STATE["data"] = json.load(fp)
            STATE["refreshed_at"] = STATE["data"].get("updated_at")
            STATE["month"] = STATE["data"].get("month", STATE["month"])
            STATE["since"] = STATE["data"].get("since", STATE["since"])
    except Exception:
        pass


# ---------------- HTTP 服务 ----------------
class Handler(BaseHTTPRequestHandler):
    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path, content_type):
        try:
            with open(path, "rb") as fp:
                body = fp.read()
        except Exception:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        path = u.path
        qs = urllib.parse.parse_qs(u.query)
        if path in ("/", "/index.html"):
            self._file(INDEX_FILE, "text/html; charset=utf-8")
        elif path == "/health":
            self._json({"ok": True, "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
        elif path == "/api/status":
            with STATE_LOCK:
                self._json({
                    "refreshed_at": STATE["refreshed_at"],
                    "refreshing": STATE["refreshing"],
                    "refreshing_passwords": STATE["refreshing_passwords"],
                    "month": STATE["month"],
                    "since": STATE["since"],
                    "window_days": WINDOW_DAYS,
                    "last_error": STATE["last_error"],
                    "has_data": STATE["data"] is not None,
                })
        elif path == "/api/data":
            with STATE_LOCK:
                data = STATE["data"]
                refreshing = STATE["refreshing"]
            if data is None:
                self._json({"error": "no data yet", "refreshing": refreshing}, 503)
            else:
                # 附带刷新状态，前端可提示
                out = dict(data)
                out["refreshing"] = refreshing
                self._json(out)
        elif path == "/api/password":
            site = (qs.get("site") or [None])[0]
            try:
                if site and site in SITES:
                    self._json(fetch_one_password(site))
                else:
                    self._json({"passwords": fetch_all_passwords()})
            except Exception as e:
                self._json({"error": str(e)}, 500)
        else:
            self.send_error(404)

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(u.query)
        if u.path == "/api/refresh":
            kind = (qs.get("kind") or ["all"])[0]
            if kind not in ("all", "items", "password"):
                kind = "all"
            started = False
            with STATE_LOCK:
                busy = STATE["refreshing"] if kind != "password" else STATE["refreshing_passwords"]
                if not busy:
                    threading.Thread(target=do_refresh, args=(kind,), daemon=True).start()
                    started = True
            self._json({"started": started, "kind": kind})
        else:
            self.send_error(404)

    def log_message(self, fmt, *args):
        # 精简日志
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--no-auto-refresh", action="store_true")
    args = ap.parse_args()

    load_cached()
    print(f"IPA资源助手服务启动: http://{args.host}:{args.port}/", flush=True)
    if STATE["data"]:
        print(f"已加载缓存: {STATE['refreshed_at']} month={STATE['month']}", flush=True)
    else:
        print("无缓存，首次启动将抓取（约数分钟）", flush=True)

    # 启动时异步刷新
    if not args.no_auto_refresh:
        threading.Thread(target=do_refresh, daemon=True).start()
    # 定时刷新（每 20 分钟）
    def loop():
        while True:
            time.sleep(20 * 60)
            do_refresh()
    threading.Thread(target=loop, daemon=True).start()

    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("stopped", flush=True)


if __name__ == "__main__":
    main()
