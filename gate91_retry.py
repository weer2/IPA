#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""91网盘门禁探测：若全局解锁/广告窗口开放，则立即重跑全量刷新。"""
import sys, os

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import server as srv


def main():
    ok, note = srv.g91_unlock(max_wait=8)
    print("gate91:", ok, note, flush=True)
    if not ok:
        return 0
    import refresh_data
    refresh_data.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
