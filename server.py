#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
IPA资源助手 · 动态抓取代理服务（零第三方依赖）

策略：最近 5 日新增 app + 全目录树抓取（密码目录跳过）+ 密码每日刷新。
下载：不写死 /d/ 直链（部分站返回 JSON 报错），改为点击时实时取 /api/fs/get 的 raw_url。

接口：
  GET  /                        -> index.html
  GET  /api/status              -> 状态
  GET  /api/data                -> 完整数据（站点 + 5日新增 + 目录树 + 抓取报告）
  GET  /api/cloud-status        -> 云端快照元信息（updated_at / 大小 / 校验值）
  GET  /api/password[?site=]    -> 实时密码
  GET  /api/download-url?site=&path= -> 实时下载直链（raw_url，15分钟有效）
  GET  /api/refresh?kind=       -> 内部刷新（UI 不再暴露手动刷新）
  GET  /health
"""
import os, sys, json, re, time, subprocess, threading, urllib.parse, urllib.request, ssl, argparse
from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

_CTX = ssl._create_unverified_context()

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(BASE, "data.json")
INDEX_FILE = os.path.join(BASE, "index.html")
UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15"

SITES = [
    "gfm.zgios.cn", "alist.aifengzhushou.cn", "pan.yeziku.cn", "ios.lewsky.top",
    "pan.qlam.cc", "wp.iosqh.top", "pan.iosi.vip",
    "alist.jiejingfan.vip", "alist.5-6.vip", "share.nyxz166.com",
    # 截图清单（已存在的域名不重复添加）
    "pan.iosku.top", "pan.xyyh.xyz", "pan.drophere.info", "pan.v200dd.top",
    "pan.wxazf.com",
    # 本轮新增
    "pan.puaaa.cn", "wp.sha0p.cn", "pan.586226.xyz",
]
NAMES = {
    "gfm.zgios.cn": "宅哥技术网盘", "alist.aifengzhushou.cn": "爱锋助手ios网盘",
    "pan.yeziku.cn": "叶子库网盘", "ios.lewsky.top": "乐玩iOS资源站",
    "pan.qlam.cc": "清烟资源库",
    "wp.iosqh.top": "情海网盘", "pan.iosi.vip": "平凡网盘",
    "alist.jiejingfan.vip": "晴天网盘", "alist.5-6.vip": "小胡爱折腾工具箱",
    "share.nyxz166.com": "An南拥夏栀",
    "pan.iosku.top": "iOS库", "pan.xyyh.xyz": "知云网盘（xyz网盘）",
    "pan.drophere.info": "兔子网盘", "pan.v200dd.top": "小熊网盘（V200网盘）",
    "pan.wxazf.com": "爱转发网盘",
    "pan.puaaa.cn": "甜甜网盘",
    "wp.sha0p.cn": "DaPeng网盘", "pan.586226.xyz": "知舟网盘",
}
# 这些目录在任何站点都不抓取（5日新增 + 完整目录树均屏蔽）
EXCLUDED_DIRS = ["全球资源 - Global resources"]
FIXED_PW = {
    "alist.aifengzhushou.cn": ("9999", "前端硬编码 / 固定"),
    "pan.yeziku.cn": ("79326", "前端硬编码 / 固定"),
    "alist.jiejingfan.vip": ("0000", "前端硬编码 / 固定"),
}
NO_PW = {
    "wp.iosqh.top": (None, "会员专区为后端目录密码 / 根目录公开"),
    "pan.iosi.vip": (None, "未发现密码门 / 直接访问"),
    "share.nyxz166.com": (None, "未发现密码门 / 直接访问"),
    "pan.iosku.top": (None, "未发现密码门 / 直接访问"),
    "pan.xyyh.xyz": (None, "未发现密码门 / 直接访问"),
    "pan.drophere.info": (None, "未发现密码门 / 直接访问"),
    "pan.v200dd.top": (None, "未发现密码门 / 直接访问"),
    "pan.wxazf.com": (None, "未发现密码门 / 直接访问"),
    "pan.puaaa.cn": (None, "未发现密码门 / 直接访问"),
    "pan.586226.xyz": (None, "未发现密码门 / 直接访问"),
}

WINDOW_DAYS = 5
PERIOD_LABEL = "最近5日新增"

def since_date():
    return (datetime.now() - timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%d")

STATE = {
    "data": None, "refreshed_at": None, "refreshing": False,
    "refreshing_passwords": False, "last_error": None,
    "month": datetime.now().strftime("%Y-%m"), "since": since_date(),
}
STATE_LOCK = threading.Lock()


def curl(url, method="GET", body=None, headers=None, timeout=14):
    cmd = ["curl", "-s", "-k", "--max-time", str(timeout), "-X", method, url]
    for k, v in (headers or {}).items():
        cmd += ["-H", f"{k}: {v}"]
    if body is not None:
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False)
        cmd += ["--data-binary", body]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout + 3)
        return (p.stdout or b"").decode("utf-8", errors="replace"), True
    except Exception:
        return "", False


def curl_json(url, method="GET", body=None, headers=None, timeout=14):
    out, ok = curl(url, method, body, headers, timeout)
    if not ok:
        return None
    try:
        return json.loads(out)
    except Exception:
        return None


def urlopen_text(url, headers=None, timeout=20):
    """urllib 回退通道：清烟对 curl/urllib 返回不同版本页面，需双通道取密码。"""
    h = {"User-Agent": UA}
    h.update(headers or {})
    try:
        req = urllib.request.Request(url, headers=h)
        with urllib.request.build_opener(urllib.request.HTTPSHandler(context=_CTX)).open(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    except Exception:
        return ""


# ---------------- 密码 ----------------
def pw_gfm():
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
    pat = r'const\s+API_URL\s*=\s*["\']([^"\']+)["\']'
    html, _ = curl("https://pan.qlam.cc/", "GET", None, {"User-Agent": UA}, 16)
    m = re.search(pat, html or "")
    if not m:
        m = re.search(pat, urlopen_text("https://pan.qlam.cc/"))
    if not m:
        return None
    api = m.group(1)
    url = api + ("&" if "?" in api else "?") + "t=" + str(int(time.time() * 1000))
    d = curl_json(url, "GET", None, {"User-Agent": UA, "Referer": "https://pan.qlam.cc/"}, 16)
    if not isinstance(d, dict) or not d.get("password"):
        try:
            d = json.loads(urlopen_text(url, {"Referer": "https://pan.qlam.cc/"}))
        except Exception:
            d = None
    return d.get("password") if isinstance(d, dict) else None


def pw_lewsky():
    pat = r'let\s+password\s*=\s*["\']([^"\']+)["\']'
    html, _ = curl("https://ios.lewsky.top/", "GET", None, {"User-Agent": UA}, 16)
    m = re.search(pat, html or "")
    if not m:
        m = re.search(pat, urlopen_text("https://ios.lewsky.top/"))
    return m.group(1) if m else None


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


SHA0P_FALLBACK_PW = "321232"


def pw_sha0p():
    """DaPeng网盘：首页 pageConfig.correctPassword 会被 DOMContentLoaded 里的
    `pageConfig.correctPassword = 'XXXXXX'` 覆盖 —— 必须取最后一次赋值才是真实密码。
    早期只取初始化值导致长期用错的 321232。2026-11-30 实测真实值为 056796。"""
    html, ok = curl("https://wp.sha0p.cn/", "GET", None, {"User-Agent": UA}, 16)
    src = html or ""
    if not src:
        try:
            src = urlopen_text("https://wp.sha0p.cn/")
        except Exception:
            src = ""
    # 1) 优先：DOMContentLoaded 中 pageConfig.correctPassword = 'XXXXXX'（最终生效值）
    assigns = re.findall(r'pageConfig\.correctPassword\s*=\s*["\']([^"\']+)["\']', src)
    if assigns:
        return assigns[-1].strip()
    # 2) 次选：任意 correctPassword = 'XXXXXX' 赋值
    assigns = re.findall(r'correctPassword\s*=\s*["\']([^"\']+)["\']', src)
    if assigns:
        return assigns[-1].strip()
    # 3) 回退：pageConfig 初始化 correctPassword: "XXXXXX"
    m = re.search(r'correctPassword\s*:\s*["\']([^"\']+)["\']', src)
    if m:
        return m.group(1).strip()
    # 4) 再回退：const password = "XXXXXX"
    m = re.search(r'const\s+password\s*=\s*["\']([^"\']+)["\']', src)
    return m.group(1).strip() if m else SHA0P_FALLBACK_PW


# ---------------- 91网盘 OpenList 访客门禁 ----------------
# 该站 /api/fs/* 返回 401 "visitor password verification required"：
# 服务端下发 openlist_visitor cookie，门禁走 /api/access/status + 广告订单解锁。
# 每日抓取时复用同一会话：先读状态，尝试创建 gate_access 广告订单并轮询；
# 若站点处于 global_unlocked 或广告完成窗口则直接抓取，否则保留旧快照并记录失败。
import http.cookiejar as _cj

_G91 = None
_G91_LOCK = threading.Lock()


def _g91_opener():
    global _G91
    with _G91_LOCK:
        if _G91 is None:
            jar = _cj.CookieJar()
            _G91 = urllib.request.build_opener(
                urllib.request.HTTPSHandler(context=_CTX),
                urllib.request.HTTPCookieProcessor(jar),
            )
        return _G91


def g91_credentials():
    """读取已登录会话：环境变量优先，其次是仓库里的 91_session.json。"""
    token = os.environ.get("GATE91_TOKEN") or ""
    cookie = os.environ.get("GATE91_COOKIE") or ""
    path = os.path.join(BASE, "91_session.json")
    if not token or not cookie:
        try:
            with open(path, encoding="utf-8") as fp:
                s = json.load(fp)
            token = token or s.get("token") or ""
            cookie = cookie or s.get("cookie") or ""
        except Exception:
            pass
    return token, cookie


def g91_call(path, method="GET", body=None, timeout=12):
    op = _g91_opener()
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json", "User-Agent": UA,
               "Referer": "https://alist.91ios.fun/"}
    token, cookie = g91_credentials()
    if token:
        headers["Authorization"] = "Bearer " + token
    if cookie:
        headers["Cookie"] = cookie
    req = urllib.request.Request("https://alist.91ios.fun" + path, data=data, method=method,
                                 headers=headers)
    try:
        with op.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception:
        return None


def g91_unlock(max_wait=20):
    """尝试当日解锁：全局解锁/已验证直接通过；否则发起广告订单并短轮询。"""
    st = g91_call("/api/access/status")
    data = (st or {}).get("data") or {}
    gate = data.get("gate") or {}
    ad = data.get("ad") or {}
    token, cookie = g91_credentials()
    if token or cookie:
        me = g91_call("/api/me")
        who = ((me or {}).get("data") or {}).get("username")
        if who and who != "guest":
            return True, f"已登录会话解锁（{who}）"
    if gate.get("enabled") is False:
        return True, "门禁已关闭"
    if gate.get("verified") or ad.get("gate_unlocked") or ad.get("global_unlocked") or ad.get("unlocked"):
        return True, "已解锁"
    if gate.get("password_enabled"):
        return False, "已启用密码门禁（当前无可自动获取密码）"
    r = g91_call("/api/access/ad/create", "POST", {"path": "/", "actions": ["gate_access"]})
    d = (r or {}).get("data") or {}
    if d.get("unlocked") or d.get("gate_unlocked"):
        return True, "广告订单即时解锁"
    oid = d.get("order_id")
    if not oid:
        return False, (r or {}).get("message") or "无法创建广告订单"
    deadline = time.time() + max_wait
    poll = max(1, int(d.get("poll_seconds") or 3))
    while time.time() < deadline:
        time.sleep(poll)
        s = g91_call("/api/access/ad/status/" + str(oid))
        sd = (s or {}).get("data") or {}
        if sd.get("unlocked") or sd.get("gate_unlocked"):
            return True, "广告验证完成"
    st = g91_call("/api/access/status")
    d2 = ((st or {}).get("data") or {}).get("ad") or {}
    if d2.get("gate_unlocked") or d2.get("global_unlocked"):
        return True, "轮询后解锁"
    return False, "需微信广告验证（每日最多5次），本次未解锁"


def g91_json(path, body):
    return g91_call(path, "POST", body, timeout=10)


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
        elif site == "ios.lewsky.top":
            val, note = pw_lewsky(), "前端硬编码 / 站方不定时更新"
        elif site == "alist.5-6.vip":
            val, note = pw_56(), "密码接口 / 每日轮换"
        elif site == "wp.sha0p.cn":
            val, note = pw_sha0p(), "前端 pageConfig.correctPassword / 站方更新"
    except Exception as e:
        note = f"抓取异常: {type(e).__name__}"
    if val is None:
        note += " / 本次抓取失败"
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


# ---------------- 目录/文件抓取 ----------------
def api_list(site, path, timeout=8, retries=1):
    """列目录。短超时 + 单次重试，避免慢站点拖垮整轮抓取（全库 3 万目录）。"""
    if site == "alist.91ios.fun":
        return g91_json("/api/fs/list", {"path": path, "password": "", "page": 1,
                                         "per_page": 0, "refresh": False})
    body = {"path": path, "password": "", "page": 1, "per_page": 0, "refresh": False}
    url = f"https://{site}/api/fs/list"
    headers = {"Content-Type": "application/json", "User-Agent": UA}
    last = None
    for i in range(retries + 1):
        last = curl_json(url, "POST", body, headers, timeout)
        if isinstance(last, dict) and last.get("code") in (200, 403):
            return last
    return last


def api_raw_url(site, path, password="", timeout=14):
    """实时获取下载直链（签名 15 分钟有效）。"""
    if site == "alist.91ios.fun":
        j = g91_json("/api/fs/get", {"path": path, "password": password})
        return ((j or {}).get("data") or {}).get("raw_url") if (j or {}).get("code") == 200 else None
    body = {"path": path, "password": password}
    j = curl_json(f"https://{site}/api/fs/get", "POST", body,
                  {"Content-Type": "application/json", "User-Agent": UA}, timeout)
    if not isinstance(j, dict) or j.get("code") != 200:
        return None
    data = j.get("data") or {}
    return data.get("raw_url")


def _sort_nodes(arr):
    dirs = [z for z in arr if z.get("t") == "d"]
    files = [z for z in arr if z.get("t") == "f"]
    dirs.sort(key=lambda z: z.get("n", ""))
    files.sort(key=lambda z: (z.get("d", ""), z.get("n", "")), reverse=True)
    for z in dirs:
        z["c"] = _sort_nodes(z.get("c", []))
    return dirs + files


def github_relay_sha0p():
    """本机 IP 被 wp.sha0p.cn 拉黑时，读取 GitHub Actions Runner 出口的抓取快照。"""
    import base64
    token = ""
    try:
        p = subprocess.run(["git", "credential", "fill"],
                           input="protocol=https\nhost=github.com\n\n",
                           capture_output=True, text=True, timeout=20)
        token = dict(l.split("=", 1) for l in p.stdout.splitlines() if "=" in l).get("password", "")
    except Exception:
        pass
    headers = {"User-Agent": "WorkBuddy"}
    if token:
        headers["Authorization"] = "Bearer " + token
    url = "https://api.github.com/repos/weer2/IPA/contents/relay_probe.json?ref=main"
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=30) as r:
            obj = json.loads(r.read().decode("utf-8", "replace"))
        blob = base64.b64decode(obj["content"])
        return json.loads(blob.decode("utf-8"))["sha0p"]
    except Exception:
        return None


def crawl_site_full(site, since="", max_dirs=2500, depth_cap=6, workers=10):
    """全目录抓取。返回 (recent5d, tree, ndirs, errs, total_files)。
    需要密码的目录（code!=200 / data.password）跳过，记入 errs。"""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    since = since or STATE.get("since") or since_date()
    if site == "wp.sha0p.cn":
        # 456 = 本机 IP 黑名单页（返回 HTML 而非 JSON），直接切 GitHub 出口快照
        probe = api_list(site, "/", timeout=10, retries=0)
        if not isinstance(probe, dict) or probe.get("code") != 200:
            relay = github_relay_sha0p()
            if relay and relay.get("ok"):
                return (relay.get("recent") or [], relay.get("tree") or [],
                        relay.get("dirs") or 0,
                        (relay.get("errors") or [])[:12] + ["本机IP被封-GitHub出口快照"],
                        relay.get("total_files") or 0)
            return [], [], 0, ["本机IP被封且GitHub出口快照不可用"], 0
    if site == "alist.91ios.fun":
        ok, note = g91_unlock()
        if not ok:
            return [], [], 0, ["91门禁:" + note], 0
    seen, nodes, recent, errs = set(), {}, [], []
    frontier = [("/", 0)]
    lock = threading.Lock()
    deadline = time.time() + 240  # 单站最多 4 分钟，防止雪崩
    consec_fail = 0  # 连续失败熔断：整站不可达时快速放弃

    while frontier and len(seen) < max_dirs:
        if time.time() > deadline:
            errs.append("超时-预算4分钟")
            break
        batch, frontier = frontier[:workers], frontier[workers:]
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(api_list, site, p): (p, d) for p, d in batch}
            for f in as_completed(futs):
                p, d = futs[f]
                try:
                    j = f.result()
                except Exception:
                    j = None
                with lock:
                    if p in seen:
                        continue
                    # 全局屏蔽目录：不抓取、不计入 5 日新增、不进入完整目录树
                    if any("/" + e + "/" in (p + "/") for e in EXCLUDED_DIRS):
                        continue
                    seen.add(p)
                    if not isinstance(j, dict) or j.get("code") != 200:
                        errs.append(f"{p}:{j.get('code') if isinstance(j, dict) else 'err'}")
                        consec_fail += 1
                        if consec_fail >= 12:
                            errs.append("连续失败-熔断")
                            frontier = []
                        continue
                    consec_fail = 0
                    data = j.get("data") or {}
                    if data.get("password"):
                        errs.append(f"{p}:需密码-跳过")
                        continue
                    for x in data.get("content") or []:
                        nm = x.get("name") or ""
                        full = p.rstrip("/") + "/" + nm
                        mod = (x.get("modified") or "")[:10]
                        if x.get("is_dir"):
                            if nm in EXCLUDED_DIRS:
                                continue
                            nodes[full] = {"n": nm, "p": full, "t": "d", "c": []}
                            if d < depth_cap:
                                frontier.append((full, d + 1))
                        else:
                            node = {"n": nm, "p": full, "t": "f", "d": mod}
                            if x.get("size"):
                                node["s"] = x["size"]
                            nodes[full] = node
                            if mod >= since:
                                recent.append({"name": nm, "date": mod, "path": full, "size": x.get("size")})

    roots = []
    for path, node in nodes.items():
        parent = path.rsplit("/", 1)[0] or "/"
        if parent in nodes:
            nodes[parent].setdefault("c", []).append(node)
        else:
            roots.append(node)
    recent.sort(key=lambda z: (z.get("date", ""), z.get("name", "")), reverse=True)
    return recent, _sort_nodes(roots), len(seen), errs[:12], len(nodes)


# ---------------- 刷新 ----------------
def _write_cloud_status(data, blob):
    import hashlib
    try:
        st = {
            "updated_at": data.get("updated_at"),
            "since": data.get("since", ""),
            "period_label": data.get("period_label", PERIOD_LABEL),
            "size": len(blob.encode("utf-8")),
            "sha256": hashlib.sha256(blob.encode("utf-8")).hexdigest(),
            "app_total": (data.get("report") or {}).get("app_total", 0),
            "file_total": (data.get("report") or {}).get("file_total", 0),
        }
        with open(os.path.join(BASE, "cloud_status.json"), "w", encoding="utf-8") as fp:
            json.dump(st, fp, ensure_ascii=False, separators=(",", ":"))
    except Exception:
        pass


def _merge_password_map(sites, pwmap):
    for site_obj in sites:
        p = pwmap.get(site_obj["site"], {})
        if p.get("password") is not None:
            site_obj["password"] = p.get("password")
        site_obj["password_note"] = p.get("note", site_obj.get("password_note", ""))
    return sites


def _build_report(sites, pwlist):
    pwmap = {p["site"]: p for p in pwlist}
    pwd_fail = [s for s in SITES
                if s not in NO_PW and not (pwmap.get(s) or {}).get("password")]
    crawl_fail = [{"site": s["site"], "name": s["name"], "reason": (s.get("errors") or ["无文件"])[0]}
                  for s in sites if not s.get("total_files")]
    return {
        "site_total": len(SITES),
        "site_ok": len([s for s in sites if s.get("total_files")]),
        "site_fail": crawl_fail,
        "app_total": sum(s.get("count", 0) for s in sites),
        "file_total": sum(s.get("total_files", 0) for s in sites),
        "password_total": len([s for s in SITES if (pwmap.get(s) or {}).get("password")]),
        "password_fail": pwd_fail,
        "crawl_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def refresh_passwords_only():
    with STATE_LOCK:
        if STATE["refreshing_passwords"]:
            return False
        STATE["refreshing_passwords"] = True
    try:
        pwlist = fetch_all_passwords()
        pwmap = {p["site"]: p for p in pwlist}
        with open(DATA_FILE, encoding="utf-8") as fp:
            data = json.load(fp)
        _merge_password_map(data.get("sites", []), pwmap)
        data["password_updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        data["report"] = _build_report(data.get("sites", []), pwlist)
        with open(DATA_FILE, "w", encoding="utf-8") as fp:
            json.dump(data, fp, ensure_ascii=False, indent=2)
        with STATE_LOCK:
            STATE["data"] = data
            STATE["last_error"] = None
        return True
    except Exception as e:
        with STATE_LOCK:
            STATE["last_error"] = f"{type(e).__name__}: {e}"
        return False
    finally:
        with STATE_LOCK:
            STATE["refreshing_passwords"] = False


def do_refresh(kind="all"):
    if kind == "password":
        return refresh_passwords_only()
    with STATE_LOCK:
        if STATE["refreshing"]:
            return False
        STATE["refreshing"] = True
    try:
        since = since_date()
        STATE["since"] = since
        pwlist = fetch_all_passwords()
        pwmap = {p["site"]: p for p in pwlist}
        sites = []
        from concurrent.futures import ThreadPoolExecutor, as_completed
        with ThreadPoolExecutor(max_workers=3) as ex:
            futs = {ex.submit(crawl_site_full, s, since): s for s in SITES}
            for f in as_completed(futs):
                s = futs[f]
                try:
                    recent, tree, ndirs, errs, total_files = f.result()
                except Exception as e:
                    recent, tree, ndirs, errs, total_files = [], [], 0, [type(e).__name__], 0
                p = pwmap.get(s, {})
                sites.append({
                    "site": s, "name": NAMES[s], "homepage": f"https://{s}/",
                    "password": p.get("password"), "password_note": p.get("note", ""),
                    "count": len(recent), "items": recent, "tree": tree,
                    "errors": errs, "dirs_scanned": ndirs, "total_files": total_files,
                })
        sites.sort(key=lambda x: SITES.index(x["site"]) if x["site"] in SITES else 99)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        data = {
            "updated_at": now, "password_updated_at": now,
            "month": datetime.now().strftime("%Y-%m"), "window_days": WINDOW_DAYS,
            "since": since, "period_label": PERIOD_LABEL,
            "sites": sites, "report": _build_report(sites, pwlist),
        }
        blob = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        with open(DATA_FILE, "w", encoding="utf-8") as fp:
            fp.write(blob)
        _write_cloud_status(data, blob)
        with STATE_LOCK:
            STATE["data"] = data
            STATE["refreshed_at"] = now
            STATE["last_error"] = None
        print(f"[{now}] refreshed {sum(x['count'] for x in sites)} new apps, "
              f"{sum(x['total_files'] for x in sites)} files since {since}", flush=True)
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
            STATE["since"] = STATE["data"].get("since", STATE["since"])
    except Exception:
        pass


# ---------------- HTTP ----------------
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
        path, qs = u.path, urllib.parse.parse_qs(u.query)
        if path in ("/", "/index.html"):
            self._file(INDEX_FILE, "text/html; charset=utf-8")
        elif path == "/health":
            self._json({"ok": True, "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
        elif path == "/api/status":
            with STATE_LOCK:
                self._json({"refreshed_at": STATE["refreshed_at"], "refreshing": STATE["refreshing"],
                            "since": STATE["since"], "window_days": WINDOW_DAYS,
                            "last_error": STATE["last_error"], "has_data": STATE["data"] is not None})
        elif path == "/api/data":
            with STATE_LOCK:
                data = STATE["data"]
            self._json(data if data else {"error": "no data yet"}, 200 if data else 503)
        elif path == "/api/cloud-status":
            try:
                with open(os.path.join(BASE, "cloud_status.json"), encoding="utf-8") as fp:
                    self._json(json.load(fp))
            except Exception:
                self._json({"updated_at": (STATE["data"] or {}).get("updated_at") if STATE["data"] else None})
        elif path == "/api/password":
            site = (qs.get("site") or [None])[0]
            try:
                self._json(fetch_one_password(site) if site in SITES else {"passwords": fetch_all_passwords()})
            except Exception as e:
                self._json({"error": str(e)}, 500)
        elif path == "/api/download-url":
            site, p = (qs.get("site") or [None])[0], (qs.get("path") or [None])[0]
            if site not in SITES or not p:
                self._json({"error": "site/path required"}, 400)
                return
            raw = api_raw_url(site, p)
            self._json({"site": site, "path": p, "url": raw} if raw
                       else {"error": "raw_url unavailable; use in-app download"}, 200 if raw else 502)
        elif path == "/api/refresh":
            with STATE_LOCK:
                started = not STATE["refreshing"]
                if started:
                    threading.Thread(target=do_refresh, daemon=True).start()
            self._json({"started": started})
        else:
            self.send_error(404)

    def do_POST(self):
        self.do_GET()

    def log_message(self, fmt, *args):
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--no-auto-refresh", action="store_true")
    args = ap.parse_args()
    load_cached()
    print(f"IPA资源助手服务: http://{args.host}:{args.port}/", flush=True)
    if not args.no_auto_refresh:
        threading.Thread(target=do_refresh, daemon=True).start()
    ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
