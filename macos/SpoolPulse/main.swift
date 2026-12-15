// SpoolPulse — yerel macOS kabuğu (AppKit + WKWebView + menü çubuğu göstergesi).
// Unofficial open-source filament & print tracker for Bambu Lab printers.
// Sunucu: LaunchAgent "com.bambu-tracker.server" → http://127.0.0.1:8000
// (Etiket eski adından kalmıştır; mevcut kurulumlar yeniden yapılandırma gerektirmez.)
import AppKit
import WebKit

// MARK: - Sabitler

let kBase = URL(string: "http://127.0.0.1:8000/")!
let kHealthURL = URL(string: "http://127.0.0.1:8000/api/health")!
let kStatusURL = URL(string: "http://127.0.0.1:8000/api/status")!
let kAgentLabel = "com.bambu-tracker.server"
let kAppName = "SpoolPulse"
let kInk950 = NSColor(srgbRed: 0x0A / 255, green: 0x0B / 255, blue: 0x0D / 255, alpha: 1)

func isLocalApp(_ url: URL?) -> Bool {
    guard let url = url, let host = url.host else { return false }
    return (host == "127.0.0.1" || host == "localhost") && url.port == 8000
}

// MARK: - Sunucu (LaunchAgent) yönetimi

enum Server {
    static var plistPath: String { NSHomeDirectory() + "/Library/LaunchAgents/\(kAgentLabel).plist" }
    static var target: String { "gui/\(getuid())/\(kAgentLabel)" }
    static var domain: String { "gui/\(getuid())" }
    /// Proje klasörü: LaunchAgent plist'indeki WorkingDirectory (yoksa ~/bambu-tracker).
    static var projectDir: URL {
        if let data = FileManager.default.contents(atPath: plistPath),
           let plist = (try? PropertyListSerialization.propertyList(from: data, format: nil)) as? [String: Any],
           let dir = plist["WorkingDirectory"] as? String, !dir.isEmpty {
            return URL(fileURLWithPath: dir)
        }
        return URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("bambu-tracker")
    }
    static var logsDir: URL { projectDir.appendingPathComponent("logs") }
    static var isInstalled: Bool { FileManager.default.fileExists(atPath: plistPath) }

    @discardableResult
    static func launchctl(_ args: [String]) -> Int32 {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/launchctl")
        p.arguments = args
        p.standardOutput = FileHandle.nullDevice
        p.standardError = FileHandle.nullDevice
        do { try p.run() } catch { return -1 }
        p.waitUntilExit()
        return p.terminationStatus
    }

    /// Servis yüklü değilse yükler; yüklüyse (durmuşsa) başlatır.
    static func ensureRunning() {
        guard isInstalled else { return }
        DispatchQueue.global(qos: .userInitiated).async {
            if launchctl(["print", target]) != 0 {
                launchctl(["bootstrap", domain, plistPath])
            }
            launchctl(["kickstart", target])
        }
    }

    /// Sunucuyu zorla yeniden başlatır.
    static func restart() {
        guard isInstalled else { return }
        DispatchQueue.global(qos: .userInitiated).async {
            if launchctl(["print", target]) != 0 {
                launchctl(["bootstrap", domain, plistPath])
            } else {
                launchctl(["kickstart", "-k", target])
            }
        }
    }

    static let session: URLSession = {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 2.5
        cfg.timeoutIntervalForResource = 4
        cfg.requestCachePolicy = .reloadIgnoringLocalCacheData
        return URLSession(configuration: cfg)
    }()

    static func checkHealth(_ done: @escaping (Bool) -> Void) {
        session.dataTask(with: kHealthURL) { _, resp, _ in
            let ok = (resp as? HTTPURLResponse)?.statusCode == 200
            DispatchQueue.main.async { done(ok) }
        }.resume()
    }

    static func fetchStatus(_ done: @escaping ([String: Any]?) -> Void) {
        session.dataTask(with: kStatusURL) { data, resp, _ in
            var obj: [String: Any]?
            if (resp as? HTTPURLResponse)?.statusCode == 200, let data = data {
                obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
            }
            DispatchQueue.main.async { done(obj) }
        }.resume()
    }
}

// MARK: - Yükleniyor ekranı

enum Splash {
    /// Uygulama paketindeki logo (sunucu kapalıyken de gösterilebilsin diye data URI)
    static let logoDataURI: String = {
        guard let url = Bundle.main.url(forResource: "logo", withExtension: "png"),
              let data = try? Data(contentsOf: url) else { return "" }
        return "data:image/png;base64," + data.base64EncodedString()
    }()

