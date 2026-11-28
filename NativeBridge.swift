import Foundation
import WebKit

/// 原生抓取桥接：JS 通过 window.webkit.messageHandlers.ipaBridge.postMessage 调用，
/// 结果通过 window.onNativeData / onNativePasswords / onNativePasswordOne 回传。
/// 全部请求用 URLSession 直连各站点，不受浏览器 CORS 限制。
class NativeBridge: NSObject, WKScriptMessageHandler {

    weak var webView: WKWebView?

    // 本地缓存键：App 秒开读缓存，离线可用；每日 00:05 后首次打开自动刷新
    private let cacheDataKey = "ipa_cached_data"
    private let cacheTimeKey = "ipa_cached_at"
    private let defaults = UserDefaults.standard

    private let ua = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15"
    private let sites = [
        "gfm.zgios.cn", "alist.aifengzhushou.cn", "pan.yeziku.cn", "ios.lewsky.top",
        "pan.qlam.cc", "pan.iossq.top", "wp.iosqh.top", "pan.iosi.vip",
        "alist.jiejingfan.vip", "alist.5-6.vip", "share.nyxz166.com"
    ]
    private let names: [String: String] = [
        "gfm.zgios.cn": "宅哥技术网盘", "alist.aifengzhushou.cn": "爱锋助手ios网盘",
        "pan.yeziku.cn": "叶子库网盘", "ios.lewsky.top": "乐玩iOS资源站",
        "pan.qlam.cc": "清烟资源库", "pan.iossq.top": "IOS神器",
        "wp.iosqh.top": "情海网盘", "pan.iosi.vip": "平凡网盘",
        "alist.jiejingfan.vip": "晴天网盘", "alist.5-6.vip": "小胡爱折腾工具箱",
        "share.nyxz166.com": "An南拥夏栀"
    ]
    private let fixedPW: [String: (String?, String)] = [
        "alist.aifengzhushou.cn": ("9999", "前端硬编码 / 固定"),
        "pan.yeziku.cn": ("79326", "前端硬编码 / 固定"),
        "ios.lewsky.top": ("9188", "前端硬编码 / 会不定时更新"),
        "pan.iossq.top": ("1017", "前端硬编码 / 固定"),
        "alist.jiejingfan.vip": ("0000", "前端硬编码 / 固定"),
        "wp.iosqh.top": (nil, "会员专区为后端目录密码 / 根目录公开"),
        "pan.iosi.vip": (nil, "未发现密码门 / 直接访问"),
        "share.nyxz166.com": (nil, "未发现密码门 / 直接访问")
    ]
    private let session: URLSession = {
        let cfg = URLSessionConfiguration.default
        cfg.timeoutIntervalForRequest = 12
        cfg.timeoutIntervalForResource = 15
        cfg.urlCache = nil
        // 共享 cookie 存储：gfm 后台登录需要跨请求保持会话
        cfg.httpCookieStorage = HTTPCookieStorage.shared
        cfg.httpCookieAcceptPolicy = .always
        return URLSession(configuration: cfg)
    }()

    // MARK: - JS 消息入口
    func userContentController(_ userContentController: WKUserContentController,
                               didReceive message: WKScriptMessage) {
        guard let body = message.body as? [String: Any], let action = body["action"] as? String else { return }
        switch action {
        case "getData":
            // App 打开时：从云端 data.json 秒取最新已抓取数据（不现场刷新）
            fetchCloudData()
        case "refreshItems", "refresh":
            // 用户手动点「刷新软件」：现场抓取最近 90 天新增 app，完成后弹提示
            refreshItems(manual: true)
        case "refreshPasswords":
            // 用户手动点「刷新密码」：现场抓取全部网盘密码，完成后弹提示
            refreshPasswords(manual: true)
        case "getCached":
            emitCachedData()
        case "passwords":
            fetchAllPasswords()
        case "password":
            if let site = body["site"] as? String { fetchOnePassword(site: site) }
        case "open":
            if let url = body["url"] as? String, let u = URL(string: url) {
                DispatchQueue.main.async { UIApplication.shared.open(u, options: [:], completionHandler: nil) }
            }
        default: break
        }
    }

