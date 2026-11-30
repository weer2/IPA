# -*- coding: utf-8 -*-
"""把 data.json 拆分为增量下发四件套，供 App 按变化频率分别拉取。

    base.json     完整目录树 tree（大，~8MB）—— 每周一或 --rebuild-base 才重建
    delta.json    每日变动 items/count/report/errors（小，~40KB）—— 每天重建
    passwords.json 密码映射（~2KB）—— 由 refresh_passwords.py 每4小时重建
    manifest.json 极小总清单（~400B）—— 每次运行都重建，指引 App 对账

App 启动只拉 manifest（400B），按 base_id / delta_at / password_at 判断
哪些文件真正变化，只下载变化的文件，大幅减少日常流量。

用法：
    python split_data.py                 # 常规：重建 delta + manifest
    python split_data.py --rebuild-base  # 强制重建 base（含目录树）
"""
import sys, os, json, hashlib
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))


def _sha(obj):
    blob = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest(), len(blob)


def _read(name, default=None):
    p = os.path.join(BASE, name)
    if not os.path.exists(p):
        return default
    try:
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write(name, obj):
    blob = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    with open(os.path.join(BASE, name), "w", encoding="utf-8") as f:
        f.write(blob)
    return blob.encode("utf-8")


def main():
    data = _read("data.json")
    if not data or not data.get("sites"):
        print("[split] data.json missing/empty; abort")
        return

    now = data.get("updated_at") or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    old_manifest = _read("manifest.json", {}) or {}
    old_base = _read("base.json", {}) or {}

    # ---- base_id：每周一或显式 --rebuild-base 才换，避免每天下发 8MB ----
    is_monday = datetime.now().weekday() == 0
    force = "--rebuild-base" in sys.argv
    need_base = force or is_monday or not old_base.get("base_id")
    if need_base:
        base_id = "base-" + datetime.now().strftime("%Y%m%d")
        base_obj = {
            "base_id": base_id,
            "updated_at": now,
            "sites": [
                {
                    "site": s["site"],
                    "name": s.get("name", ""),
                    "homepage": s.get("homepage", ""),
                    "tree": s.get("tree", []),
                    "dirs_scanned": s.get("dirs_scanned"),
                }
                for s in data["sites"]
            ],
        }
        _write("base.json", base_obj)
        print(f"[split] rebuilt base.json -> {base_id}")
    else:
        base_id = old_base.get("base_id") or old_manifest.get("base_id") or "base-unknown"
        print(f"[split] reuse base.json -> {base_id}")

    # ---- delta：每天都重建（小）----
    delta_obj = {
        "base_id": base_id,
        "updated_at": now,
        "since": data.get("since", ""),
        "period_label": data.get("period_label", "最近5日新增"),
        "window_days": data.get("window_days", 5),
        "report": data.get("report", {}),
        "sites": [
            {
                "site": s["site"],
                "count": s.get("count", 0),
                "items": s.get("items", []),
                "errors": s.get("errors", []),
                "total_files": s.get("total_files", 0),
            }
            for s in data["sites"]
        ],
    }
    _write("delta.json", delta_obj)

    # ---- passwords：若不存在则从 data.json 初始化（正常由 4h 任务重建）----
    pw = _read("passwords.json")
    if not pw:
        pw = {
            "password_at": data.get("password_updated_at", now),
            "passwords": [
                {"site": s["site"], "password": s.get("password"), "note": s.get("password_note", "")}
                for s in data["sites"]
            ],
        }
        _write("passwords.json", pw)

    # ---- manifest：极小总清单，指引 App 对账 ----
    base_obj_final = _read("base.json", {}) or {}
    manifest = {
        "schema": 2,
        "base_id": base_id,
        "base_at": base_obj_final.get("updated_at", now),
        "delta_at": now,
        "password_at": pw.get("password_at", now),
        "site_count": len(data["sites"]),
        "app_total": (data.get("report") or {}).get("app_total", 0),
        "file_total": (data.get("report") or {}).get("file_total", 0),
        "since": data.get("since", ""),
        "period_label": data.get("period_label", "最近5日新增"),
    }
    for key, fname in [("base", "base.json"), ("delta", "delta.json"), ("pw", "passwords.json")]:
        p = os.path.join(BASE, fname)
        with open(p, "rb") as f:
            raw = f.read()
        manifest[key + "_sha"] = hashlib.sha256(raw).hexdigest()
        manifest[key + "_size"] = len(raw)
    _write("manifest.json", manifest)

    print(f"[split] delta.json {manifest['delta_size']}B / base.json {manifest['base_size']}B / "
          f"pw {manifest['pw_size']}B / manifest {os.path.getsize(os.path.join(BASE,'manifest.json'))}B")
    print(f"[split] base_id={base_id} delta_at={now} password_at={manifest['password_at']}")


if __name__ == "__main__":
    main()
