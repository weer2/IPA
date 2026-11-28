# -*- coding: utf-8 -*-
"""云端每日刷新：抓取 11 站的本月更新 + 最新密码，写入仓库根目录 data.json。
由 .github/workflows/daily-refresh.yml 在每日北京时间 00:05 调用。零第三方依赖。
"""
import sys, os, json
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))

# 复用同目录 server.py 的抓取实现（若不存在则用内联兜底）
try:
    sys.path.insert(0, BASE)
    import server as srv
    SITES = srv.SITES
    NAMES = srv.NAMES
    crawl_site = srv.crawl_site
    fetch_all_passwords = srv.fetch_all_passwords
except Exception:
    SITES = ["gfm.zgios.cn", "alist.aifengzhushou.cn", "pan.yeziku.cn", "ios.lewsky.top",
             "pan.qlam.cc", "pan.iossq.top", "wp.iosqh.top", "pan.iosi.vip",
             "alist.jiejingfan.vip", "alist.5-6.vip", "share.nyxz166.com"]
    NAMES = {"gfm.zgios.cn": "宅哥技术网盘", "alist.aifengzhushou.cn": "爱锋助手ios网盘",
             "pan.yeziku.cn": "叶子库网盘", "ios.lewsky.top": "乐玩iOS资源站",
             "pan.qlam.cc": "清烟资源库", "pan.iossq.top": "IOS神器",
             "wp.iosqh.top": "情海网盘", "pan.iosi.vip": "平凡网盘",
             "alist.jiejingfan.vip": "晴天网盘", "alist.5-6.vip": "小胡爱折腾工具箱",
             "share.nyxz166.com": "An南拥夏栀"}
    crawl_site = lambda *a, **k: ([], 0, [])
    fetch_all_passwords = lambda: []


def main():
    month = datetime.now().strftime("%Y-%m")
    pwmap = {p["site"]: p for p in fetch_all_passwords()}
    sites = []
    from concurrent.futures import ThreadPoolExecutor, as_completed
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(crawl_site, s, month): s for s in SITES}
        for f in as_completed(futs):
            s = futs[f]
            try:
                items, ndirs, errs = f.result()
            except Exception as e:
                items, ndirs, errs = [], 0, [f"{type(e).__name__}"]
            p = pwmap.get(s, {})
            sites.append({
                "site": s, "name": NAMES.get(s, s), "homepage": f"https://{s}/",
                "password": p.get("password"), "password_note": p.get("note", ""),
                "count": len(items), "items": items,
                "errors": errs, "dirs_scanned": ndirs,
            })
    sites.sort(key=lambda x: SITES.index(x["site"]) if x["site"] in SITES else 99)
    data = {"updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "month": month, "sites": sites}
    out = os.path.join(BASE, "data.json")
    with open(out, "w", encoding="utf-8") as fp:
        json.dump(data, fp, ensure_ascii=False, indent=2)
    print(f"[{data['updated_at']}] wrote {out}: {sum(x['count'] for x in sites)} items", flush=True)


if __name__ == "__main__":
    main()