    static func html(title: String, detail: String, failed: Bool) -> String {
        let spinner = failed ? "" : "<div class=\"spin\"></div>"
        let buttons = failed ? """
          <div class="btns">
            <button onclick="window.webkit.messageHandlers.splash.postMessage('retry')">Tekrar Dene</button>
            <button class="sec" onclick="window.webkit.messageHandlers.splash.postMessage('logs')">Logları Aç</button>
          </div>
        """ : ""
        return """
        <!doctype html><html lang="tr"><head><meta charset="utf-8">
        <style>
          html,body{height:100%;margin:0;background:#0a0b0d;color:#e4e4e7;
            font:14px -apple-system,BlinkMacSystemFont,"SF Pro Text",sans-serif;-webkit-user-select:none;cursor:default}
          .wrap{height:100%;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:18px}
          .logo{width:72px;height:72px;filter:drop-shadow(0 10px 24px rgba(14,116,224,.35))}
          h1{font-size:17px;font-weight:600;margin:0;color:#fff}
          p{margin:0;color:#a1a1aa;max-width:420px;text-align:center;line-height:1.5}
          .spin{width:22px;height:22px;border-radius:50%;border:3px solid rgba(255,255,255,.08);
            border-top-color:#1d8cf0;animation:r .8s linear infinite}
          @keyframes r{to{transform:rotate(360deg)}}
          .btns{display:flex;gap:10px;margin-top:6px}
          button{font:inherit;border:0;border-radius:10px;padding:8px 16px;background:#1d7fe0;color:#fff;cursor:pointer}
          button:hover{background:#176fc6} button.sec{background:#1a1d22;border:1px solid rgba(255,255,255,.1)}
          button.sec:hover{background:#252930}
        </style></head><body><div class="wrap">
          <img class="logo" src="\(logoDataURI)" alt="">
          <h1>\(title)</h1><p id="d">\(detail)</p>\(spinner)\(buttons)
        </div></body></html>
        """
    }
}

// MARK: - Ana pencere

