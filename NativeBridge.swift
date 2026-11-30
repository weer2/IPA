import Foundation
import WebKit
import UIKit

/// 原生桥接：JS 通过 window.webkit.messageHandlers.ipaBridge.postMessage 调用。
/// 数据策略（增量同步）：打开秒显本地缓存 -> 拉 manifest.json 对账 ->
/// 仅下载变化的 base.json / delta.json / passwords.json -> 合并为本地完整数据并分片注入 WebView。
/// 下载：点击时实时请求 /api/fs/get 拿 raw_url，用原生 URLSession 下载到本地后
/// 通过系统分享面板交给「文件」App —— 不经过 Safari，规避下载域名的安全警告。
class NativeBridge: NSObject, WKScriptMessageHandler, URLSessionDownloadDelegate {

    weak var webView: WKWebView?
    weak var controller: UIViewController?

    /// 下载进度回调节流（仅 taskDescription 以 appfile| 开头的下载任务上报）
    private final class ProgressBox: @unchecked Sendable { var value: Int = -1 }
    private let lastDlPct = ProgressBox()
    private var lastDlEmitAt: TimeInterval = 0
    /// 纯 delegate 模式下按 taskIdentifier 保存结果，支持并发且不串任务
    private var dlMoved: [Int: String] = [:]
    private var dlError: [Int: String] = [:]
    /// 取消下载：会话代次 + 锁。每次开始/取消递增，使在途回调失效，避免取消后弹出错误或分享
    private let dlStateLock = NSLock()
    private var dlGeneration: Int = 0
    private var dlTaskGen: [Int: Int] = [:]          // taskIdentifier -> 所属代次
    private var activeFetchTask: URLSessionTask?     // 取直链的 dataTask（可取消）
    /// base.json 带进度下载（taskDescription == "syncbase|..."）
    private var syncBaseCompletion: (([String: Any]?) -> Void)?
    private var syncBaseObj: [String: Any]?
    private var syncBaseLastPct: Int = -1
    private var pwTimer: Timer?

    private let cacheTimeKey = "ipa_cached_at"
    private let baseIdKey = "ipa_base_id"
    private let deltaAtKey = "ipa_delta_at"
    private let pwAtKey = "ipa_pw_at"
    private let defaults = UserDefaults.standard
    private let cloudBase = "https://raw.githubusercontent.com/weer2/IPA/main/"

    private let ua = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15"
    private let sites = [
        "gfm.zgios.cn", "alist.aifengzhushou.cn", "pan.yeziku.cn", "ios.lewsky.top",
        "pan.qlam.cc", "wp.iosqh.top", "pan.iosi.vip",
        "alist.jiejingfan.vip", "alist.5-6.vip", "share.nyxz166.com",
        "pan.iosku.top", "pan.xyyh.xyz", "pan.drophere.info", "pan.v200dd.top",
        "pan.wxazf.com", "pan.puaaa.cn", "wp.sha0p.cn",
        "pan.586226.xyz"
    ]
    private let fixedPW: [String: (String?, String)] = [
        "alist.aifengzhushou.cn": ("9999", "前端硬编码 / 固定"),
        "pan.yeziku.cn": ("79326", "前端硬编码 / 固定"),
        "alist.jiejingfan.vip": ("0000", "前端硬编码 / 固定"),
        "wp.iosqh.top": (nil, "会员专区为后端目录密码 / 根目录公开"),
        "pan.iosi.vip": (nil, "未发现密码门 / 直接访问"),
        "share.nyxz166.com": (nil, "未发现密码门 / 直接访问"),
    ]
    private let session: URLSession = {
        let cfg = URLSessionConfiguration.default
        cfg.timeoutIntervalForRequest = 12
        cfg.timeoutIntervalForResource = 20
        cfg.urlCache = nil
        cfg.httpCookieStorage = HTTPCookieStorage.shared
        cfg.httpCookieAcceptPolicy = .always
        return URLSession(configuration: cfg)
    }()
    private lazy var downloadSession: URLSession = {
        let cfg = URLSessionConfiguration.default
        cfg.timeoutIntervalForRequest = 60
        cfg.timeoutIntervalForResource = 3600
        cfg.urlCache = nil
        return URLSession(configuration: cfg)
    }()
    /// 仅用于 App 文件下载：带 delegate 才能拿到真实进度
    private lazy var fileSession: URLSession = {
        let cfg = URLSessionConfiguration.default
        cfg.timeoutIntervalForRequest = 60
        cfg.timeoutIntervalForResource = 3600
        cfg.urlCache = nil
        return URLSession(configuration: cfg, delegate: self, delegateQueue: nil)
    }()

