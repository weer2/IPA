# -*- coding: utf-8 -*-
"""云端每日刷新：抓取 11 站【最近5日新增】+【完整目录树】+ 最新密码，写入 data.json。
由 .github/workflows/daily-refresh.yml 在每日北京时间 00:05 调用。零第三方依赖。
密码目录跳过；所有文件按日期倒序；抓取结果（失败清单）写入 report 供首页展示。
"""
import sys, os, json, hashlib
from datetime import datetime, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
WINDOW_DAYS = 5
PERIOD_LABEL = "最近5日新增"


def since_date():
    return (datetime.now() - timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%d")


try:
    sys.path.insert(0, BASE)
    import server as srv
    SITES, NAMES, NO_PW = srv.SITES, srv.NAMES, srv.NO_PW
    crawl_site_full = srv.crawl_site_full
    fetch_all_passwords = srv.fetch_all_passwords
    build_report = srv._build_report
except Exception:
    SITES = ["gfm.zgios.cn", "alist.aifengzhushou.cn", "pan.yeziku.cn", "ios.lewsky.top",
             "pan.qlam.cc", "pan.iossq.top", "wp.iosqh.top", "pan.iosi.vip",
             "alist.jiejingfan.vip", "alist.5-6.vip", "share.nyxz166.com",
             "pan.dumpapp.com", "pan.iosku.top", "pan.xyyh.xyz", "al.chirmyram.com",
             "pan.drophere.info", "pan.v200dd.top", "pan.wxazf.com", "p.aoo.pub",
             "pan.312752.cn"]
    NAMES = {s: s for s in SITES}
    NO_PW = {}
    crawl_site_full = lambda *a, **k: ([], [], 0, [], 0)
    fetch_all_passwords = lambda: []
    build_report = lambda sites, pw: {}


def main():
    since = since_date()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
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
                recent, tree, ndirs, errs, total_files = [], [], 0, [f"{type(e).__name__}"], 0
            p = pwmap.get(s, {})
            sites.append({
                "site": s, "name": NAMES.get(s, s), "homepage": f"https://{s}/",
                "password": p.get("password"), "password_note": p.get("note", ""),
                "count": len(recent), "items": recent, "tree": tree,
                "errors": errs, "dirs_scanned": ndirs, "total_files": total_files,
            })
    sites.sort(key=lambda x: SITES.index(x["site"]) if x["site"] in SITES else 99)
    data = {
        "updated_at": now, "password_updated_at": now,
        "month": datetime.now().strftime("%Y-%m"), "window_days": WINDOW_DAYS,
        "since": since, "period_label": PERIOD_LABEL,
        "sites": sites, "report": build_report(sites, pwlist),
    }
    out = os.path.join(BASE, "data.json")
    # 紧凑输出：移动端下载体积从约 10MB 降至约 4MB
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    with open(out, "w", encoding="utf-8") as fp:
        fp.write(blob)
    # 云端对账清单（极小）：App 打开先取此文件判断是否需下载完整 data.json
    status = {
        "updated_at": now,
        "since": since,
        "period_label": PERIOD_LABEL,
        "size": len(blob.encode("utf-8")),
        "sha256": hashlib.sha256(blob.encode("utf-8")).hexdigest(),
        "app_total": data["report"]["app_total"],
        "file_total": data["report"]["file_total"],
    }
    with open(os.path.join(BASE, "cloud_status.json"), "w", encoding="utf-8") as fp:
        json.dump(status, fp, ensure_ascii=False, separators=(",", ":"))
    print(f"[{now}] wrote {out}: {sum(x['count'] for x in sites)} new apps / "
          f"{sum(x['total_files'] for x in sites)} files since {since}", flush=True)


if __name__ == "__main__":
    main()