    // MARK: - HTTP
    private func request(_ url: String, method: String = "GET",
                         json: [String: Any]? = nil,
                         form: [String: String]? = nil,
                         headers: [String: String]? = nil,
                         completion: @escaping (Data?) -> Void) {
        guard let u = URL(string: url) else { completion(nil); return }
        var req = URLRequest(url: u)
        req.httpMethod = method
        req.setValue(ua, forHTTPHeaderField: "User-Agent")
        var h = headers ?? [:]
        var body: Data? = nil
        if let json = json {
            body = try? JSONSerialization.data(withJSONObject: json)
            h["Content-Type"] = "application/json"
        } else if let form = form {
            body = form.map { "\($0.key)=\($0.value.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? $0.value)" }
                        .joined(separator: "&").data(using: .utf8)
            h["Content-Type"] = "application/x-www-form-urlencoded"
        }
        for (k, v) in h { req.setValue(v, forHTTPHeaderField: k) }
        req.httpBody = body
        session.dataTask(with: req) { data, resp, err in
            if err != nil { completion(nil); return }
            if let http = resp as? HTTPURLResponse, http.statusCode >= 400 { completion(nil); return }
            completion(data)
        }.resume()
    }

    private func requestJSON(_ url: String, method: String = "GET",
                             json: [String: Any]? = nil,
                             headers: [String: String]? = nil,
                             completion: @escaping ([String: Any]?) -> Void) {
        request(url, method: method, json: json, headers: headers) { data in
            guard let d = data, let obj = try? JSONSerialization.jsonObject(with: d) as? [String: Any] else {
                completion(nil); return
            }
            completion(obj)
        }
    }

    private func callJS(_ fn: String, _ arg: String) {
        DispatchQueue.main.async { [weak self] in
            let safe = arg.replacingOccurrences(of: "\\", with: "\\\\")
                          .replacingOccurrences(of: "'", with: "\\'")
                          .replacingOccurrences(of: "\n", with: "\\n")
            self?.webView?.evaluateJavaScript("\(fn)('\(safe)')", completionHandler: nil)
        }
    }

    // MARK: - 密码
    private func currentMonth() -> String {
        let f = DateFormatter(); f.dateFormat = "yyyy-MM"; return f.string(from: Date())
    }
    /// 最近 90 天窗口起始日期（含）
    private let windowDays = 90
    private func sinceDateString() -> String {
        let d = Calendar.current.date(byAdding: .day, value: -windowDays, to: Date()) ?? Date()
        let f = DateFormatter(); f.dateFormat = "yyyy-MM-dd"; return f.string(from: d)
    }
    private func nowString() -> String {
        let f = DateFormatter(); f.dateFormat = "yyyy-MM-dd HH:mm:ss"; return f.string(from: Date())
    }

    /// 最近一次 00:05 的时间点（北京时间语义：本地时区每日 00:05 为刷新界）
    private func lastRefreshBoundary() -> Date {
        let cal = Calendar.current
        let now = Date()
        var comps = cal.dateComponents([.year, .month, .day], from: now)
        comps.hour = 0; comps.minute = 5; comps.second = 0
        guard var boundary = cal.date(from: comps) else { return now }
        if boundary > now {
            boundary = cal.date(byAdding: .day, value: -1, to: boundary) ?? now
        }
        return boundary
    }

    /// 判断是否需要自动刷新：无缓存，或缓存时间早于最近的 00:05 界
    private func needAutoRefresh() -> Bool {
        guard let t = defaults.object(forKey: cacheTimeKey) as? Date else { return true }
        return t < lastRefreshBoundary()
    }

    /// 读取缓存并通过回调发给 JS（秒开）
    private func emitCachedData() {
        guard let s = defaults.string(forKey: cacheDataKey), !s.isEmpty else { return }
        callJS("window.onNativeData", s)
        if let t = defaults.object(forKey: cacheTimeKey) as? Date {
            let f = DateFormatter(); f.dateFormat = "yyyy-MM-dd HH:mm:ss"
            callJS("window.onCacheTime", f.string(from: t))
        }
    }

    /// App 打开时秒取云端 data.json（每日 00:05 由 Actions 刷新），失败回退本地缓存。
    /// 不现场刷新——现场抓取只在用户点刷新按钮时通过 refreshAll 触发。
    private func fetchCloudData() {
        let url = "https://raw.githubusercontent.com/weer2/IPA/main/data.json?t=\(Int(Date().timeIntervalSince1970))"
        request(url, headers: ["Cache-Control": "no-cache"]) { [weak self] data in
            guard let self = self, let d = data,
                  let obj = try? JSONSerialization.jsonObject(with: d) as? [String: Any],
                  let sites = obj["sites"] as? [[String: Any]], !sites.isEmpty else {
                self?.emitCachedData()
                return
            }
            // 云端数据可用：写入本地缓存并展示
            if let s = String(data: d, encoding: .utf8) {
                self.defaults.set(s, forKey: self.cacheDataKey)
                self.defaults.set(Date(), forKey: self.cacheTimeKey)
            }
            self.callJS("window.onNativeData", String(data: d, encoding: .utf8) ?? "{}")
            self.callJS("window.onCloudOK", obj["updated_at"] as? String ?? "")
        }
    }