    // MARK: - JS 消息入口
    func userContentController(_ userContentController: WKUserContentController,
                               didReceive message: WKScriptMessage) {
        guard let body = message.body as? [String: Any], let action = body["action"] as? String else { return }
        switch action {
        case "getData":
            syncAll(force: false)
        case "refreshData":
            syncAll(force: true)
        case "refreshPasswords":
            syncPasswords(force: true)
        case "passwords":
            fetchAllPasswords()
        case "password":
            if let site = body["site"] as? String { fetchOnePassword(site: site) }
        case "download":
            if let site = body["site"] as? String,
               let path = body["path"] as? String {
                let name = (body["name"] as? String) ?? (path as NSString).lastPathComponent
                downloadFile(site: site, path: path, name: name)
            }
        case "cancelDownload":
            cancelActiveDownloads()
        case "open":
            if let url = body["url"] as? String, let u = URL(string: url) {
                DispatchQueue.main.async { UIApplication.shared.open(u, options: [:], completionHandler: nil) }
            }
        default: break
        }
    }

    // MARK: - HTTP 基础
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

    private func callJS(_ fn: String, _ arg: String) {
        // jsLiteral 已返回带引号的字面量（'...'），外层不可再加引号，
        // 否则生成 fn(''arg'') 这种非法 JS，evaluateJavaScript 会静默失败。
        let code = "\(fn)(\(jsLiteral(arg)))"
        evalJS(code)
        #if DEBUG
        print("[bridge] \(fn) <- \(arg.prefix(80))")
        #endif
    }
    private func evalJS(_ code: String) {
        DispatchQueue.main.async { [weak self] in
            self?.webView?.evaluateJavaScript(code, completionHandler: nil)
        }
    }
    /// 构造安全的 JS 单引号字符串字面量（分片注入 4MB JSON 时必须逐字符转义）
    private func jsLiteral(_ s: String) -> String {
        var out = "'"
        for ch in s {
            switch ch {
            case "\\": out += "\\\\"
            case "'": out += "\\'"
            case "\n": out += "\\n"
            case "\r": out += "\\r"
            case "\u{2028}": out += "\\u2028"
            case "\u{2029}": out += "\\u2029"
            default: out.append(ch)
            }
        }
        return out + "'"
    }
    /// 把字典序列化成 JSON 字符串，作为 callJS 的参数（前端 JSON.parse 统一解析）
    private static func jsonArg(_ obj: [String: Any]) -> String {
        guard let d = try? JSONSerialization.data(withJSONObject: obj),
              let s = String(data: d, encoding: .utf8) else { return "{}" }
        return s
    }

    // MARK: - 云端对账与自动下载
    private func nowString() -> String {
        let f = DateFormatter(); f.dateFormat = "yyyy-MM-dd HH:mm:ss"; return f.string(from: Date())
    }
    private func dataFileURL() -> URL {
        let docs = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
        return docs.appendingPathComponent("ipa_data.json")
    }
    /// 分片注入：避免 WKWebView evaluateJavaScript 超长字符串被静默丢弃
    private func deliverChunks(_ s: String) {
        let step = 100_000
        var parts: [String] = []
        var idx = s.startIndex
        while idx < s.endIndex {
            let end = s.index(idx, offsetBy: step, limitedBy: s.endIndex) ?? s.endIndex
            parts.append(String(s[idx..<end]))
            idx = end
        }
        let n = parts.count
        for (i, part) in parts.enumerated() {
            evalJS("window.__pushDataChunk(\(jsLiteral(part)),\(i),\(n))")
        }
    }
    private func emitCachedFile() {
        let f = dataFileURL()
        guard FileManager.default.fileExists(atPath: f.path),
              let s = try? String(contentsOf: f, encoding: .utf8), !s.isEmpty else { return }
        deliverChunks(s)
        if let t = defaults.object(forKey: cacheTimeKey) as? Date {
            let fmt = DateFormatter(); fmt.dateFormat = "yyyy-MM-dd HH:mm:ss"
            callJS("window.onCacheTime", fmt.string(from: t))
        }
        let at = defaults.string(forKey: deltaAtKey) ?? ""
        if !at.isEmpty { callJS("window.onCloudOK", at) }
    }