final class MainWindowController: NSObject, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate,
    WKDownloadDelegate, WKScriptMessageHandler {

    let window: NSWindow
    let webView: WKWebView
    private var waitTimer: Timer?
    private var waitStarted = Date()
    private(set) var showingSplash = false
    private var downloadTargets: [ObjectIdentifier: URL] = [:]

    override init() {
        let cfg = WKWebViewConfiguration()
        cfg.websiteDataStore = .default()
        cfg.preferences.javaScriptCanOpenWindowsAutomatically = true
        cfg.applicationNameForUserAgent = "SpoolPulseMac/1.1"
        let ucc = WKUserContentController()
        cfg.userContentController = ucc

        webView = WKWebView(frame: .zero, configuration: cfg)
        webView.setValue(false, forKey: "drawsBackground")
        webView.underPageBackgroundColor = kInk950
        webView.allowsBackForwardNavigationGestures = false
        webView.allowsMagnification = true
        if #available(macOS 13.3, *) { webView.isInspectable = true }

        window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 1360, height: 880),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered, defer: false)
        super.init()

        ucc.add(self, name: "splash")

        window.title = kAppName
        window.appearance = NSAppearance(named: .darkAqua)
        window.titlebarAppearsTransparent = true
        window.backgroundColor = kInk950
        window.minSize = NSSize(width: 820, height: 560)
        window.isReleasedWhenClosed = false
        window.tabbingMode = .disallowed
        window.contentView = webView
        window.delegate = self
        window.center()
        window.setFrameAutosaveName("SpoolPulseMain")

        webView.navigationDelegate = self
        webView.uiDelegate = self
    }

    // Pencereyi göster / öne getir
    func show() {
        if window.isMiniaturized { window.deminiaturize(nil) }
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    // MARK: Yükleme akışı

    func start() {
        Server.checkHealth { [weak self] ok in
            guard let self = self else { return }
            if ok { self.loadApp() } else { self.waitForServer(trigger: true) }
        }
    }

    func loadApp() {
        stopWaiting()
        showingSplash = false
        webView.load(URLRequest(url: kBase))
    }

    func showSplash(title: String, detail: String, failed: Bool = false) {
        showingSplash = true
        webView.loadHTMLString(Splash.html(title: title, detail: detail, failed: failed), baseURL: nil)
    }

    /// Sunucu ayağa kalkana kadar yükleniyor ekranı göster; gerekirse servisi tetikle.
    func waitForServer(trigger: Bool, restarting: Bool = false) {
        guard Server.isInstalled else {
            showSplash(title: "Arka plan servisi kurulu değil",
                       detail: "~/Library/LaunchAgents/\(kAgentLabel).plist bulunamadı. "
                           + "Kurmak için proje klasöründe <b>macos/install-app.sh</b> çalıştırın.",
                       failed: true)
            return
        }
        if waitTimer != nil { return }
        showSplash(title: restarting ? "Sunucu yeniden başlatılıyor…" : "SpoolPulse başlatılıyor…",
                   detail: "Yerel sunucu (127.0.0.1:8000) hazırlanıyor.")
        if trigger { Server.ensureRunning() }
        waitStarted = Date()
        waitTimer = Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { [weak self] _ in
            guard let self = self else { return }
            Server.checkHealth { ok in
                guard self.waitTimer != nil else { return }
                if ok {
                    self.loadApp()
                } else if Date().timeIntervalSince(self.waitStarted) > 45 {
                    self.stopWaiting()
                    self.showSplash(title: "Sunucuya ulaşılamadı",
                                    detail: "Arka plan servisi 45 saniyede yanıt vermedi. Ayrıntılar için "
                                        + "logs/server.err.log dosyasına bakın.",
                                    failed: true)
                } else if Int(Date().timeIntervalSince(self.waitStarted) * 2) % 10 == 0 {
                    Server.ensureRunning()   // ~5 sn'de bir yeniden tetikle
                }
            }
        }
    }

    private func stopWaiting() {
        waitTimer?.invalidate()
        waitTimer = nil
    }

    @objc func reload(_ sender: Any?) {
        if showingSplash || webView.url == nil || !isLocalApp(webView.url) {
            stopWaiting(); start()
        } else {
            webView.reload()
        }
    }

    @objc func reloadFromOrigin(_ sender: Any?) {
        if showingSplash { reload(sender) } else { webView.reloadFromOrigin() }
    }

    @objc func zoomIn(_ sender: Any?) { webView.pageZoom = min(webView.pageZoom + 0.1, 2.0) }
    @objc func zoomOut(_ sender: Any?) { webView.pageZoom = max(webView.pageZoom - 0.1, 0.5) }
    @objc func zoomReset(_ sender: Any?) { webView.pageZoom = 1.0 }

    // MARK: NSWindowDelegate — kırmızı çarpı uygulamayı kapatmaz, pencereyi gizler

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        sender.orderOut(nil)
        return false
    }

    // MARK: WKScriptMessageHandler (yükleniyor ekranı butonları)

    func userContentController(_ ucc: WKUserContentController, didReceive message: WKScriptMessage) {
        switch message.body as? String {
        case "retry": stopWaiting(); waitForServer(trigger: true)
        case "logs": NSWorkspace.shared.open(Server.logsDir)
        default: break
        }
    }

    // MARK: WKNavigationDelegate

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if action.shouldPerformDownload { decisionHandler(.download); return }
        guard let url = action.request.url else { decisionHandler(.cancel); return }
        let scheme = url.scheme?.lowercased() ?? ""

        if scheme == "about" || scheme == "data" || scheme == "blob" || isLocalApp(url) {
            decisionHandler(.allow)
            return
        }
        // Alt çerçeveler (iframe) serbest
        if let frame = action.targetFrame, !frame.isMainFrame {
            decisionHandler(.allow)
            return
        }
        // Sayfa dışına bırakılan dosyalar (file://) pencereyi değiştirmesin
        if scheme == "file" { decisionHandler(.cancel); return }
        // Dış bağlantılar varsayılan tarayıcıda açılsın
        if scheme == "http" || scheme == "https" || scheme == "mailto" {
            NSWorkspace.shared.open(url)
        }
        decisionHandler(.cancel)
    }

    func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        if let http = response.response as? HTTPURLResponse,
           let cd = http.value(forHTTPHeaderField: "Content-Disposition"),
           cd.lowercased().hasPrefix("attachment") {
            decisionHandler(.download)
            return
        }
        decisionHandler(response.canShowMIMEType ? .allow : .download)
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        handleLoadError(error)
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        handleLoadError(error)
    }

    private func handleLoadError(_ error: Error) {
        let e = error as NSError
        // İptal / indirmeye dönüşen gezinmeler hata değildir
        if e.domain == NSURLErrorDomain && e.code == NSURLErrorCancelled { return }
        if e.domain == "WebKitErrorDomain" && (e.code == 102 || e.code == 101) { return }
        if e.domain == NSURLErrorDomain {
            waitForServer(trigger: true)
        }
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        reload(nil)
    }

    // MARK: WKUIDelegate

    /// <input type="file"> için dosya seçme penceresi
    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.canChooseDirectories = parameters.allowsDirectories
        panel.canChooseFiles = true
        panel.resolvesAliases = true
        panel.message = "Yüklenecek dosyayı seçin"
        panel.prompt = "Yükle"
        panel.beginSheetModal(for: window) { resp in
            completionHandler(resp == .OK ? panel.urls : nil)
        }
    }

    /// target="_blank" / window.open
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = action.request.url {
            if isLocalApp(url) { webView.load(action.request) } else { NSWorkspace.shared.open(url) }
        }
        return nil
    }

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let a = NSAlert()
        a.messageText = message
        a.addButton(withTitle: "Tamam")
        a.beginSheetModal(for: window) { _ in completionHandler() }
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let a = NSAlert()
        a.messageText = message
        a.addButton(withTitle: "Tamam")
        a.addButton(withTitle: "Vazgeç")
        a.beginSheetModal(for: window) { r in completionHandler(r == .alertFirstButtonReturn) }
    }

    func webView(_ webView: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String,
                 defaultText: String?, initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping (String?) -> Void) {
        let a = NSAlert()
        a.messageText = prompt
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 280, height: 24))
        field.stringValue = defaultText ?? ""
        a.accessoryView = field
        a.addButton(withTitle: "Tamam")
        a.addButton(withTitle: "Vazgeç")
        a.beginSheetModal(for: window) { r in
            completionHandler(r == .alertFirstButtonReturn ? field.stringValue : nil)
        }
    }

    // MARK: WKDownloadDelegate — yedek indirme (SQLite / JSON)

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse,
                  suggestedFilename: String, completionHandler: @escaping (URL?) -> Void) {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = suggestedFilename
        panel.canCreateDirectories = true
        panel.directoryURL = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask).first
        panel.beginSheetModal(for: window) { [weak self] resp in
            guard resp == .OK, let url = panel.url else { completionHandler(nil); return }
            // Kayıt penceresi üzerine yazmayı zaten onayladı; WKDownload var olan dosyaya yazmaz.
            if FileManager.default.fileExists(atPath: url.path) {
                try? FileManager.default.removeItem(at: url)
            }
            self?.downloadTargets[ObjectIdentifier(download)] = url
            completionHandler(url)
        }
    }

    func downloadDidFinish(_ download: WKDownload) {
        guard let url = downloadTargets.removeValue(forKey: ObjectIdentifier(download)) else { return }
        // Dock'taki İndirilenler yığınını zıplat
        DistributedNotificationCenter.default().post(
            name: Notification.Name("com.apple.DownloadFileFinished"), object: url.path)
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        downloadTargets.removeValue(forKey: ObjectIdentifier(download))
        let a = NSAlert()
        a.alertStyle = .warning
        a.messageText = "İndirme başarısız"
        a.informativeText = error.localizedDescription
        a.beginSheetModal(for: window, completionHandler: nil)
    }
}