    /// 刷新完成回调（manual=true 时 JS 弹"刷新完成"提示）
    private func notifyRefreshDone(manual: Bool, count: Int, kind: String = "items") {
        let obj: [String: Any] = ["manual": manual, "count": count, "kind": kind, "at": nowString()]
        if let d = try? JSONSerialization.data(withJSONObject: obj),
           let s = String(data: d, encoding: .utf8) {
            callJS("window.onRefreshDone", s)
        }
    }
    private func notifyRefreshFailed(kind: String, reason: String) {
        let obj: [String: Any] = ["kind": kind, "reason": reason, "at": nowString()]
        if let d = try? JSONSerialization.data(withJSONObject: obj),
           let s = String(data: d, encoding: .utf8) {
            callJS("window.onRefreshFailed", s)
        }
    }

    private func fetchOnePassword(site: String) {
        if let fixed = fixedPW[site] {
            emitPassword(site: site, password: fixed.0, note: fixed.1)
            return
        }
        switch site {
        case "gfm.zgios.cn": fetchGFM { [weak self] in self?.emitPassword(site: site, password: $0, note: "服务端周期生成 / 约每3天轮换") }
        case "pan.qlam.cc": fetchQLAM { [weak self] in self?.emitPassword(site: site, password: $0, note: "后端接口 / 每日轮换") }
        case "alist.5-6.vip": fetch56 { [weak self] in self?.emitPassword(site: site, password: $0, note: "密码接口 / 每日轮换") }
        default: emitPassword(site: site, password: nil, note: "")
        }
    }

    private func emitPassword(site: String, password: String?, note: String) {
        let obj: [String: Any] = ["site": site, "password": password ?? NSNull(),
                                  "note": note, "at": nowString()]
        if let d = try? JSONSerialization.data(withJSONObject: obj),
           let s = String(data: d, encoding: .utf8) { callJS("window.onNativePasswordOne", s) }
    }

    private func fetchAllPasswords() {
        let group = DispatchGroup()
        var result: [[String: Any]] = []
        let lock = NSLock()
        for site in sites {
            group.enter()
            DispatchQueue.global().async { [weak self] in
                guard let self = self else { group.leave(); return }
                if let fixed = self.fixedPW[site] {
                    lock.lock()
                    result.append(["site": site, "password": fixed.0 ?? NSNull(),
                                   "note": fixed.1, "at": self.nowString()])
                    lock.unlock(); group.leave(); return
                }
                let sem = DispatchSemaphore(value: 0)
                var pw: String? = nil
                var note = ""
                switch site {
                case "gfm.zgios.cn":
                    self.fetchGFM { pw = $0; note = "服务端周期生成 / 约每3天轮换"; sem.signal() }
                case "pan.qlam.cc":
                    self.fetchQLAM { pw = $0; note = "后端接口 / 每日轮换"; sem.signal() }
                case "alist.5-6.vip":
                    self.fetch56 { pw = $0; note = "密码接口 / 每日轮换"; sem.signal() }
                default: sem.signal()
                }
                _ = sem.wait(timeout: .now() + 18)
                lock.lock()
                result.append(["site": site, "password": pw ?? NSNull(), "note": note, "at": self.nowString()])
                lock.unlock()
                group.leave()
            }
        }
        group.notify(queue: .global()) { [weak self] in
            let ordered = self?.sites.compactMap { s in result.first { ($0["site"] as? String) == s } } ?? result
            if let d = try? JSONSerialization.data(withJSONObject: ordered),
               let str = String(data: d, encoding: .utf8) { self?.callJS("window.onNativePasswords", str) }
        }
    }

    private func fetchGFM(completion: @escaping (String?) -> Void) {
        let base = "https://xinsu.pgbug.com/backend/admin.php"
        request(base, method: "POST", form: ["login_key": "hanjiajia520"]) { [weak self] _ in
            self?.request(base) { data in
                guard let d = data, let html = String(data: d, encoding: .utf8) else { completion(nil); return }
                let pat = "id=\"curPwd\"[^>]*>\\s*([^<\\s]+)\\s*<"
                let m = RegexMatch.first(pat, in: html)
                completion(m)
            }
        }
    }