    // MARK: - 增量同步：manifest 清单驱动，只下载变化的文件
    /// 通用：拉取云端 JSON 文件（manifest / base / delta / passwords）
    private func fetchCloudJSON(_ name: String, completion: @escaping ([String: Any]?) -> Void) {
        let ts = Int(Date().timeIntervalSince1970)
        guard let url = URL(string: "\(cloudBase)\(name)?t=\(ts)") else { completion(nil); return }
        var req = URLRequest(url: url)
        req.setValue("no-cache", forHTTPHeaderField: "Cache-Control")
        session.dataTask(with: req) { data, resp, err in
            guard let d = data, err == nil,
                  let http = resp as? HTTPURLResponse, http.statusCode < 400,
                  let obj = (try? JSONSerialization.jsonObject(with: d)) as? [String: Any]
            else { completion(nil); return }
            completion(obj)
        }.resume()
    }

    /// base.json 体积较大（约 8MB），改用 fileSession 下载以拿到真实进度。
    /// 纯 delegate 模式：进度在 didWriteData 上报，落盘在 didFinish 落盘，
    /// 收口（成功 JSON / 失败）在 didCompleteWithError 里回调 completion。
    private func fetchBaseWithProgress(_ completion: @escaping ([String: Any]?) -> Void) {
        let ts = Int(Date().timeIntervalSince1970)
        guard let url = URL(string: "\(cloudBase)base.json?t=\(ts)") else { completion(nil); return }
        var req = URLRequest(url: url)
        req.setValue("no-cache", forHTTPHeaderField: "Cache-Control")
        syncBaseCompletion = completion
        syncBaseObj = nil
        syncBaseLastPct = -1
        callJS("window.onSyncProgress", Self.jsonArg(["phase": "start", "pct": 0, "mb": 0, "total": -1]))
        let task = fileSession.downloadTask(with: req)
        task.taskDescription = "syncbase|base.json"
        task.resume()
    }

    /// 启动定时器：每 4 小时后台刷新一次密码（与服务端 4h 工作流双保险）
    private func startPasswordTimer() {
        guard pwTimer == nil else { return }
        pwTimer = Timer.scheduledTimer(withTimeInterval: 4 * 3600, repeats: true) { [weak self] _ in
            self?.syncPasswords(force: true)
        }
    }

    /// 把下载到的分片合并进本地完整缓存（base→tree, delta→items/count, pw→密码）
    private func applyParts(base: [String: Any]?, delta: [String: Any]?, pw: [String: Any]?) {
        let f = dataFileURL()
        var full: [String: Any] = [:]
        if let d = try? Data(contentsOf: f),
           let obj = (try? JSONSerialization.jsonObject(with: d)) as? [String: Any] {
            full = obj
        }
        var sites = full["sites"] as? [[String: Any]] ?? []

        func indexOf(_ site: String) -> Int? {
            sites.firstIndex { ($0["site"] as? String) == site }
        }
        func ensure(_ site: String) -> Int {
            if let i = indexOf(site) { return i }
            sites.append(["site": site])
            return sites.count - 1
        }
        func assign(_ k: String, _ v: Any?, _ i: Int) {
            if let v = v, !(v is NSNull) { sites[i][k] = v }
        }

        if let base = base, let arr = base["sites"] as? [[String: Any]] {
            for b in arr {
                guard let site = b["site"] as? String else { continue }
                let idx = ensure(site)
                for k in ["name", "homepage", "tree", "dirs_scanned"] { assign(k, b[k], idx) }
            }
        }
        if let delta = delta, let arr = delta["sites"] as? [[String: Any]] {
            for d in arr {
                guard let site = d["site"] as? String else { continue }
                let idx = ensure(site)
                for k in ["count", "items", "errors", "total_files"] { assign(k, d[k], idx) }
            }
            for k in ["updated_at", "since", "period_label", "window_days", "report", "password_updated_at"] {
                if let v = delta[k], !(v is NSNull) { full[k] = v }
            }
        }
        if let pw = pw, let arr = pw["passwords"] as? [[String: Any]] {
            for p in arr {
                guard let site = p["site"] as? String else { continue }
                let idx = ensure(site)
                assign("password", p["password"], idx)
                assign("password_note", p["note"], idx)
            }
            if let at = pw["password_at"] as? String { full["password_updated_at"] = at }
        }

        full["sites"] = sites
        if let data = try? JSONSerialization.data(withJSONObject: full),
           let str = String(data: data, encoding: .utf8) {
            try? data.write(to: f)
            deliverChunks(str)
        }
    }