// MARK: - 3D yazıcı ikonları (menü çubuğu, şablon görüntü)

/// Web arayüzündeki SVG ikonlarla aynı geometri (24 birimlik ızgara), NSBezierPath ile.
/// `isTemplate = true`: macOS açık / koyu menü çubuğunda rengi kendisi ayarlar.
enum PrinterGlyph: String {
    case open       // açık kasa / bed slinger: A1, A1 mini, A2…
    case enclosed   // kapalı kasa CoreXY: X, P ve H serisi

    init(formFactor: String?) { self = PrinterGlyph(rawValue: formFactor ?? "") ?? .enclosed }

    func image(pointSize: CGFloat = 18) -> NSImage {
        let kind = self
        let img = NSImage(size: NSSize(width: pointSize, height: pointSize), flipped: true) { _ in
            let t = NSAffineTransform()
            t.scale(by: pointSize / 24)
            t.concat()
            NSColor.black.setStroke()
            NSColor.black.setFill()
            func stroke(_ p: NSBezierPath) {
                p.lineWidth = 1.75
                p.lineCapStyle = .round
                p.lineJoinStyle = .round
                p.stroke()
            }
            func rect(_ x: CGFloat, _ y: CGFloat, _ w: CGFloat, _ h: CGFloat, _ r: CGFloat) -> NSBezierPath {
                NSBezierPath(roundedRect: NSRect(x: x, y: y, width: w, height: h), xRadius: r, yRadius: r)
            }
            func line(_ x1: CGFloat, _ y1: CGFloat, _ x2: CGFloat, _ y2: CGFloat) -> NSBezierPath {
                let p = NSBezierPath()
                p.move(to: NSPoint(x: x1, y: y1))
                p.line(to: NSPoint(x: x2, y: y2))
                return p
            }
            switch kind {
            case .open:
                // köprü (gantry): iki dikme + üst kiriş
                let g = NSBezierPath()
                g.move(to: NSPoint(x: 5, y: 19))
                g.line(to: NSPoint(x: 5, y: 4.5))
                g.appendArc(from: NSPoint(x: 5, y: 3.5), to: NSPoint(x: 6, y: 3.5), radius: 1)
                g.line(to: NSPoint(x: 18, y: 3.5))
                g.appendArc(from: NSPoint(x: 19, y: 3.5), to: NSPoint(x: 19, y: 4.5), radius: 1)
                g.line(to: NSPoint(x: 19, y: 19))
                stroke(g)
                stroke(line(5, 9.5, 19, 9.5))          // X ekseni
                rect(10, 8, 4, 4.5, 0.8).fill()        // baskı kafası
                stroke(line(12, 12.5, 12, 13.8))       // nozul
                stroke(line(7, 16.5, 17, 16.5))        // tabla
                stroke(rect(2.5, 19, 19, 2.5, 1))      // gövde
            case .enclosed:
                stroke(rect(3, 2.5, 18, 19, 2.2))      // kasa
                stroke(rect(5.75, 5.25, 12.5, 11.5, 1)) // ön kapak penceresi
                stroke(line(5.75, 8.25, 18.25, 8.25))  // CoreXY köprüsü
                rect(10.5, 7, 3, 2.75, 0.5).fill()     // baskı kafası
                stroke(line(12, 9.75, 12, 11))         // nozul
                stroke(line(8.25, 14, 15.75, 14))      // baskı tablası
                stroke(line(3, 19, 21, 19))            // alt panel
            }
            return true
        }
        img.isTemplate = true
        img.accessibilityDescription = kind == .open ? "Açık kasa 3D yazıcı" : "Kapalı kasa 3D yazıcı"
        return img
    }
}