    private func fetchQLAM(completion: @escaping (String?) -> Void) {
        request("https://pan.qlam.cc/") { [weak self] data in
            guard let d = data, let html = String(data: d, encoding: .utf8),
                  let api = RegexMatch.first("const\\s+API_URL\\s*=\\s*[\"']([^\"']+)[\"']", in: html) else {
                completion(nil); return
            }
            let sep = api.contains("?") ? "&" : "?"
            self?.requestJSON(api + sep + "t=\(Int(Date().timeIntervalSince1970 * 1000))",
                              headers: ["Referer": "https://pan.qlam.cc/"]) { obj in
                completion(obj?["password"] as? String)
            }
        }
    }

    private func fetch56(completion: @escaping (String?) -> Void) {
        request("https://alist.5-6.vip/") { [weak self] data in
            guard let d = data, let html = String(data: d, encoding: .utf8),
                  var api = RegexMatch.first("var PWD_URL=\"([^\"]+)\"", in: html) else {
                completion(nil); return
            }
            if api.hasPrefix("/") { api = "https://alist.5-6.vip" + api }
            self?.requestJSON(api + "&t=\(Int(Date().timeIntervalSince1970 * 1000))") { obj in
                completion(obj?["password"] as? String)
            }
        }
    }

    // MARK: - 文件列举
    private func listDir(site: String, path: String,
                         completion: @escaping ([String: Any]?) -> Void) {
        let body: [String: Any] = ["path": path, "password": "", "page": 1,
                                   "per_page": 0, "refresh": false]
        requestJSON("https://\(site)/api/fs/list", method: "POST", json: body,
                    headers: ["Content-Type": "application/json"], completion: completion)
    }

    private func crawl(site: String, since: String, completion: @escaping ([[String: Any]], Int) -> Void) {
        var visited = Set<String>()
        var items: [[String: Any]] = []
        var frontier: [(String, Int)] = [("/", 0)]
        let maxDirs = 900, depthCap = 4
        let lock = NSLock()

        while !frontier.isEmpty && visited.count < maxDirs {
            let batch = Array(frontier.prefix(8))
            frontier = Array(frontier.dropFirst(8))
            let group = DispatchGroup()
            var local: [(String, Int, [String: Any]?)] = []
            for (p, d) in batch {
                group.enter()
                listDir(site: site, path: p) { j in
                    lock.lock(); local.append((p, d, j)); lock.unlock(); group.leave()
                }
            }
            group.wait()
            for (path, depth, j) in local {
                if visited.contains(path) { continue }
                visited.insert(path)
                guard let json = j, let code = json["code"] as? Int, code == 200,
                      let data = json["data"] as? [String: Any],
                      let content = data["content"] as? [[String: Any]] else { continue }
                for x in content {
                    let name = x["name"] as? String ?? ""
                    let full = path == "/" ? "/\(name)" : "\(path)/\(name)"
                    let mod = ((x["modified"] as? String) ?? "").prefix(10)
                    let isDir = x["is_dir"] as? Bool ?? false
                    if isDir {
                        if depth < depthCap { frontier.append((full, depth + 1)) }
                    } else if !mod.isEmpty && String(mod) >= since {
                        let encoded = full.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? full
                        items.append([
                            "name": name, "date": String(mod), "path": full,
                            "url": "https://\(site)/d/" + encoded,
                            "size": x["size"] ?? NSNull()
                        ])
                    }
                }
            }
        }
        items.sort { a, b in
            let da = a["date"] as? String ?? "", db = b["date"] as? String ?? ""
            if da == db { return (a["name"] as? String ?? "") > (b["name"] as? String ?? "") }
            return da > db
        }
        completion(items, visited.count)
    }

    /// 从本地缓存读取现有站点（用于密码通道复用，避免刷新软件时重复抓密码）
    private func cachedSites() -> [[String: Any]] {
        guard let s = defaults.string(forKey: cacheDataKey),
              let d = s.data(using: .utf8),
              let obj = try? JSONSerialization.jsonObject(with: d) as? [String: Any],
              let arr = obj["sites"] as? [[String: Any]] else { return [] }
        return arr
    }

