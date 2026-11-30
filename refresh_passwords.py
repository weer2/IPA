# -*- coding: utf-8 -*-
"""独立密码刷新：每4小时抓取全部站点密码，写 passwords.json 并更新 manifest。

与目录树抓取解耦：密码变化快（部分站每日/3日轮换），单独下发 ~2KB 文件，
App 对账发现 password_at 变化即拉取，保证密码纠错能力。零第三方依赖。
"""
import sys, os, json, hashlib
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))


def main():
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        sys.path.insert(0, BASE)
        import server as srv
        pwlist = srv.fetch_all_passwords()
        SITES = srv.SITES
    except Exception as e:
        print(f"[pw] import server failed: {e}; abort")
        return

    pw_obj = {
        "password_at": now,
        "passwords": [
            {"site": p["site"], "password": p.get("password"), "note": p.get("note", ""), "at": p.get("at", now)}
            for p in pwlist
        ],
    }
    blob = json.dumps(pw_obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    with open(os.path.join(BASE, "passwords.json"), "wb") as f:
        f.write(blob)

    # 更新 manifest 的 password_at / pw_sha / pw_size（保留其它字段）
    mpath = os.path.join(BASE, "manifest.json")
    manifest = {}
    if os.path.exists(mpath):
        try:
            with open(mpath, "r", encoding="utf-8") as f:
                manifest = json.load(f)
        except Exception:
            manifest = {}
    manifest["password_at"] = now
    manifest["pw_sha"] = hashlib.sha256(blob).hexdigest()
    manifest["pw_size"] = len(blob)
    with open(mpath, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, separators=(",", ":"))

    ok = sum(1 for p in pwlist if p.get("password"))
    print(f"[{now}] wrote passwords.json {len(blob)}B: {ok}/{len(pwlist)} passwords", flush=True)


if __name__ == "__main__":
    main()
