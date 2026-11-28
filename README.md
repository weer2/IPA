# IPA资源助手 · iOS 原生实时抓取壳工程

本壳用 WKWebView 加载 `../index.html`，并通过 `NativeBridge.swift` 在**原生层实时抓取** 11 个网盘的密码与本月更新文件——每次打开 App 自动抓取，无需任何代理服务器，且不受浏览器 CORS 限制。

## 一、工作原理

```
页面加载 → JS boot()
   ├─ 检测 window.webkit.messageHandlers.ipaBridge（原生壳存在）
   ├─ postMessage({action:'getData'})      → NativeBridge.refreshAll()
   │      ├─ 并发抓取 11 站密码（gfm后台 / qlam接口 / 5-6接口 / 前端硬编码）
   │      ├─ 并发递归列举各站 /api/fs/list，筛选当月文件
   │      └─ JS 回调 window.onNativeData(JSON) → 渲染
   ├─ postMessage({action:'passwords'})    → 实时刷新全部密码
   └─ 点开某站详情 → postMessage({action:'password',site}) → 单站实时密码
```

状态栏会显示绿色「原生实时」+ 抓取时间；点右上 `↻` 可随时重新抓取。

## 二、编译 IPA（macOS + Xcode）

1. Xcode → Create new project → iOS App，名称 `IPA资源助手`，Bundle ID 改为你自己的。
2. 将本目录 4 个 Swift 文件与 `Info.plist` 加入工程：
   - `AppDelegate.swift`（替换默认，若无 SceneDelegate 直接用）
   - `WebViewController.swift`（替换默认 ViewController）
   - `NativeBridge.swift`（新增）
   - `Info.plist`（用本文件替换，含 ATS 任意加载开关——抓取自签证书站点必需）
3. 删除默认的 `ViewController.swift`；如工程有 `SceneDelegate.swift`，在 `AppDelegate.swift` 中移除 UIScene 相关方法（本 AppDelegate 自带 window 初始化）。
4. 把 `../index.html` 拖进工程根目录，勾选 **Copy items if needed** + **Add to target**，确认出现在 `Build Phases → Copy Bundle Resources`。
5. 准备 `LaunchScreen.storyboard`（Xcode 模板自带即可）。
6. Signing & Capabilities 选择你的 Team；连真机 Product → Run 验证。
7. Product → Archive → Distribute App → Development / Ad Hoc 导出 `.ipa`，用 AltStore / 巨魔 / 爱思助手侧载。

## 三、无 Mac 时的替代方案（同样实时）

在任意常开机器（Windows/Mac/Linux）运行抓取代理，手机浏览器访问即可实时抓取：

```bash
cd C:/Users/Administrator/WorkBuddy/2026-11-26-19-27-04/ipa_app
python server.py --port 8765
```

手机与电脑同局域网时访问 `http://<电脑IP>:8765/`。应用会自动从同源 `/api/data`、`/api/password` 拉取实时数据（状态栏显示绿色「实时抓取」）。

- 若以 `file://` 直接打开 `index.html`，点右上 `⚙` 填入代理地址 `http://<电脑IP>:8765` 即可。
- `server.py` 每 20 分钟自动刷新一次文件列表；`↻` 按钮可手动触发刷新。
- 密码每次打开/点开详情都实时抓取（轻量，1~3 秒）。
- 单文件 `index.html` 内嵌一份离线快照，代理不可达时自动回退，状态栏显示灰色「离线快照」。

## 四、数据更新工具链

| 文件 | 作用 |
|------|------|
| `../server.py` | 抓取代理服务（聚合 11 站实时密码 + 本月文件，提供 REST API） |
| `../crawl2.py` / `../curlpatch.py` | 独立抓取脚本（刷新 data.json 快照） |
| `../get_passwords.py` | 六站密码快速抓取 |
| `../build.py` | 把 data.json 注入 template.html 重建 index.html |
| `../data.json` | 结构化数据快照 |

轮换站点（gfm 约每 3 天、qlam/5-6 每日、lewsky 不定时）的密码由原生层/代理层每次实时抓取，无需手动更新快照。

## 五、注意事项

- `NativeBridge.swift` 用共享 `HTTPCookieStorage` 保持 gfm 后台登录会话；ATS 开启 `NSAllowsArbitraryLoads` 以访问自签证书与 HTTP 站点。
- 下载按钮通过 `window.open` → 原生 `UIApplication.shared.open` 交给系统 Safari，保证 IPA 直链下载不被 WKWebView 拦截。
- 复制密码用 `navigator.clipboard`，`file://` 下走 `document.execCommand('copy')` 兜底。