    /// 通道一：刷新软件列表（最近 90 天新增），密码沿用当前值
    private func refreshItems(manual: Bool = true) {
        let since = sinceDateString()
        let cached = cachedSites()
        let passwordOf: (String) -> (String?, String) = { site in
            guard let s = cached.first(where: { ($0["site"] as? String) == site }) else { return (nil, "") }
            return (s["password"] as? String, (s["password_note"] as? String) ?? "")
        }
        let group = DispatchGroup()
        let lock = NSLock()
        var siteResults: [[String: Any]] = []
        for site in sites {
            group.enter()
            DispatchQueue.global().async { [weak self] in
                guard let self = self else { group.leave(); return }
                self.crawl(site: site, since: since) { items, ndirs in
                    let p = passwordOf(site)
                    lock.lock()
                    siteResults.append([
                        "site": site, "name": self.names[site] ?? site,
                        "homepage": "https://\(site)/",
                        "password": p.0 ?? NSNull(), "password_note": p.1,
                        "count": items.count, "items": items, "dirs_scanned": ndirs
                    ])
                    lock.unlock(); group.leave()
                }
            }
        }
        group.notify(queue: .global()) { [weak self] in
            guard let self = self else { return }
            let ordered = self.sites.compactMap { s in siteResults.first { ($0["site"] as? String) == s } }
            let now = self.nowString()
            let obj: [String: Any] = [
                "updated_at": now, "password_updated_at": now,
                "month": self.currentMonth(), "window_days": self.windowDays,
                "since": since, "period_label": "最近90天新增", "sites": ordered
            ]
            if let d = try? JSONSerialization.data(withJSONObject: obj),
               let str = String(data: d, encoding: .utf8) {
                self.defaults.set(str, forKey: self.cacheDataKey)
                self.defaults.set(Date(), forKey: self.cacheTimeKey)
                self.callJS("window.onNativeData", str)
                let total = ordered.reduce(0) { $0 + (($1["count"] as? Int) ?? 0) }
                self.notifyRefreshDone(manual: manual, count: total, kind: "items")
            } else {
                self.notifyRefreshFailed(kind: "items", reason: "数据组装失败")
            }
        }
    }

    /// 通道二：刷新网盘密码，软件列表沿用缓存不变
    private func refreshPasswords(manual: Bool = true) {
        fetchAllPasswordsInto { [weak self] map in
            guard let self = self else { return }
            var sites = self.cachedSites()
            var got = 0
            for i in sites.indices {
                guard let site = sites[i]["site"] as? String, let p = map[site] else { continue }
                sites[i]["password"] = p.0 ?? NSNull()
                sites[i]["password_note"] = p.1
                if p.0 != nil { got += 1 }
            }
            let now = self.nowString()
            var obj: [String: Any] = ["password_updated_at": now, "sites": sites]
            if let cachedStr = self.defaults.string(forKey: self.cacheDataKey),
               let cdata = cachedStr.data(using: .utf8),
               let cobj0 = (try? JSONSerialization.jsonObject(with: cdata)) as? [String: Any] {
                var cobj = cobj0
                cobj["password_updated_at"] = now
                cobj["sites"] = sites
                obj = cobj
            }
            if let d = try? JSONSerialization.data(withJSONObject: obj),
               let str = String(data: d, encoding: .utf8) {
                self.defaults.set(str, forKey: self.cacheDataKey)
                self.defaults.set(Date(), forKey: self.cacheTimeKey)
                self.callJS("window.onNativeData", str)
                self.notifyRefreshDone(manual: manual, count: got, kind: "passwords")
            } else {
                self.notifyRefreshFailed(kind: "passwords", reason: "数据组装失败")
            }
        }
    }

    private func fetchAllPasswordsInto(completion: @escaping ([String: (String?, String)]) -> Void) {
        // 同步拉取全部密码（供 refreshAll 组装数据）
        var result: [String: (String?, String)] = [:]
        let group = DispatchGroup()
        let resLock = NSLock()
        for site in sites {
            group.enter()
            DispatchQueue.global().async { [weak self] in
                guard let self = self else { group.leave(); return }
                if let f = self.fixedPW[site] {
                    resLock.lock(); result[site] = f; resLock.unlock(); group.leave(); return
                }
                let sem = DispatchSemaphore(value: 0)
                var pw: String? = nil
                switch site {
                case "gfm.zgios.cn": self.fetchGFM { pw = $0; sem.signal() }
                case "pan.qlam.cc": self.fetchQLAM { pw = $0; sem.signal() }
                case "alist.5-6.vip": self.fetch56 { pw = $0; sem.signal() }
                default: sem.signal()
                }
                _ = sem.wait(timeout: .now() + 15)
                resLock.lock(); result[site] = (pw, ""); resLock.unlock()
                group.leave()
            }
        }
        group.notify(queue: .global()) { completion(result) }
    }
}

/// 轻量正则封装（NSRegularExpression）
private struct RegexMatch {
    static func first(_ pattern: String, in text: String) -> String? {
        guard let re = try? NSRegularExpression(pattern: pattern, options: []) else { return nil }
        let ns = text as NSString
        let range = NSRange(location: 0, length: ns.length)
        guard let m = re.firstMatch(in: text, options: [], range: range), m.numberOfRanges > 1 else { return nil }
        let r = m.range(at: 1)
        return r.location == NSNotFound ? nil : ns.substring(with: r)
    }
}
