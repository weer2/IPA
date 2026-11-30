# IPA资源助手 · 新框架说明

## 数据同步（唯一机制）
App 内置一份快照用于秒显；启动后走增量同步：

1. 拉取 `manifest.json`（约 500B）对账
2. 仅当 `base_id` / `delta_at` / `password_at` 变化时下载：
   - `base.json`：完整目录树（大，每周重建）
   - `delta.json`：最近 5 日新增、抓取报告（小，每日）
   - `passwords.json`：全部站点密码（每 4 小时）
3. 本地合并为完整数据，分片注入 WebView 刷新界面

`data.json` 只是云端拆分用的本地中间产物，**不下发、不被 App 引用**。
不再存在本地 HTTP 代理、设置代理入口、91 门禁会话等旧机制。

## 云端自动化
- `daily-refresh.yml`：每日 00:05（CST）抓取 → 拆分 → 提交 base/delta/manifest/cloud_status
- `password-refresh.yml`：每 4 小时抓取密码 → 更新 passwords.json / manifest
- `relay-probe.yml`：每日 00:35（CST）用 GitHub Runner 出口抓 wp.sha0p.cn 目录快照
- `build-unsigned-ipa.yml` / `build-ipa.yml`：仅手动触发（workflow_dispatch）

## 构建
云端手动触发构建工作流；下载 `IPAResource-unsigned.ipa` 后交第三方签名。
本地改动只需 `python build.py` 重建 `index.html` 并同步到 `ios-shell/` 后推送。

## 站点
18 个网盘，清单见 `server.py` 的 `SITES`；已剔除 alist.91ios.fun 与 pan.iossq.top。