    /// 总同步：秒显缓存 → 拉 manifest → 只下变化的分片 → 合并注入
    private func syncAll(force: Bool) {
        startPasswordTimer()
        emitCachedFile()
        fetchCloudJSON("manifest.json") { [weak self] mf in
            guard let self = self else { return }
            guard let mf = mf else {
                self.callJS("window.onCloudOK", self.defaults.string(forKey: self.deltaAtKey) ?? "")
                return
            }
            let rBase = mf["base_id"] as? String ?? ""
            let rDelta = mf["delta_at"] as? String ?? ""
            let rPw = mf["password_at"] as? String ?? ""
            var st = mf
            st["updated_at"] = rDelta
            let cachedBase = self.defaults.string(forKey: self.baseIdKey) ?? ""
            let cachedDelta = self.defaults.string(forKey: self.deltaAtKey) ?? ""
            let cachedPw = self.defaults.string(forKey: self.pwAtKey) ?? ""
            let needBase = force || cachedBase.isEmpty || cachedBase != rBase
            let needDelta = force || cachedDelta.isEmpty || cachedDelta != rDelta
            let needPw = force || cachedPw.isEmpty || cachedPw != rPw
            st["need_update"] = needBase || needDelta || needPw
            if let sd = try? JSONSerialization.data(withJSONObject: st),
               let ss = String(data: sd, encoding: .utf8) {
                self.callJS("window.onCloudStatus", ss)
            }
            if !needBase && !needDelta && !needPw {
                self.callJS("window.onCloudOK", rDelta)
                return
            }
            let group = DispatchGroup()
            var baseObj: [String: Any]?
            var deltaObj: [String: Any]?
            var pwObj: [String: Any]?
            if needBase {
                group.enter()
                self.fetchBaseWithProgress { baseObj = $0; group.leave() }
            }
            if needDelta {
                group.enter()
                self.fetchCloudJSON("delta.json") { deltaObj = $0; group.leave() }
            }
            if needPw {
                group.enter()
                self.fetchCloudJSON("passwords.json") { pwObj = $0; group.leave() }
            }
            group.notify(queue: .global()) { [weak self] in
                guard let self = self else { return }
                if baseObj != nil || deltaObj != nil || pwObj != nil {
                    self.applyParts(base: baseObj, delta: deltaObj, pw: pwObj)
                }
                if baseObj != nil { self.defaults.set(rBase, forKey: self.baseIdKey) }
                if deltaObj != nil {
                    self.defaults.set(rDelta, forKey: self.deltaAtKey)
                    self.defaults.set(Date(), forKey: self.cacheTimeKey)
                }
                if pwObj != nil { self.defaults.set(rPw, forKey: self.pwAtKey) }
                self.callJS("window.onCloudOK", rDelta)
            }
        }
    }

