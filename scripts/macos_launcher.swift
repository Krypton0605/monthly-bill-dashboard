import Cocoa
import Foundation

private let serverHost = "127.0.0.1"
private let serverPort = 8765
private let appURL = URL(string: "http://\(serverHost):\(serverPort)")!
private let healthURL = URL(string: "http://\(serverHost):\(serverPort)/api/health")!

final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
    private var backendProcess: Process?
    private var stderrPipe: Pipe?
    private var ownsBackend = false
    private var didBecomeReady = false
    private var isTerminating = false
    private var stderrBuffer = Data()
    private let bufferLock = NSLock()

    private var controlWindow: NSWindow?
    private var statusLabel: NSTextField?
    private var detailLabel: NSTextField?

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        setupMenus()
        setupControlWindow()

        guard let projectRoot = resolveProjectRoot() else {
            showAlert(
                title: "找不到工作台目录",
                message: "请确认「月末账单工作台」文件夹完整，且里面包含 .venv 虚拟环境。"
            )
            NSApp.terminate(nil)
            return
        }

        if isServerHealthy(timeout: 0.5) {
            ownsBackend = false
            didBecomeReady = true
            updateStatus(
                "检测到 http://\(serverHost):\(serverPort) 已在运行",
                detail: "按 ⌘Q 或点下方按钮可退出本图标（不会关闭外部已启动的服务）。"
            )
            openBrowser()
            return
        }

        updateStatus(
            "正在启动本机服务…",
            detail: "启动后会自动打开浏览器；需要完全退出时，切回本窗口按 ⌘Q 即可。"
        )
        startBackend(projectRoot: projectRoot)
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showControlWindow()
        return true
    }

    func applicationDockMenu(_ sender: NSApplication) -> NSMenu? {
        let menu = NSMenu()
        let openItem = NSMenuItem(
            title: "在浏览器中打开",
            action: #selector(openBrowserAction),
            keyEquivalent: ""
        )
        openItem.target = self
        menu.addItem(openItem)

        let showItem = NSMenuItem(
            title: "显示控制面板",
            action: #selector(showControlWindowAction),
            keyEquivalent: ""
        )
        showItem.target = self
        menu.addItem(showItem)
        return menu
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        sender.orderOut(nil)
        return false
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        return .terminateNow
    }

    func applicationWillTerminate(_ notification: Notification) {
        isTerminating = true
        guard ownsBackend, let process = backendProcess, process.isRunning else {
            return
        }
        process.terminate()
        let deadline = Date().addingTimeInterval(2.0)
        while process.isRunning && Date() < deadline {
            Thread.sleep(forTimeInterval: 0.05)
        }
        if process.isRunning {
            kill(process.processIdentifier, SIGKILL)
        }
    }

    @objc private func openBrowserAction() {
        openBrowser()
    }

    @objc private func showControlWindowAction() {
        showControlWindow()
    }

    @objc private func quitAction() {
        NSApp.terminate(nil)
    }

    private func openBrowser() {
        NSWorkspace.shared.open(appURL)
    }

    private func showControlWindow() {
        NSApp.activate(ignoringOtherApps: true)
        controlWindow?.makeKeyAndOrderFront(nil)
    }

    private func setupControlWindow() {
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 390, height: 158),
            styleMask: [.titled, .closable, .miniaturizable],
            backing: .buffered,
            defer: false
        )
        window.title = "月末账单工作台"
        window.isReleasedWhenClosed = false
        window.delegate = self
        window.center()

        let content = NSView(frame: window.contentRect(forFrameRect: window.frame))

        let titleField = NSTextField(labelWithString: "正在准备…")
        titleField.font = NSFont.systemFont(ofSize: 14, weight: .semibold)
        titleField.frame = NSRect(x: 20, y: 108, width: 350, height: 22)

        let infoField = NSTextField(wrappingLabelWithString: "按 ⌘Q 或点下方「退出工作台」可停止服务并退出。")
        infoField.font = NSFont.systemFont(ofSize: 12)
        infoField.textColor = .secondaryLabelColor
        infoField.frame = NSRect(x: 20, y: 62, width: 350, height: 40)

        let openBtn = NSButton(
            title: "在浏览器中打开",
            target: self,
            action: #selector(openBrowserAction)
        )
        openBtn.bezelStyle = .rounded
        openBtn.keyEquivalent = "o"
        openBtn.keyEquivalentModifierMask = [.command]
        openBtn.frame = NSRect(x: 20, y: 18, width: 148, height: 32)

        let quitBtn = NSButton(
            title: "退出工作台 (⌘Q)",
            target: self,
            action: #selector(quitAction)
        )
        quitBtn.bezelStyle = .rounded
        quitBtn.keyEquivalent = "q"
        quitBtn.keyEquivalentModifierMask = [.command]
        quitBtn.frame = NSRect(x: 214, y: 18, width: 156, height: 32)

        content.addSubview(titleField)
        content.addSubview(infoField)
        content.addSubview(openBtn)
        content.addSubview(quitBtn)
        window.contentView = content
        window.orderFront(nil)

        controlWindow = window
        statusLabel = titleField
        detailLabel = infoField
    }

    private func updateStatus(_ status: String, detail: String) {
        statusLabel?.stringValue = status
        detailLabel?.stringValue = detail
    }

    private func setupMenus() {
        let mainMenu = NSMenu()
        let appMenuItem = NSMenuItem(title: "月末账单工作台", action: nil, keyEquivalent: "")
        mainMenu.addItem(appMenuItem)

        let appMenu = NSMenu(title: "月末账单工作台")
        let openItem = NSMenuItem(
            title: "在浏览器中打开",
            action: #selector(openBrowserAction),
            keyEquivalent: "o"
        )
        openItem.target = self
        appMenu.addItem(openItem)

        let showItem = NSMenuItem(
            title: "显示控制面板",
            action: #selector(showControlWindowAction),
            keyEquivalent: "1"
        )
        showItem.target = self
        appMenu.addItem(showItem)

        appMenu.addItem(NSMenuItem.separator())

        let quitItem = NSMenuItem(
            title: "退出月末账单工作台",
            action: #selector(quitAction),
            keyEquivalent: "q"
        )
        quitItem.target = self
        appMenu.addItem(quitItem)

        appMenuItem.submenu = appMenu
        NSApp.mainMenu = mainMenu
    }

    private func resolveProjectRoot() -> URL? {
        var candidates: [URL] = []
        if let configured = Bundle.main.object(forInfoDictionaryKey: "WorkbenchProjectRoot") as? String,
           !configured.isEmpty {
            candidates.append(URL(fileURLWithPath: configured, isDirectory: true))
        }
        candidates.append(Bundle.main.bundleURL.deletingLastPathComponent())

        let fm = FileManager.default
        for root in candidates {
            let python = root.appendingPathComponent(".venv/bin/python")
            let appEntry = root.appendingPathComponent("app/__main__.py")
            if fm.isExecutableFile(atPath: python.path) && fm.fileExists(atPath: appEntry.path) {
                return root
            }
        }
        return nil
    }

    private func startBackend(projectRoot: URL) {
        let process = Process()
        process.executableURL = projectRoot.appendingPathComponent(".venv/bin/python")
        process.arguments = ["-m", "app", "--host", serverHost, "--port", "\(serverPort)"]
        process.currentDirectoryURL = projectRoot

        var env = ProcessInfo.processInfo.environment
        env["WORKBENCH_DB"] = projectRoot.appendingPathComponent("data/workbench.sqlite").path
        env["PYTHONUNBUFFERED"] = "1"
        process.environment = env

        process.standardOutput = FileHandle.nullDevice
        let errPipe = Pipe()
        process.standardError = errPipe
        stderrPipe = errPipe

        errPipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let chunk = handle.availableData
            if chunk.isEmpty {
                handle.readabilityHandler = nil
                return
            }
            guard let self else { return }
            self.bufferLock.lock()
            self.stderrBuffer.append(chunk)
            if self.stderrBuffer.count > 8192 {
                self.stderrBuffer = self.stderrBuffer.suffix(8192)
            }
            self.bufferLock.unlock()
        }

        process.terminationHandler = { [weak self] proc in
            DispatchQueue.main.async {
                guard let self else { return }
                self.stderrPipe?.fileHandleForReading.readabilityHandler = nil
                if self.isTerminating {
                    return
                }
                if !self.didBecomeReady {
                    let details = self.readStderrTail()
                    let message = details.isEmpty
                        ? "后端服务意外退出（退出码 \(proc.terminationStatus)）。"
                        : "后端服务启动失败（退出码 \(proc.terminationStatus)）：\n\n\(details)"
                    self.showAlert(title: "月末账单工作台启动失败", message: message)
                }
                NSApp.terminate(nil)
            }
        }

        do {
            try process.run()
        } catch {
            showAlert(
                title: "无法启动工作台",
                message: "未能启动 .venv Python：\(error.localizedDescription)"
            )
            NSApp.terminate(nil)
            return
        }

        backendProcess = process
        ownsBackend = true

        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            guard let self else { return }
            for _ in 0..<80 {
                if self.isTerminating || !process.isRunning {
                    return
                }
                if self.isServerHealthy(timeout: 0.4) {
                    DispatchQueue.main.async {
                        if !self.isTerminating {
                            self.didBecomeReady = true
                            self.updateStatus(
                                "本机服务运行中：http://\(serverHost):\(serverPort)",
                                detail: "关闭此面板只隐藏窗口；按 ⌘Q、Dock 右键退出或在网页点「退出工作台」都会完全停服。"
                            )
                            self.openBrowser()
                        }
                    }
                    return
                }
                Thread.sleep(forTimeInterval: 0.15)
            }
            DispatchQueue.main.async {
                if !self.isTerminating && !self.didBecomeReady {
                    self.showAlert(
                        title: "工作台启动超时",
                        message: "12 秒内未能连上 http://\(serverHost):\(serverPort)。"
                    )
                    NSApp.terminate(nil)
                }
            }
        }
    }

    private func isServerHealthy(timeout: TimeInterval) -> Bool {
        let config = URLSessionConfiguration.ephemeral
        config.connectionProxyDictionary = [:]
        config.timeoutIntervalForRequest = timeout
        config.timeoutIntervalForResource = timeout
        let session = URLSession(configuration: config)
        defer { session.invalidateAndCancel() }

        let semaphore = DispatchSemaphore(value: 0)
        var healthy = false
        var request = URLRequest(url: healthURL)
        request.cachePolicy = .reloadIgnoringLocalCacheData
        let task = session.dataTask(with: request) { data, response, error in
            if error == nil,
               let http = response as? HTTPURLResponse,
               http.statusCode == 200,
               let data,
               let text = String(data: data, encoding: .utf8),
               text.contains("\"ok\"") {
                healthy = true
            }
            semaphore.signal()
        }
        task.resume()
        _ = semaphore.wait(timeout: .now() + timeout + 0.1)
        return healthy
    }

    private func readStderrTail() -> String {
        bufferLock.lock()
        let copy = stderrBuffer
        bufferLock.unlock()
        return String(data: copy, encoding: .utf8)?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    }

    private func showAlert(title: String, message: String) {
        NSApp.activate(ignoringOtherApps: true)
        let alert = NSAlert()
        alert.alertStyle = .warning
        alert.messageText = title
        alert.informativeText = message
        alert.addButton(withTitle: "好")
        alert.runModal()
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.run()