// MARK: - Menü çubuğu göstergesi

final class StatusBarController: NSObject, NSMenuDelegate {
    private let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    private let menu = NSMenu()
    private var timer: Timer?
    private var status: [String: Any]?
    private var reachable = false
    weak var appDelegate: AppDelegate?

    private static let stateNames: [String: String] = [
        "RUNNING": "Yazdırılıyor", "PREPARE": "Hazırlanıyor", "SLICING": "Dilimleniyor",
        "PAUSE": "Duraklatıldı", "FINISH": "Tamamlandı", "FAILED": "Başarısız / İptal",
        "IDLE": "Boşta", "UNKNOWN": "Bilinmiyor",
    ]
    private static let connNames: [String: String] = [
        "connected": "Bağlı", "connecting": "Bağlanıyor…", "disconnected": "Bağlantı yok",
        "simulation": "Simülasyon Modu", "error": "Hata", "auth_error": "Yetki hatası",
    ]

    override init() {
        super.init()
        menu.delegate = self
        menu.autoenablesItems = false
        item.menu = menu
        if let b = item.button {
            b.font = NSFont.monospacedDigitSystemFont(ofSize: NSFont.systemFontSize, weight: .regular)
            b.imagePosition = .imageLeading
            b.toolTip = kAppName
        }
        render()
        rebuildMenu()
        poll()
        timer = Timer.scheduledTimer(withTimeInterval: 3, repeats: true) { [weak self] _ in self?.poll() }
        timer?.tolerance = 0.5
    }

    func poll() {
        Server.fetchStatus { [weak self] obj in
            guard let self = self else { return }
            self.reachable = obj != nil
            self.status = obj
            self.render()
            if self.menuIsOpen { self.rebuildMenu() }
        }
    }

    private var menuIsOpen = false