    /// 手动刷新密码：拉 passwords.json → 合并 → 通知前端刷新角标
    private func syncPasswords(force: Bool) {
        fetchCloudJSON("passwords.json") { [weak self] pw in
            guard let self = self else { return }
            guard let pw = pw, let arr = pw["passwords"] as? [[String: Any]] else {
                self.callJS("window.onRefreshDone", "密码刷新失败，请重试")
                return
            }
            self.applyParts(base: nil, delta: nil, pw: pw)
            if let at = pw["password_at"] as? String { self.defaults.set(at, forKey: self.pwAtKey) }
            if let sd = try? JSONSerialization.data(withJSONObject: arr),
               let ss = String(data: sd, encoding: .utf8) {
                self.callJS("window.onNativePasswords", ss)
            }
            self.callJS("window.onRefreshDone", "密码已更新至最新")
        }
    }

    // MARK: - 密码（详情页打开时实时取单站）
    private func fetchOnePassword(site: String) {
        if let fixed = fixedPW[site] {
            emitPassword(site: site, password: fixed.0, note: fixed.1); return
        }
        switch site {
        case "gfm.zgios.cn": fetchGFM { [weak self] in self?.emitPassword(site: site, password: $0, note: "服务端周期生成 / 约每3天轮换") }
        case "pan.qlam.cc": fetchQLAM { [weak self] in self?.emitPassword(site: site, password: $0, note: "后端接口 / 每日轮换") }
        case "ios.lewsky.top":
            fetchHomePW(site, pattern: "let\\s+password\\s*=\\s*[\"']([^\"']+)[\"']") { [weak self] in
                self?.emitPassword(site: site, password: $0, note: "前端硬编码 / 站方不定时更新")
            }
        case "alist.5-6.vip": fetch56 { [weak self] in self?.emitPassword(site: site, password: $0, note: "密码接口 / 每日轮换") }
        case "wp.sha0p.cn": fetchSHA0P { [weak self] in
                self?.emitPassword(site: site, password: $0 ?? "056796", note: "前端 correctPassword 覆盖值 / 站方更新")
            }
        default: emitPassword(site: site, password: nil, note: "")
        }
    }
    /// DaPeng网盘：pageConfig.correctPassword 会被 DOMContentLoaded 覆盖，须取最后一次赋值
    private func fetchSHA0P(completion: @escaping (String?) -> Void) {
        request("https://wp.sha0p.cn/") { data in
            guard let d = data, let html = String(data: d, encoding: .utf8) else { completion(nil); return }
            let assigns = RegexMatch.all("pageConfig\\.correctPassword\\s*=\\s*[\"']([^\"']+)[\"']", in: html)
            if let last = assigns.last { completion(last); return }
            let anyAssign = RegexMatch.all("correctPassword\\s*=\\s*[\"']([^\"']+)[\"']", in: html)
            if let last = anyAssign.last { completion(last); return }
            completion(RegexMatch.first("correctPassword\\s*:\\s*[\"']([^\"']+)[\"']", in: html))
        }
    }
    private func emitPassword(site: String, password: String?, note: String) {
        let obj: [String: Any] = ["site": site, "password": password ?? NSNull(),
                                  "note": note, "at": nowString()]
        if let d = try? JSONSerialization.data(withJSONObject: obj),
           let s = String(data: d, encoding: .utf8) { callJS("window.onNativePasswordOne", s) }
    }
    private func fetchAllPasswords() {
        for site in sites { fetchOnePassword(site: site) }
    }
    private func fetchHomePW(_ site: String, pattern: String, completion: @escaping (String?) -> Void) {
        request("https://\(site)/") { data in
            guard let d = data, let html = String(data: d, encoding: .utf8) else { completion(nil); return }
            completion(RegexMatch.first(pattern, in: html))
        }
    }
    private func fetchGFM(completion: @escaping (String?) -> Void) {
        let base = "https://xinsu.pgbug.com/backend/admin.php"
        request(base, method: "POST", form: ["login_key": "hanjiajia520"]) { [weak self] _ in
            self?.request(base) { data in
                guard let d = data, let html = String(data: d, encoding: .utf8) else { completion(nil); return }
                completion(RegexMatch.first("id=\"curPwd\"[^>]*>\\s*([^<\\s]+)\\s*<", in: html))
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
    private func requestJSON(_ url: String, method: String = "GET",
                             json: [String: Any]? = nil,
                             headers: [String: String]? = nil,
                             completion: @escaping ([String: Any]?) -> Void) {
        request(url, method: method, json: json, headers: headers) { data in
            guard let d = data,
                  let obj = (try? JSONSerialization.jsonObject(with: d)) as? [String: Any] else {
                completion(nil); return
            }
            completion(obj)
        }
    }

    // MARK: - 下载（实时直链 + 原生下载 + 进度回调 + 详细报错 + 系统分享）
    private func downloadFile(site: String, path: String, name: String) {
        // 每次发起新下载递增代次：旧任务（含在途的取直链请求）即使回调也会被作废，
        // 保证"取消"后不会弹出陈旧的错误或分享面板。
        dlStateLock.lock(); dlGeneration += 1; let gen = dlGeneration; dlStateLock.unlock()
        activeFetchTask = nil
        callJS("window.onDownloadStart", name)
        let body: [String: Any] = ["path": path, "password": ""]
        guard let apiURL = URL(string: "https://\(site)/api/fs/get") else {
            callJS("window.onDownloadError", "下载接口地址无效")
            return
        }
        var req = URLRequest(url: apiURL)
        req.httpMethod = "POST"
        req.setValue(ua, forHTTPHeaderField: "User-Agent")
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        // 用带引用的 dataTask，取消时可立即中断取直链阶段
        let fetch = session.dataTask(with: req) { [weak self] data, resp, err in
            guard let self = self else { return }
            // 已被取消或被新下载取代：静默丢弃
            self.dlStateLock.lock(); let alive = (gen == self.dlGeneration); self.dlStateLock.unlock()
            guard alive else { return }
            if err != nil {
                self.callJS("window.onDownloadError", "无法连接网盘服务器")
                return
            }
            if let http = resp as? HTTPURLResponse, http.statusCode >= 400 {
                self.callJS("window.onDownloadError", self.httpError(http.statusCode))
                return
            }
            guard let data = data,
                  let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
                self.callJS("window.onDownloadError", "无法连接网盘服务器")
                return
            }
            if let code = obj["code"] as? Int, code != 200 {
                let msg = (obj["message"] as? String) ?? "服务器返回 \(code)"
                self.callJS("window.onDownloadError", "直链获取失败：\(msg)")
                return
            }
            guard let d = obj["data"] as? [String: Any],
                  let raw = d["raw_url"] as? String, !raw.isEmpty,
                  let url = URL(string: raw),
                  let scheme = url.scheme?.lowercased(), scheme == "http" || scheme == "https" else {
                self.callJS("window.onDownloadError", "下载链接无效或需要密码")
                return
            }
            // 再次确认未取消（取直链期间用户可能点了 ×）
            self.dlStateLock.lock(); let stillAlive = (gen == self.dlGeneration); self.dlStateLock.unlock()
            guard stillAlive else { return }
            let safeName = (name as NSString).lastPathComponent
            self.lastDlPct.value = -1
            self.lastDlEmitAt = 0
            // 纯 delegate 模式：不能传 completion handler，否则 didFinish/didWriteData 被系统抑制
            let task = self.fileSession.downloadTask(with: url)
            task.taskDescription = "appfile|\(safeName)"
            self.dlStateLock.lock()
            self.dlTaskGen[task.taskIdentifier] = gen
            self.dlStateLock.unlock()
            task.resume()
        }
        activeFetchTask = fetch
        fetch.resume()
    }

    /// 取消所有进行中的下载（取直链 + 文件下载），使在途回调失效并通知前端
    private func cancelActiveDownloads() {
        dlStateLock.lock(); dlGeneration += 1; dlStateLock.unlock()
        activeFetchTask?.cancel()
        activeFetchTask = nil
        fileSession.getAllTasks { [weak self] tasks in
            guard let self = self else { return }
            for t in tasks {
                if let desc = t.taskDescription, desc.hasPrefix("appfile|") { t.cancel() }
            }
            self.dlStateLock.lock()
            self.dlTaskGen.removeAll()
            self.dlMoved.removeAll()
            self.dlError.removeAll()
            self.dlStateLock.unlock()
        }
        self.lastDlPct.value = -1
        callJS("window.onDownloadCancelled", "")
    }

    /// 判断某下载任务是否仍属于当前有效代次（取消/被取代后为 false）
    private func isDownloadAlive(_ tid: Int) -> Bool {
        dlStateLock.lock(); defer { dlStateLock.unlock() }
        guard let g = dlTaskGen[tid] else { return false }
        return g == dlGeneration
    }

    // MARK: - URLSessionDownloadDelegate：真实下载进度 + 文件落盘（纯 delegate，含 base 同步）
    func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask,
                    didWriteData bytesWritten: Int64, totalBytesWritten: Int64,
                    totalBytesExpectedToWrite: Int64) {
        guard let desc = downloadTask.taskDescription else { return }
        // Content-Length 未知（totalBytesExpectedToWrite <= 0，CDN 常见）时用已下载字节估算进度，
        // 保证进度回调持续触发，否则前端会误判"无响应/停滞"。
        let pct: Int
        if totalBytesExpectedToWrite > 0 {
            pct = Int(Double(totalBytesWritten) / Double(totalBytesExpectedToWrite) * 100)
        } else {
            pct = min(95, Int(totalBytesWritten / (1024 * 1024)) + 1)
        }
        let writtenMB = Double(totalBytesWritten) / 1024 / 1024
        let totalMB = totalBytesExpectedToWrite > 0 ? Double(totalBytesExpectedToWrite) / 1024 / 1024 : -1
        if desc.hasPrefix("syncbase|") {
            guard pct != syncBaseLastPct else { return }
            syncBaseLastPct = pct
            let obj: [String: Any] = ["pct": pct, "mb": writtenMB, "total": totalMB, "phase": "base"]
            callJS("window.onSyncProgress", Self.jsonArg(obj))
        } else if desc.hasPrefix("appfile|") {
            guard isDownloadAlive(downloadTask.taskIdentifier) else { return }
            // 按时间节流（每 0.15s 一次），不按百分比奇偶过滤：
            // 大文件百分比跳变慢、未知总长小文件 pct 恒为1 都会被奇偶过滤导致进度条不动。
            let now = Date().timeIntervalSince1970
            guard now - lastDlEmitAt >= 0.15 || pct >= 100 else { return }
            lastDlPct.value = pct
            lastDlEmitAt = now
            let obj: [String: Any] = ["pct": pct, "mb": writtenMB, "total": totalMB, "phase": "download"]
            callJS("window.onDownloadProgress", Self.jsonArg(obj))
        }
    }

    func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask,
                    didFinishDownloadingTo location: URL) {
        guard let desc = downloadTask.taskDescription else { return }
        let tid = downloadTask.taskIdentifier
        if desc.hasPrefix("syncbase|") {
            // base.json 落盘：直接读成 JSON 对象，交给 didComplete 收口
            if let http = downloadTask.response as? HTTPURLResponse, http.statusCode >= 400 {
                dlError[tid] = httpError(http.statusCode)
                return
            }
            if let d = try? Data(contentsOf: location),
               let obj = (try? JSONSerialization.jsonObject(with: d)) as? [String: Any] {
                syncBaseObj = obj
            } else {
                dlError[tid] = "目录数据下载内容无效"
            }
            return
        }
        guard desc.hasPrefix("appfile|"), isDownloadAlive(tid) else { return }
        if let http = downloadTask.response as? HTTPURLResponse, http.statusCode >= 400 {
            var detail = ""
            if let text = try? String(contentsOf: location, encoding: .utf8) {
                let clean = text
                    .replacingOccurrences(of: "<[^>]+>", with: " ", options: .regularExpression)
                    .replacingOccurrences(of: "\\s+", with: " ", options: .regularExpression)
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                if !clean.isEmpty { detail = " · \(String(clean.prefix(60)))" }
            }
            dlError[tid] = httpError(http.statusCode) + detail
            return
        }
        let size = (try? FileManager.default.attributesOfItem(atPath: location.path)[.size] as? NSNumber)?.intValue ?? 0
        if size == 0 {
            dlError[tid] = "下载内容为空，链接可能已失效"
            return
        }
        let safeName = String(desc.dropFirst("appfile|".count))
        let docs = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
        let dest = docs.appendingPathComponent(safeName)
        try? FileManager.default.removeItem(at: dest)
        do {
            try FileManager.default.moveItem(at: location, to: dest)
            dlMoved[tid] = safeName
        } catch {
            dlError[tid] = "文件保存失败：\(error.localizedDescription)"
        }
    }

