import Cocoa
import Foundation

private let serverHost = "127.0.0.1"
private let serverPort = 8765
private let appURL = URL(string: "http://\(serverHost):\(serverPort)")!
private let healthURL = URL(string: "http://\(serverHost):\(serverPort)/api/health")!

final class AppDelegate: NSObject, NSApplicationDelegate {
    private var backendProcess: Process?
    private var stderrPipe: Pipe?
    private var ownsBackend = false
    private var didBecomeReady = false
    private var isTerminating = false
    private var stderrBuffer = Data()
    private let bufferLock = NSLock()

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        setupMenus()

        guard let projectRoot = resolveProjectRoot() else {
            showAlert(
                title: "找不到工作台目录",
                message: "请把「月末账单工作台.app」留在原项目文件夹内使用（需要访问同级目录的 .venv 与 data）。"
            )
            NSApp.terminate(nil)
            return
        }

        if isServerHealthy(timeout: 0.5) {
            ownsBackend = false
            didBecomeReady = true
            openBrowser()
            return
        }

        startBackend(projectRoot: projectRoot)
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        openBrowser()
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
        return menu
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

    @objc private func quitAction() {
        NSApp.terminate(nil)
    }

    private func openBrowser() {
        NSWorkspace.shared.open(appURL)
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
        // The .app sits in the repo root. Look there, not at an absolute path
        // recorded on whoever's machine last built the bundle.
        let besideApp = Bundle.main.bundleURL.deletingLastPathComponent()
        let fm = FileManager.default
        let python = besideApp.appendingPathComponent(".venv/bin/python")
        let appEntry = besideApp.appendingPathComponent("app/__main__.py")
        if fm.isExecutableFile(atPath: python.path) && fm.fileExists(atPath: appEntry.path) {
            return besideApp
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