    private var gcodeState: String { (status?["gcode_state"] as? String)?.uppercased() ?? "UNKNOWN" }
    private var percent: Int {
        if let n = status?["percent"] as? NSNumber { return n.intValue }
        if let s = status?["percent"] as? String, let n = Int(s) { return n }
        return 0
    }
    private var isActive: Bool { ["RUNNING", "PREPARE", "SLICING", "PAUSE"].contains(gcodeState) }
    private var model: [String: Any]? { status?["model"] as? [String: Any] }
    private var glyph: PrinterGlyph { PrinterGlyph(formFactor: model?["form_factor"] as? String) }
    private var glyphCache: [PrinterGlyph: NSImage] = [:]

    private func glyphImage() -> NSImage {
        if let img = glyphCache[glyph] { return img }
        let img = glyph.image()
        glyphCache[glyph] = img
        return img
    }

    private func render() {
        guard let b = item.button else { return }
        b.image = glyphImage()
        if reachable && isActive {
            // "%42" (Türkçe yüzde biçimi); duraklatıldıysa ⏸︎ işareti
            b.title = (gcodeState == "PAUSE" ? " \u{23F8}\u{FE0E} %" : " %") + "\(percent)"
            b.appearsDisabled = false
        } else {
            b.title = ""
            b.appearsDisabled = !reachable
        }
        let name = (model?["display_name"] as? String) ?? ""
        b.toolTip = name.isEmpty ? kAppName : "\(kAppName) — \(name)"
    }

    private func info(_ text: String, bold: Bool = false, symbol: String? = nil) -> NSMenuItem {
        let mi = NSMenuItem(title: text, action: nil, keyEquivalent: "")
        let font = bold ? NSFont.menuFont(ofSize: 0).withWeight(.semibold) : NSFont.menuFont(ofSize: 0)
        mi.attributedTitle = NSAttributedString(string: text, attributes: [
            .font: font,
            .foregroundColor: bold ? NSColor.labelColor : NSColor.secondaryLabelColor,
        ])
        if let symbol = symbol { mi.image = NSImage(systemSymbolName: symbol, accessibilityDescription: nil) }
        mi.isEnabled = false
        return mi
    }

    private func fmtMinutes(_ m: Int) -> String {
        if m <= 0 { return "—" }
        return m >= 60 ? "\(m / 60) sa \(m % 60) dk" : "\(m) dk"
    }

    private func num(_ key: String) -> Double? {
        if let n = status?[key] as? NSNumber { return n.doubleValue }
        if let s = status?[key] as? String { return Double(s) }
        return nil
    }

