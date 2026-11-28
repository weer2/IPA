import Foundation
import WebKit
import UIKit

/// 原生桥接：JS 通过 window.webkit.messageHandlers.ipaBridge.postMessage 调用。
/// 数据全部来自云端 data.json（每日 00:05 由 Actions 刷新），App 打开秒取，无手动刷新。
/// 下载：点击时实时请求 /api/fs/get 拿 raw_url，用原生 URLSession 下载到本地后
/// 通过系统分享面板交给「文件」App —— 不经过 Safari，规避下载域名的安全警告。
class NativeBridge: NSObject, WKScriptMessageHandler {

    weak var webView: WKWebView?
    weak var controller: UIViewController?

    private let cacheDataKey = "ipa_cached_data"
    private let cacheTimeKey = "ipa_cached_at"
    private let defaults = UserDefaults.standard

    private let ua = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15"
    private let sites = [
        "gfm.zgios.cn", "alist.aifengzhushou.cn", "pan.yeziku.cn", "ios.lewsky.top",
        "pan.qlam.cc", "pan.iossq.top", "wp.iosqh.top", "pan.iosi.vip",
        "alist.jiejingfan.vip", "alist.5-6.vip", "share.nyxz166.com"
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

    // MARK: - JS 消息入口
    func userContentController(_ userContentController: WKUserContentController,
                               didReceive message: WKScriptMessage) {
        guard let body = message.body as? [String: Any], let action = body["action"] as? String else { return }
        switch action {
        case "getData":
            fetchCloudData()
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
        DispatchQueue.main.async { [weak self] in
            let safe = arg.replacingOccurrences(of: "\\", with: "\\\\")
                          .replacingOccurrences(of: "'", with: "\\'")
                          .replacingOccurrences(of: "\n", with: "\\n")
            self?.webView?.evaluateJavaScript("\(fn)('\(safe)')", completionHandler: nil)
        }
    }

    // MARK: - 云端数据
    private func nowString() -> String {
        let f = DateFormatter(); f.dateFormat = "yyyy-MM-dd HH:mm:ss"; return f.string(from: Date())
    }
    private func emitCachedData() {
        guard let s = defaults.string(forKey: cacheDataKey), !s.isEmpty else { return }
        callJS("window.onNativeData", s)
        if let t = defaults.object(forKey: cacheTimeKey) as? Date {
            let f = DateFormatter(); f.dateFormat = "yyyy-MM-dd HH:mm:ss"
            callJS("window.onCacheTime", f.string(from: t))
        }
    }
    /// App 打开：秒取云端 data.json（每日 00:05 刷新），失败回退本地缓存。
    private func fetchCloudData() {
        let url = "https://raw.githubusercontent.com/weer2/IPA/main/data.json?t=\(Int(Date().timeIntervalSince1970))"
        var req = URLRequest(url: URL(string: url)!)
        req.setValue("no-cache", forHTTPHeaderField: "Cache-Control")
        session.dataTask(with: req) { [weak self] data, _, err in
            guard let self = self else { return }
            guard err == nil, let d = data,
                  let obj = (try? JSONSerialization.jsonObject(with: d)) as? [String: Any],
                  let sites = obj["sites"] as? [[String: Any]], !sites.isEmpty else {
                self.emitCachedData(); return
            }
            if let s = String(data: d, encoding: .utf8) {
                self.defaults.set(s, forKey: self.cacheDataKey)
                self.defaults.set(Date(), forKey: self.cacheTimeKey)
                self.callJS("window.onNativeData", s)
            }
            self.callJS("window.onCloudOK", obj["updated_at"] as? String ?? "")
            self.fetchCloudSideStore()
        }.resume()
    }

    /// 云端侧载源 sidestore.json（每日 00:05 与网盘数据一同刷新）
    private func fetchCloudSideStore() {
        let url = "https://raw.githubusercontent.com/weer2/IPA/main/sidestore.json?t=\(Int(Date().timeIntervalSince1970))"
        var req = URLRequest(url: URL(string: url)!)
        req.setValue("no-cache", forHTTPHeaderField: "Cache-Control")
        session.dataTask(with: req) { [weak self] data, _, _ in
            guard let self = self, let d = data,
                  let obj = (try? JSONSerialization.jsonObject(with: d)) as? [String: Any],
                  (obj["apps"] as? [[String: Any]]) != nil else { return }
            if let s = String(data: d, encoding: .utf8) {
                self.defaults.set(s, forKey: "ipa_cached_sidestore")
                self.callJS("window.onSideStore", s)
            }
        }.resume()
    }

    // MARK: - 密码（详情页打开时实时取单站）
    private func fetchOnePassword(site: String) {
        if let fixed = fixedPW[site] {
            emitPassword(site: site, password: fixed.0, note: fixed.1); return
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
        for site in sites { fetchOnePassword(site: site) }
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

    // MARK: - 下载（实时直链 + 原生下载 + 系统分享，规避 Safari 标记域名）
    private func downloadFile(site: String, path: String, name: String) {
        callJS("window.onDownloadStart", name)
        let body: [String: Any] = ["path": path, "password": ""]
        requestJSON("https://\(site)/api/fs/get", method: "POST", json: body,
                    headers: ["Content-Type": "application/json"]) { [weak self] obj in
            guard let self = self else { return }
            guard let obj = obj, let code = obj["code"] as? Int, code == 200,
                  let data = obj["data"] as? [String: Any],
                  let raw = data["raw_url"] as? String,
                  let url = URL(string: raw) else {
                self.callJS("window.onDownloadError", "无法获取下载直链（可能需要密码）")
                return
            }
            let task = self.downloadSession.downloadTask(with: url) { tmp, resp, err in
                guard let tmp = tmp, err == nil else {
                    self.callJS("window.onDownloadError", err?.localizedDescription ?? "下载失败")
                    return
                }
                if let http = resp as? HTTPURLResponse, http.statusCode >= 400 {
                    self.callJS("window.onDownloadError", "HTTP \(http.statusCode)")
                    return
                }
                let docs = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
                let safeName = (name as NSString).lastPathComponent
                let dest = docs.appendingPathComponent(safeName)
                try? FileManager.default.removeItem(at: dest)
                do {
                    try FileManager.default.moveItem(at: tmp, to: dest)
                } catch {
                    self.callJS("window.onDownloadError", error.localizedDescription)
                    return
                }
                DispatchQueue.main.async {
                    self.callJS("window.onDownloadDone", safeName)
                    let avc = UIActivityViewController(activityItems: [dest], applicationActivities: nil)
                    avc.popoverPresentationController?.sourceView = self.webView
                    self.controller?.present(avc, animated: true, completion: nil)
                }
            }
            task.resume()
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
}
