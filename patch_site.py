# -*- coding: utf-8 -*-
"""单独重抓指定站点的完整目录树，合并进 data.json，重算报告与对账清单。"""
import sys, os, json, hashlib
from datetime import datetime, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import server as srv

SITE = sys.argv[1] if len(sys.argv) > 1 else "pan.qlam.cc"
WINDOW_DAYS = 5
PERIOD_LABEL = "最近5日新增"


def collect_recent(tree, since):
    out = []
    def walk(nodes):
        for n in nodes or []:
            if n.get("t") == "f":
                d = n.get("d", "")
                if d >= since:
                    out.append({"name": n.get("n", ""), "date": d,
                                "path": n.get("p", ""), "size": n.get("s")})
            else:
                walk(n.get("c"))
    walk(tree)
    out.sort(key=lambda z: (z.get("date", ""), z.get("name", "")), reverse=True)
    return out


def main():
    dp = os.path.join(BASE, "data.json")
    with open(dp, encoding="utf-8") as fp:
        data = json.load(fp)
    since = (datetime.now() - timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%d")
    print("crawling", SITE, "since", since, flush=True)

    recent, tree, ndirs, errs, total_files = srv.crawl_site_full(SITE, since)
    print("  -> files", total_files, "dirs", ndirs, "recent", len(recent), "errs", errs[:3], flush=True)

    pwlist = srv.fetch_all_passwords()
    pwmap = {p["site"]: p for p in pwlist}

    sites = []
    for s in data["sites"]:
        if s["site"] == SITE and total_files > 0:
            p = pwmap.get(SITE, {})
            s = dict(s)
            s.update({"tree": tree, "total_files": total_files, "dirs_scanned": ndirs,
                      "errors": errs[:12], "password": p.get("password", s.get("password")),
                      "password_note": p.get("note", s.get("password_note", ""))})
            s["items"] = collect_recent(tree, since)
            s["count"] = len(s["items"])
        sites.append(s)

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    data.update({"updated_at": now, "password_updated_at": now, "since": since,
                 "window_days": WINDOW_DAYS, "period_label": PERIOD_LABEL, "sites": sites})
    data["report"] = srv._build_report(sites, pwlist)

    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    with open(dp, "w", encoding="utf-8") as fp:
        fp.write(blob)
    status = {"updated_at": now, "since": since, "period_label": PERIOD_LABEL,
              "size": len(blob.encode("utf-8")),
              "sha256": hashlib.sha256(blob.encode("utf-8")).hexdigest(),
              "app_total": data["report"]["app_total"],
              "file_total": data["report"]["file_total"]}
    with open(os.path.join(BASE, "cloud_status.json"), "w", encoding="utf-8") as fp:
        json.dump(status, fp, ensure_ascii=False, separators=(",", ":"))

    print("DONE site_fail:", [x["name"] for x in data["report"]["site_fail"]], flush=True)


if __name__ == "__main__":
    main()
