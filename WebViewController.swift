import UIKit
import WebKit

class WebViewController: UIViewController, WKNavigationDelegate, WKUIDelegate {

    var webView: WKWebView!
    var activity = UIActivityIndicatorView(style: .medium)
    var bridge: NativeBridge!

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = UIColor(red: 0.949, green: 0.957, blue: 0.973, alpha: 1) // #f2f4f8

        let config = WKWebViewConfiguration()
        config.preferences.setValue(true, forKey: "allowFileAccessFromFileURLs")

        // 注入 JS：window.open 改为通知原生，由原生决定用系统浏览器打开（保证 IPA 下载可用）
        let patch = WKUserScript(source: """
            window.open = function(u){
                if(u){
                    try{ window.webkit.messageHandlers.ipaBridge.postMessage({action:'open',url:String(u)}); }
                    catch(e){ window.location.href = u; }
                }
                return null;
            };
        """, injectionTime: .atDocumentStart, forMainFrameOnly: false)

        let cc = WKUserContentController()
        cc.addUserScript(patch)
        bridge = NativeBridge()
        bridge.controller = self
        // ipaBridge 承载数据读取/下载/外链打开
        cc.add(bridge, name: "ipaBridge")
        // openLink 单独通道，避免与抓取消息混淆
        cc.add(OpenLinkHandler(controller: self), name: "openLink")
        config.userContentController = cc

        webView = WKWebView(frame: .zero, configuration: config)
        bridge.webView = webView
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.translatesAutoresizingMaskIntoConstraints = false
        webView.scrollView.contentInsetAdjustmentBehavior = .always
        webView.allowsBackForwardNavigationGestures = true
        view.addSubview(webView)

        activity.translatesAutoresizingMaskIntoConstraints = false
        activity.hidesWhenStopped = true
        view.addSubview(activity)

        NSLayoutConstraint.activate([
            webView.topAnchor.constraint(equalTo: view.topAnchor),
            webView.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            webView.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            webView.bottomAnchor.constraint(equalTo: view.bottomAnchor),
            activity.centerXAnchor.constraint(equalTo: view.centerXAnchor),
            activity.centerYAnchor.constraint(equalTo: view.centerYAnchor),
        ])

        if let url = Bundle.main.url(forResource: "index", withExtension: "html") {
            webView.loadFileURL(url, allowingReadAccessTo: url.deletingLastPathComponent())
        }
    }

    func openExternally(_ urlString: String) {
        guard let u = URL(string: urlString) else { return }
        DispatchQueue.main.async {
            UIApplication.shared.open(u, options: [:], completionHandler: nil)
        }
    }

    func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
        activity.startAnimating()
    }
    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        activity.stopAnimating()
    }
    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        activity.stopAnimating()
    }
    // 兜底：点击链接产生的 http/https 导航交给系统浏览器
    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if let u = navigationAction.request.url, let scheme = u.scheme,
           (scheme == "http" || scheme == "https"),
           navigationAction.navigationType == .linkActivated {
            UIApplication.shared.open(u, options: [:], completionHandler: nil)
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }
}

/// 处理 window.open 转发来的外链打开请求
private class OpenLinkHandler: NSObject, WKScriptMessageHandler {
    weak var controller: WebViewController?
    init(controller: WebViewController) { self.controller = controller }
    func userContentController(_ userContentController: WKUserContentController,
                               didReceive message: WKScriptMessage) {
        guard let b = message.body as? [String: Any], let url = b["url"] as? String else { return }
        controller?.openExternally(url)
    }
}