    private func rebuildMenu() {
        menu.removeAllItems()

        let open = NSMenuItem(title: "SpoolPulse'u Aç", action: #selector(AppDelegate.showMainWindow(_:)),
                              keyEquivalent: "o")
        open.target = appDelegate
        open.image = NSImage(systemSymbolName: "macwindow", accessibilityDescription: nil)
        menu.addItem(open)
        menu.addItem(.separator())

        if !reachable {
            menu.addItem(info("Sunucuya ulaşılamıyor", bold: true, symbol: "exclamationmark.triangle"))
            menu.addItem(info("127.0.0.1:8000 yanıt vermiyor"))
        } else {
            let name = Self.stateNames[gcodeState] ?? gcodeState.capitalized
            let head = isActive ? "\(name) — %\(percent)" : name
            let headItem = info(head, bold: true)
            headItem.image = glyph.image(pointSize: 16)
            menu.addItem(headItem)
            if let display = model?["display_name"] as? String, !display.isEmpty {
                menu.addItem(info(display, symbol: "cube"))
            }

            if isActive {
                let file = (status?["subtask_name"] as? String) ?? ""
                if !file.isEmpty { menu.addItem(info("Dosya: \(file)", symbol: "doc")) }
                var line = "Kalan: \(fmtMinutes(Int(num("remaining_min") ?? 0)))"
                if let l = num("layer"), let t = num("total_layers"), t > 0 {
                    line += "  ·  Katman \(Int(l))/\(Int(t))"
                }
                menu.addItem(info(line, symbol: "clock"))
            }
            let nozzles = (status?["nozzles"] as? [[String: Any]]) ?? []
            var temps: [String] = []
            if nozzles.count > 1 {
                for nz in nozzles {
                    let label = (nz["label"] as? String) == "left" ? "Sol" : "Sağ"
                    if let v = (nz["temp"] as? NSNumber)?.doubleValue {
                        temps.append("\(label) \(Int(v.rounded()))°C" + ((nz["active"] as? Bool) == true ? " ●" : ""))
                    }
                }
            } else if let n = num("nozzle") {
                var t = "Nozül \(Int(n.rounded()))°C"
                if let nt = num("nozzle_target"), nt > 0 { t += " / \(Int(nt))°C" }
                temps.append(t)
            }
            if let bed = num("bed") {
                var t = "Tabla \(Int(bed.rounded()))°C"
                if let bt = num("bed_target"), bt > 0 { t += " / \(Int(bt))°C" }
                temps.append(t)
            }
            if (status?["has_chamber"] as? Bool) == true, let ch = num("chamber") {
                temps.append("Kabin \(Int(ch.rounded()))°C")
            }
            if !temps.isEmpty { menu.addItem(info(temps.joined(separator: "  ·  "), symbol: "thermometer.medium")) }

            menu.addItem(connectionItem())
            if let u = status?["unassigned_count"] as? NSNumber, u.intValue > 0 {
                menu.addItem(info("\(u.intValue) atanmamış baskı var", symbol: "exclamationmark.circle"))
            }
        }

        menu.addItem(.separator())
        let restart = NSMenuItem(title: "Sunucuyu Yeniden Başlat",
                                 action: #selector(AppDelegate.restartServer(_:)), keyEquivalent: "")
        restart.target = appDelegate
        restart.image = NSImage(systemSymbolName: "arrow.clockwise", accessibilityDescription: nil)
        menu.addItem(restart)
        menu.addItem(.separator())
        let quit = NSMenuItem(title: "Çıkış", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        quit.target = NSApp
        menu.addItem(quit)
    }

    /// Bağlantı satırı: Yerel Ağ / Bambu Cloud / Simülasyon / bağlantı durumu
    private func connectionItem() -> NSMenuItem {
        let mode = (status?["mode"] as? String) ?? ""
        let conn = (status?["connection"] as? String) ?? ""
        let link = (status?["link"] as? String) ?? ""
        if mode == "simulation" {
            return info("Bağlantı: Simülasyon Modu", symbol: "testtube.2")
        }
        if conn == "connected" && link == "cloud" {
            return info("Bağlantı: Bambu Cloud", symbol: "cloud")
        }
        if conn == "connected" {
            return info("Bağlantı: Yerel Ağ", symbol: "wifi")
        }
        return info("Bağlantı: \(Self.connNames[conn] ?? conn)", symbol: "wifi.slash")
    }

    func menuWillOpen(_ menu: NSMenu) {
        menuIsOpen = true
        rebuildMenu()
        poll()
    }

    func menuDidClose(_ menu: NSMenu) { menuIsOpen = false }

    func markRestarting() {
        reachable = false
        status = nil
        render()
    }
}

extension NSFont {
    func withWeight(_ w: NSFont.Weight) -> NSFont {
        NSFont.systemFont(ofSize: pointSize, weight: w)
    }
}

// MARK: - Uygulama

final class AppDelegate: NSObject, NSApplicationDelegate {
    var main: MainWindowController!
    var statusBar: StatusBarController!

    func applicationDidFinishLaunching(_ note: Notification) {
        NSApp.appearance = NSAppearance(named: .darkAqua)
        buildMainMenu()
        main = MainWindowController()
        statusBar = StatusBarController()
        statusBar.appDelegate = self
        main.start()
        main.show()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    /// Dock ikonuna tıklanınca gizli pencereyi geri getir
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        main.show()
        return true
    }

    @objc func showMainWindow(_ sender: Any?) { main.show() }

    @objc func restartServer(_ sender: Any?) {
        statusBar.markRestarting()
        Server.restart()
        // Eski süreç kapanana kadar kısa bir süre bekleyip yükleniyor ekranına geç
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.6) { [weak self] in
            self?.main.waitForServer(trigger: false, restarting: true)
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 2) { [weak self] in self?.statusBar.poll() }
    }

    @objc func reload(_ sender: Any?) { main.reload(sender) }
    @objc func reloadFromOrigin(_ sender: Any?) { main.reloadFromOrigin(sender) }
    @objc func zoomIn(_ sender: Any?) { main.zoomIn(sender) }
    @objc func zoomOut(_ sender: Any?) { main.zoomOut(sender) }
    @objc func zoomReset(_ sender: Any?) { main.zoomReset(sender) }
    @objc func openLogs(_ sender: Any?) { NSWorkspace.shared.open(Server.logsDir) }

    private func buildMainMenu() {
        let mainMenu = NSMenu()

        func add(_ menu: NSMenu, _ title: String, _ action: Selector?, _ key: String,
                 _ mods: NSEvent.ModifierFlags = .command, target: AnyObject? = nil) {
            let mi = NSMenuItem(title: title, action: action, keyEquivalent: key)
            mi.keyEquivalentModifierMask = mods
            mi.target = target
            menu.addItem(mi)
        }

        // Uygulama menüsü
        let appItem = NSMenuItem()
        let appMenu = NSMenu()
        add(appMenu, "SpoolPulse Hakkında", #selector(NSApplication.orderFrontStandardAboutPanel(_:)), "")
        appMenu.addItem(.separator())
        add(appMenu, "Sunucuyu Yeniden Başlat", #selector(restartServer(_:)), "", target: self)
        add(appMenu, "Sunucu Loglarını Aç", #selector(openLogs(_:)), "", target: self)
        appMenu.addItem(.separator())
        let services = NSMenuItem(title: "Servisler", action: nil, keyEquivalent: "")
        services.submenu = NSMenu()
        NSApp.servicesMenu = services.submenu
        appMenu.addItem(services)
        appMenu.addItem(.separator())
        add(appMenu, "SpoolPulse'u Gizle", #selector(NSApplication.hide(_:)), "h")
        add(appMenu, "Diğerlerini Gizle", #selector(NSApplication.hideOtherApplications(_:)), "h", [.command, .option])
        add(appMenu, "Tümünü Göster", #selector(NSApplication.unhideAllApplications(_:)), "")
        appMenu.addItem(.separator())
        add(appMenu, "SpoolPulse'tan Çık", #selector(NSApplication.terminate(_:)), "q")
        appItem.submenu = appMenu
        mainMenu.addItem(appItem)

        // Düzen (WKWebView'de kopyala/yapıştır için gerekli)
        let editItem = NSMenuItem()
        let editMenu = NSMenu(title: "Düzen")
        add(editMenu, "Geri Al", Selector(("undo:")), "z")
        add(editMenu, "Yinele", Selector(("redo:")), "z", [.command, .shift])
        editMenu.addItem(.separator())
        add(editMenu, "Kes", #selector(NSText.cut(_:)), "x")
        add(editMenu, "Kopyala", #selector(NSText.copy(_:)), "c")
        add(editMenu, "Yapıştır", #selector(NSText.paste(_:)), "v")
        add(editMenu, "Tümünü Seç", #selector(NSText.selectAll(_:)), "a")
        editItem.submenu = editMenu
        mainMenu.addItem(editItem)

        // Görünüm
        let viewItem = NSMenuItem()
        let viewMenu = NSMenu(title: "Görünüm")
        add(viewMenu, "Yenile", #selector(reload(_:)), "r", target: self)
        add(viewMenu, "Önbelleği Atlayarak Yenile", #selector(reloadFromOrigin(_:)), "r", [.command, .shift], target: self)
        viewMenu.addItem(.separator())
        add(viewMenu, "Gerçek Boyut", #selector(zoomReset(_:)), "0", target: self)
        add(viewMenu, "Yakınlaştır", #selector(zoomIn(_:)), "+", target: self)
        add(viewMenu, "Uzaklaştır", #selector(zoomOut(_:)), "-", target: self)
        viewMenu.addItem(.separator())
        add(viewMenu, "Tam Ekran", #selector(NSWindow.toggleFullScreen(_:)), "f", [.command, .control])
        viewItem.submenu = viewMenu
        mainMenu.addItem(viewItem)

        // Pencere
        let winItem = NSMenuItem()
        let winMenu = NSMenu(title: "Pencere")
        add(winMenu, "Kapat", #selector(NSWindow.performClose(_:)), "w")
        add(winMenu, "Küçült", #selector(NSWindow.performMiniaturize(_:)), "m")
        add(winMenu, "Yakınlaştır", #selector(NSWindow.performZoom(_:)), "")
        winMenu.addItem(.separator())
        add(winMenu, kAppName, #selector(showMainWindow(_:)), "1", target: self)
        winItem.submenu = winMenu
        mainMenu.addItem(winItem)
        NSApp.windowsMenu = winMenu

        NSApp.mainMenu = mainMenu
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
