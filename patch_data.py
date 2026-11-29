# -*- coding: utf-8 -*-
"""增量修复：复用现有全目录树，仅重新抓密码 + 重算5日新增 + 生成对账清单。
用于本地快速更新，避免全库 3 万目录重抓的雪崩耗时。
云端每日 00:05 仍由 refresh_data.py 做完整抓取。
"""
import sys, os, json, hashlib
from datetime import datetime, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import server as srv

WINDOW_DAYS = 5
PERIOD_LABEL = "最近5日新增"


def collect_recent(tree, since):
    """从目录树里挑出 modified >= since 的文件，作为5日新增。"""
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
    data_path = os.path.join(BASE, "data.json")
    with open(data_path, encoding="utf-8") as fp:
        data = json.load(fp)

    since = (datetime.now() - timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%d")
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print("recomputing 5d window since", since, flush=True)

    # 1) 实时抓密码
    pwlist = srv.fetch_all_passwords()
    pwmap = {p["site"]: p for p in pwlist}
    print("passwords:", [(p["site"], p["password"]) for p in pwlist], flush=True)

    # 2) 逐站：重算5日新增 + 合并密码 + 判定可达（有文件即成功）
    sites = []
    for s in data.get("sites", []):
        site = s["site"]
        tree = s.get("tree") or []
        recent = collect_recent(tree, since)
        nfiles = s.get("total_files", 0)
        p = pwmap.get(site, {})
        errs = list(s.get("errors") or [])
        # 之前因超时误判失败的站点：若实时探测 API 可达，清除"超时/err"类错误
        if not nfiles:
            probe = srv.api_list(site, "/", timeout=8)
            if isinstance(probe, dict) and probe.get("code") in (200, 403):
                errs = [e for e in errs if "err" not in e and "超时" not in e]
                print("  probe recovered:", site, "code", probe.get("code"), flush=True)
        sites.append({
            "site": site, "name": s.get("name", site), "homepage": f"https://{site}/",
            "password": p.get("password"), "password_note": p.get("note", s.get("password_note", "")),
            "count": len(recent), "items": recent, "tree": tree,
            "errors": errs[:12], "dirs_scanned": s.get("dirs_scanned", 0), "total_files": nfiles,
        })

    data["updated_at"] = now
    data["password_updated_at"] = now
    data["since"] = since
    data["window_days"] = WINDOW_DAYS
    data["period_label"] = PERIOD_LABEL
    data["sites"] = sites
    data["report"] = srv._build_report(sites, pwlist)

    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    with open(data_path, "w", encoding="utf-8") as fp:
        fp.write(blob)

    status = {
        "updated_at": now, "since": since, "period_label": PERIOD_LABEL,
        "size": len(blob.encode("utf-8")),
        "sha256": hashlib.sha256(blob.encode("utf-8")).hexdigest(),
        "app_total": data["report"]["app_total"],
        "file_total": data["report"]["file_total"],
    }
    with open(os.path.join(BASE, "cloud_status.json"), "w", encoding="utf-8") as fp:
        json.dump(status, fp, ensure_ascii=False, separators=(",", ":"))

    print("DONE:", data["report"]["app_total"], "new apps,",
          data["report"]["file_total"], "files, pwd",
          data["report"]["password_total"], "/", data["report"]["site_total"], flush=True)
    print("site_fail:", [x["name"] for x in data["report"]["site_fail"]], flush=True)
    print("pwd_fail:", data["report"]["password_fail"], flush=True)


if __name__ == "__main__":
    main()