    /// 纯 delegate 模式的收口：成功/失败都在这里回调，替代被抑制的 completion handler
    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        guard let desc = task.taskDescription else { return }
        let tid = task.taskIdentifier
        if desc.hasPrefix("syncbase|") {
            let obj = error == nil ? syncBaseObj : nil
            let comp = syncBaseCompletion
            syncBaseCompletion = nil
            syncBaseObj = nil
            dlError.removeValue(forKey: tid)
            callJS("window.onSyncProgress", Self.jsonArg(["phase": "done", "pct": 100, "mb": 0, "total": -1]))
            comp?(obj)
            return
        }
        guard desc.hasPrefix("appfile|") else { return }
        // 用户取消或已被新下载取代：在途回调静默作废，不弹错误、不分享
        guard isDownloadAlive(tid) else {
            dlMoved.removeValue(forKey: tid); dlError.removeValue(forKey: tid)
            dlTaskGen.removeValue(forKey: tid)
            return
        }
        if let err = error {
            // 取消动作本身触发的 NSURLErrorCancelled 不再当作失败上报
            let cancelled = (err as? URLError)?.code == .cancelled
            if !cancelled { callJS("window.onDownloadError", err.localizedDescription) }
            dlMoved.removeValue(forKey: tid); dlError.removeValue(forKey: tid)
            dlTaskGen.removeValue(forKey: tid)
            return
        }
        if let msg = dlError.removeValue(forKey: tid) {
            callJS("window.onDownloadError", msg)
            dlMoved.removeValue(forKey: tid)
            dlTaskGen.removeValue(forKey: tid)
            return
        }
        guard let moved = dlMoved.removeValue(forKey: tid) else {
            callJS("window.onDownloadError", "文件保存失败")
            dlTaskGen.removeValue(forKey: tid)
            return
        }
        dlTaskGen.removeValue(forKey: tid)
        callJS("window.onDownloadProgress", "100")
        callJS("window.onDownloadDone", moved)
        let docs = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
        let dest = docs.appendingPathComponent(moved)
        DispatchQueue.main.async { [weak self] in
            let avc = UIActivityViewController(activityItems: [dest], applicationActivities: nil)
            avc.popoverPresentationController?.sourceView = self?.webView
            self?.controller?.present(avc, animated: true, completion: nil)
        }
    }

    private func httpError(_ code: Int) -> String {
        switch code {
        case 401: return "需要登录或密码（HTTP 401）"
        case 403: return "服务器拒绝访问（HTTP 403）"
        case 404: return "文件不存在或链接已失效（HTTP 404）"
        case 408: return "下载超时（HTTP 408）"
        case 429: return "请求过于频繁（HTTP 429）"
        case 456: return "站点拒绝了当前网络（HTTP 456）"
        case 500...599: return "服务器错误（HTTP \(code)）"
        default: return "HTTP \(code)"
        }
    }
}

/// 轻量正则封装
private struct RegexMatch {
    static func first(_ pattern: String, in text: String) -> String? {
        guard let re = try? NSRegularExpression(pattern: pattern, options: []) else { return nil }
        let ns = text as NSString
        let range = NSRange(location: 0, length: ns.length)
        guard let m = re.firstMatch(in: text, options: [], range: range), m.numberOfRanges > 1 else { return nil }
        let r = m.range(at: 1)
        return r.location == NSNotFound ? nil : ns.substring(with: r)
    }
    static func all(_ pattern: String, in text: String) -> [String] {
        guard let re = try? NSRegularExpression(pattern: pattern, options: []) else { return [] }
        let ns = text as NSString
        let range = NSRange(location: 0, length: ns.length)
        return re.matches(in: text, options: [], range: range).compactMap { m in
            guard m.numberOfRanges > 1 else { return nil }
            let r = m.range(at: 1)
            return r.location == NSNotFound ? nil : ns.substring(with: r)
        }
    }
}
