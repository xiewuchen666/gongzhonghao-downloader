import Cocoa
import WebKit
import Darwin

// Owned, nonpersistent browser for the official public-account login page.
// Only mp.weixin.qq.com cookies are returned to the parent through its pipe.
final class LoginDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate, NSWindowDelegate {
    var window: NSWindow!
    var webView: WKWebView!
    var finished = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        if !CommandLine.arguments.contains("--stdout") && Bundle.main.object(forInfoDictionaryKey: "DevelopmentSessionSocket") == nil {
            let alert = NSAlert()
            alert.messageText = "请从下载器中打开登录窗口"
            alert.runModal()
            NSApp.terminate(nil)
            return
        }
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        webView = WKWebView(frame: .zero, configuration: config)
        webView.navigationDelegate = self
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1050, height: 780),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.title = "公众号下载助手 · 微信公众平台登录（mp.weixin.qq.com）"
        window.contentView = webView
        window.delegate = self
        window.center()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        webView.load(URLRequest(url: URL(string: "https://mp.weixin.qq.com/")!))
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        guard !finished, let url = webView.url, url.scheme == "https",
              url.host == "mp.weixin.qq.com",
              let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
              let token = parts.queryItems?.first(where: { $0.name == "token" })?.value,
              let numericToken = UInt64(token), numericToken > 0 else { return }
        webView.configuration.websiteDataStore.httpCookieStore.getAllCookies { cookies in
            let selected = cookies.filter { cookie in
                let domain = cookie.domain.trimmingCharacters(in: CharacterSet(charactersIn: "."))
                return domain == "mp.weixin.qq.com"
            }
            guard selected.contains(where: { $0.name == "slave_sid" }) else { return }
            let values = selected.map { cookie -> [String: Any] in
                return ["name": cookie.name, "value": cookie.value,
                        "domain": cookie.domain, "path": cookie.path, "secure": cookie.isSecure]
            }
            self.complete(["token": token, "cookies": values])
        }
    }

    func windowWillClose(_ notification: Notification) {
        if !finished { complete(["cancelled": true]) }
    }

    func complete(_ result: [String: Any]) {
        guard !finished else { return }
        finished = true
        guard let data = try? JSONSerialization.data(withJSONObject: result) else {
            NSApp.terminate(nil)
            return
        }
        if !CommandLine.arguments.contains("--stdout"),
           let socketPath = Bundle.main.object(forInfoDictionaryKey: "DevelopmentSessionSocket") as? String {
            // Optional local development IPC. No TCP server and no disk session.
            let fd = socket(AF_UNIX, SOCK_STREAM, 0)
            var address = sockaddr_un()
            address.sun_family = sa_family_t(AF_UNIX)
            let bytes = Array(socketPath.utf8CString)
            let capacity = MemoryLayout.size(ofValue: address.sun_path)
            if bytes.count <= capacity && fd >= 0 {
                withUnsafeMutableBytes(of: &address.sun_path) { memory in
                    for (i, byte) in bytes.enumerated() { memory[i] = UInt8(bitPattern: byte) }
                }
                let connected = withUnsafePointer(to: &address) { pointer in
                    pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                        connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
                    }
                }
                if connected == 0 {
                    data.withUnsafeBytes { buffer in
                        var sent = 0
                        while sent < data.count {
                            let count = Darwin.write(fd, buffer.baseAddress!.advanced(by: sent), data.count - sent)
                            if count <= 0 { break }
                            sent += count
                        }
                    }
                }
            }
            if fd >= 0 { close(fd) }
        } else {
            FileHandle.standardOutput.write(data)
            FileHandle.standardOutput.write(Data([10]))
        }
        NSApp.terminate(nil)
    }
}

let application = NSApplication.shared
let delegate = LoginDelegate()
application.delegate = delegate
application.setActivationPolicy(.regular)
application.run()
