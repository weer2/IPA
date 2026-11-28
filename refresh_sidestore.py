# -*- coding: utf-8 -*-
"""每日抓取 Alan 侧载源 JSON -> sidestore.json（精简字段 + icon 映射）。
由 daily-refresh.yml 调用。零第三方依赖。

源：https://fastly.jsdelivr.net/gh/leipeng999/aiko-source-zh@main/alan_sidestore_zh.json
产出：
  {
    "updated_at": ..., "source_name": ..., "app_total": 998,
    "apps": [{n,name,icon,ver,date,size,url,dev,sub}...],   # 按日期倒序
    "icon_map": {核心名: iconURL}                            # 供网盘 app 借用图标
  }
"""
import os, json, re, subprocess
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
SOURCE = "https://fastly.jsdelivr.net/gh/leipeng999/aiko-source-zh@main/alan_sidestore_zh.json"
UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15"


def core(name):
    """提取核心应用名（去扩展名/括号/版本/修饰），用于跨源同名匹配。"""
    x = str(name or "")
    x = re.sub(r"\.(ipa|tipa|deb)$", "", x, flags=re.I)
    x = re.sub(r"[（(].*$", "", x)
    x = re.sub(r"[_＋+\-].*$", "", x)
    x = re.sub(r"[\d\.].*$", "", x)
    x = re.sub(r"\s+", "", x)
    return x.strip().lower()


def fetch():
    # 优先直连（jsdelivr 走本地代理会截断大文件）；失败回退 GitHub raw
    urls = [SOURCE, "https://raw.githubusercontent.com/leipeng999/aiko-source-zh/main/alan_sidestore_zh.json"]
    last = None
    for i, url in enumerate(urls):
        cmd = ["curl", "-s", "-k", "--max-time", "70", "-A", UA]
        if i == 0:
            cmd += ["--noproxy", "*"]
        cmd += [url]
        try:
            p = subprocess.run(cmd, capture_output=True, timeout=75)
            obj = json.loads((p.stdout or b"").decode("utf-8", "replace"))
            if isinstance(obj, dict) and obj.get("apps"):
                return obj
        except Exception as e:
            last = e
    raise last or RuntimeError("fetch sidestore failed")


def main():
    raw = fetch()
    apps_raw = raw.get("apps") or []
    apps, icon_map = [], {}
    for a in apps_raw:
        name = a.get("name", "")
        icon = a.get("iconURL", "")
        ver = a.get("version") or ""
        date = a.get("versionDate") or ""
        url = a.get("downloadURL") or ""
        if not name or not url:
            continue
        apps.append({
            "n": name, "icon": icon, "ver": ver, "date": date,
            "size": a.get("size") or 0, "url": url,
            "dev": a.get("developerName") or "", "sub": a.get("subtitle") or "",
            "bid": a.get("bundleIdentifier") or "",
        })
        c = core(name)
        if len(c) >= 2 and icon:
            icon_map.setdefault(c, icon)
    apps.sort(key=lambda z: (z.get("date", ""), z.get("n", "")), reverse=True)
    data = {
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source_name": raw.get("name", "侧载软件源"),
        "source_subtitle": raw.get("subtitle", ""),
        "source_website": raw.get("website", ""),
        "app_total": len(apps),
        "apps": apps,
        "icon_map": icon_map,
    }
    out = os.path.join(BASE, "sidestore.json")
    with open(out, "w", encoding="utf-8") as fp:
        json.dump(data, fp, ensure_ascii=False, indent=2)
    print(f"[{data['updated_at']}] wrote {out}: {len(apps)} apps, {len(icon_map)} icon keys", flush=True)


if __name__ == "__main__":
    main()
