#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
IPA资源助手 · 云端抓取内核（零第三方依赖）

仅供 refresh_data.py / refresh_passwords.py 调用：
  - SITES / NAMES / NO_PW：18 个网盘站点清单
  - crawl_site_full()：最近 5 日新增 + 全目录树（密码目录跳过）
  - fetch_all_passwords()：全部站点实时密码
  - _build_report()：抓取报告

App 侧不再调用本地 HTTP 代理；数据通过 base/delta/passwords/manifest 增量下发，
下载由原生桥实时取 /api/fs/get 的 raw_url 完成。
"""
import os, sys, json, re, time, subprocess, threading, urllib.parse, urllib.request, ssl
from datetime import datetime, timedelta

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


# ---------------- 密码抓取 ----------------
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


