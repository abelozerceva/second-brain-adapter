// ImportBar — значок конвертеров импорта чатов в строке меню macOS (PLAN.md §3.6, шаг 8).
// Пульт фона конвертации: читает ~/brain/tools/state.json (его пишет convert_imports.sh)
// и показывает последний прогон; «Конвертировать сейчас» запускает оркестратор вручную,
// «Фон: вкл/выкл» создаёт/удаляет файл-флаг converter.enabled (его проверяет launchd-прогон).
// launchd — планировщик, панель — пульт; ручной и фоновый запуски не пересекаются
// (mkdir-замок в оркестраторе). Сборка: panel/build.sh. Проверка без интерфейса: ImportBar --dump.
import AppKit
import ServiceManagement

let home = NSHomeDirectory()
/// Рабочий экземпляр вписывает panel/build.sh в Info.plist (ToolsDir); сборка без неё — ~/brain/tools.
let toolsDir: String = {
    if let dir = Bundle.main.object(forInfoDictionaryKey: "ToolsDir") as? String, !dir.isEmpty { return dir }
    return home + "/brain/tools"
}()
let brainDir = home + "/brain"
let statePath = toolsDir + "/state.json"
let flagPath = toolsDir + "/converter.enabled"
let logsDir = toolsDir + "/logs"
let scriptPath = toolsDir + "/convert_imports.sh"
let lockPath = logsDir + "/.lock"
/// Как в convert_imports.sh: замок старше двух часов — залипший, прогоном не считаем.
let lockStaleSec: TimeInterval = 2 * 60 * 60

/// Папки-приёмники, которые полезно открывать глазами (план §3.6).
let folders: [(path: String, name: String)] = [
    (brainDir + "/inbox-raw", "Карман экспортов (inbox-raw)"),
    (brainDir + "/inbox-opencode", "inbox-opencode"),
    (brainDir + "/inbox-claude-web", "inbox-claude-web"),
    (brainDir + "/inbox", "inbox — приёмники мозга"),
]

/// Порядок конвертеров в меню; конвертеры вне списка — после них по алфавиту.
let convertersOrder = ["qwen2chatgpt", "claudeweb2claude", "claudememory2claude", "opencode2claude"]

let isoParser = ISO8601DateFormatter()
let clockFormatter: DateFormatter = {
    let f = DateFormatter()
    f.dateFormat = "HH:mm"
    return f
}()

func parseDate(_ value: Any?) -> Date? {
    (value as? String).flatMap { isoParser.date(from: $0) }
}

func plural(_ n: Int, _ one: String, _ few: String, _ many: String) -> String {
    let a = n % 100, b = n % 10
    if a > 10 && a < 20 { return many }
    if b == 1 { return one }
    if b > 1 && b < 5 { return few }
    return many
}

func shorten(_ text: String, _ limit: Int) -> String {
    let flat = text.split(whereSeparator: \.isNewline).joined(separator: " ")
    return flat.count <= limit ? flat : String(flat.prefix(limit - 1)) + "…"
}

@discardableResult
func run(_ path: String, _ args: [String]) -> Int32 {
    let process = Process()
    process.executableURL = URL(fileURLWithPath: path)
    process.arguments = args
    do { try process.run() } catch { return -1 }
    process.waitUntilExit()
    return process.terminationStatus
}

/// Разобранный last_run из state.json.
struct LastRun {
    var finished: Date?
    var finishedRaw: String
    var trigger: String
    var status: String
    var duration: Int
    var converters: [(name: String, ok: Bool, seconds: Int, summary: String)]
    var movedProcessed: [String]
    var movedInbox: [String]
    var leftInPocket: [String]
    var warnings: [String]
    var errors: [String]

    var statusText: String {
        switch status {
        case "ok": return "ok"
        case "partial": return "со сбоями"
        default: return status
        }
    }

    var triggerText: String {
        switch trigger {
        case "timer": return "таймер"
        case "manual": return "вручную"
        default: return trigger
        }
    }
}

final class ImportBar: NSObject, NSApplicationDelegate, NSMenuDelegate {
    var item: NSStatusItem?
    let menu = NSMenu()
    var state: [String: Any] = [:]
    var timer: Timer?
    var menuIsOpen = false
    /// Наш ручной прогон в полёте (фоновый виден через mkdir-замок оркестратора).
    var running = false
    var convertItem: NSMenuItem?
    var backgroundItem: NSMenuItem?
    var actionError: String?
    /// Подмена пути state.json — для проверки рендера без рабочего экземпляра (--dump --status).
    var statePathOverride: String?

    var effectiveStatePath: String { statePathOverride ?? statePath }

    func applicationDidFinishLaunching(_ notification: Notification) {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        if let image = NSImage(systemSymbolName: "tray.and.arrow.down", accessibilityDescription: "Импорт чатов") {
            image.isTemplate = true
            item.button?.image = image
        }
        menu.delegate = self
        menu.autoenablesItems = false
        item.menu = menu
        self.item = item
        refresh()
        installAppMenu()
        let timer = Timer(timeInterval: 2, repeats: true) { [weak self] _ in self?.refresh() }
        RunLoop.main.add(timer, forMode: .common)
        self.timer = timer
    }

    /// Меню приложения: только выход по ⌘Q (в значке дублируется отдельным пунктом).
    func installAppMenu() {
        let main = NSMenu()
        let appMenu = NSMenu()
        let appItem = NSMenuItem(); appItem.submenu = appMenu; main.addItem(appItem)
        let quit = NSMenuItem(title: "Завершить ImportBar", action: #selector(quit), keyEquivalent: "q")
        quit.target = self
        appMenu.addItem(quit)
        NSApp.mainMenu = main
    }

    // MARK: состояние

    func refresh() {
        if let data = FileManager.default.contents(atPath: effectiveStatePath),
           let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
            state = object
        } else {
            state = [:]
        }
        updateButton()
        if menuIsOpen {
            convertItem?.isEnabled = !busy && hasScript
            convertItem?.title = busy ? "Конвертация идёт…" : "Конвертировать сейчас"
            backgroundItem?.title = backgroundOn ? "Фон: включён" : "Фон: выключен"
        }
    }

    func updateButton() {
        guard let button = item?.button else { return }
        let prefix = button.image == nil ? "⇩" : ""
        var suffix = ""
        var tip: String
        if busy {
            suffix = " ↻"
            tip = "ImportBar: конвертация идёт"
        } else if let error = actionError {
            suffix = " !"
            tip = "ImportBar: \(error)"
        } else if lastRun == nil {
            suffix = " ?"
            tip = "ImportBar: конвертация ещё не запускалась"
        } else if lastRun?.status != "ok" {
            suffix = " !"
            tip = "ImportBar: последний прогон \(lastRun.map { $0.statusText } ?? "")"
        } else {
            tip = "ImportBar: последний прогон ok, фон \(backgroundOn ? "включён" : "выключен")"
        }
        button.title = prefix + suffix
        button.toolTip = tip
    }

    var lastRun: LastRun? {
        guard let run = state["last_run"] as? [String: Any] else { return nil }
        func list(_ key: String) -> [String] { run[key] as? [String] ?? [] }
        var converters: [(name: String, ok: Bool, seconds: Int, summary: String)] = []
        if let dict = run["converters"] as? [String: [String: Any]] {
            let ordered = convertersOrder.filter { dict[$0] != nil }
                + dict.keys.filter { !convertersOrder.contains($0) }.sorted()
            for name in ordered {
                let c = dict[name] ?? [:]
                converters.append((name, (c["exit"] as? Int ?? 1) == 0,
                                   c["seconds"] as? Int ?? 0, c["summary"] as? String ?? ""))
            }
        }
        return LastRun(
            finished: parseDate(run["finished"]),
            finishedRaw: run["finished"] as? String ?? "",
            trigger: run["trigger"] as? String ?? "",
            status: run["status"] as? String ?? "",
            duration: run["duration_sec"] as? Int ?? 0,
            converters: converters,
            movedProcessed: list("moved_to_processed"),
            movedInbox: list("moved_to_inbox"),
            leftInPocket: list("left_in_pocket"),
            warnings: list("warnings"),
            errors: list("errors"))
    }

    var runsTotal: Int { state["runs_total"] as? Int ?? 0 }

    var backgroundOn: Bool { FileManager.default.fileExists(atPath: flagPath) }

    /// Замок оркестратора (прошёл проверку флага) или залипший — старше двух часов.
    var lockBusy: Bool {
        guard let attrs = try? FileManager.default.attributesOfItem(atPath: lockPath),
              let modified = attrs[.modificationDate] as? Date else { return false }
        return Date().timeIntervalSince(modified) < lockStaleSec
    }

    var busy: Bool { running || lockBusy }

    var hasScript: Bool { FileManager.default.isExecutableFile(atPath: scriptPath) }

    // MARK: меню

    func menuWillOpen(_ menu: NSMenu) { menuIsOpen = true }
    func menuDidClose(_ menu: NSMenu) { menuIsOpen = false }

    @discardableResult
    func command(_ title: String, _ selector: Selector, icon: String, key: String = "",
                 enabled: Bool = true, in target: NSMenu? = nil) -> NSMenuItem {
        let mi = NSMenuItem(title: title, action: selector, keyEquivalent: key)
        mi.target = self
        mi.isEnabled = enabled
        mi.image = NSImage(systemSymbolName: icon, accessibilityDescription: nil)
        mi.image?.size = NSSize(width: 16, height: 16)
        (target ?? menu).addItem(mi)
        return mi
    }

    /// Строка статуса — некликабельная, с иконкой и подсказкой.
    @discardableResult
    func info(_ title: String, icon: String?, tooltip: String = "", in target: NSMenu? = nil) -> NSMenuItem {
        let mi = NSMenuItem(title: title, action: nil, keyEquivalent: "")
        mi.isEnabled = false
        if let icon = icon {
            mi.image = NSImage(systemSymbolName: icon, accessibilityDescription: nil)
            mi.image?.size = NSSize(width: 16, height: 16)
        }
        mi.toolTip = tooltip
        (target ?? menu).addItem(mi)
        return mi
    }

    func menuNeedsUpdate(_ target: NSMenu) {
        refresh()
        menu.removeAllItems()

        info("Конвертеры импорта чатов", icon: nil)
        if let r = lastRun {
            let time = r.finished.map { clockFormatter.string(from: $0) } ?? "?"
            let icon = r.status == "ok" ? "checkmark.circle.fill" : "exclamationmark.triangle.fill"
            info("Последний прогон: \(time) · \(r.triggerText) · \(r.statusText) · \(r.duration) с",
                 icon: icon, tooltip: r.finishedRaw)
            if runsTotal > 1 { info("Прогонов: \(runsTotal)", icon: nil) }
            for c in r.converters {
                info("\(c.name) · \(c.seconds) с", icon: c.ok ? "checkmark.circle" : "xmark.circle",
                     tooltip: c.summary)
            }
            if !r.movedProcessed.isEmpty {
                info("→ в processed: \(r.movedProcessed.count) \(plural(r.movedProcessed.count, "файл", "файла", "файлов"))",
                     icon: "arrow.right", tooltip: r.movedProcessed.joined(separator: "\n"))
            }
            if !r.movedInbox.isEmpty {
                info("→ в inbox: \(r.movedInbox.count) \(plural(r.movedInbox.count, "файл", "файла", "файлов"))",
                     icon: "arrow.right", tooltip: r.movedInbox.joined(separator: "\n"))
            }
            for w in r.warnings {
                info("⚠︎ " + shorten(w, 64), icon: "exclamationmark.triangle", tooltip: w)
            }
            for e in r.errors {
                info("✗ " + shorten(e, 64), icon: "xmark.octagon", tooltip: e)
            }
        } else {
            info("Прогонов ещё не было", icon: "clock")
        }
        if !hasScript {
            info("Нет скрипта: \(scriptPath)", icon: "xmark.circle", tooltip: "Обновить: deploy.sh")
        }

        menu.addItem(.separator())
        convertItem = command(busy ? "Конвертация идёт…" : "Конвертировать сейчас",
                              #selector(convertNow), icon: "arrow.clockwise", enabled: !busy && hasScript)
        convertItem?.toolTip = "Ручной прогон оркестратора; работает и при выключенном фоне"
        backgroundItem = command(backgroundOn ? "Фон: включён" : "Фон: выключен",
                                 #selector(toggleBackground), icon: backgroundOn ? "power" : "power.dotted")
        backgroundItem?.toolTip = "Пуск по расписанию launchd каждые 30 минут; ручная кнопка работает всегда"

        menu.addItem(.separator())
        let folderSub = NSMenu(title: "Открыть папки")
        folderSub.autoenablesItems = false
        let foldersItem = NSMenuItem(title: "Открыть папки", action: nil, keyEquivalent: "")
        foldersItem.image = NSImage(systemSymbolName: "folder", accessibilityDescription: nil)
        foldersItem.image?.size = NSSize(width: 16, height: 16)
        foldersItem.submenu = folderSub
        menu.addItem(foldersItem)
        for f in folders {
            let mi = NSMenuItem(title: f.name, action: #selector(openFolder(_:)), keyEquivalent: "")
            mi.target = self
            mi.isEnabled = FileManager.default.fileExists(atPath: f.path)
            mi.representedObject = f.path
            folderSub.addItem(mi)
        }
        let logItem = command("Последний лог", #selector(openLog), icon: "doc.plaintext",
                              enabled: newestLog() != nil)
        logItem.toolTip = newestLog() ?? "Логов ещё нет"

        menu.addItem(.separator())
        command("Запускать при входе", #selector(toggleLogin), icon: "person.crop.circle").state =
            SMAppService.mainApp.status == .enabled ? .on : .off
        command("Завершить ImportBar", #selector(quit), icon: "power", key: "q").toolTip =
            "Конвертация продолжит работать по расписанию."
    }

    // MARK: действия

    /// «Конвертировать сейчас» — ручной прогон оркестратора (trigger=manual).
    /// Флаг фона не требуется: ручной пуск — явное желание человека. Параллельные
    /// прогоны исключает mkdir-замок оркестратора.
    @objc func convertNow() {
        guard !busy, hasScript else { return }
        actionError = nil
        running = true
        updateButton()
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/bin/bash")
        process.arguments = [scriptPath, "manual"]
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        process.terminationHandler = { [weak self] _ in
            DispatchQueue.main.async {
                self?.running = false
                self?.refresh()
            }
        }
        do { try process.run() } catch {
            running = false
            actionError = "Не удалось запустить конвертацию: \(error.localizedDescription)"
            refresh()
        }
    }

    @objc func toggleBackground() {
        actionError = nil
        if backgroundOn {
            try? FileManager.default.removeItem(atPath: flagPath)
        } else if !FileManager.default.createFile(atPath: flagPath, contents: nil) {
            actionError = "Не удалось создать флаг \(flagPath)"
        }
        refresh()
    }

    func newestLog() -> String? {
        let fm = FileManager.default
        guard let names = try? fm.contentsOfDirectory(atPath: logsDir) else { return nil }
        return names.filter { $0.hasPrefix("convert-") && $0.hasSuffix(".log") }
            .compactMap { name -> (String, Date)? in
                let path = logsDir + "/" + name
                guard let attrs = try? fm.attributesOfItem(atPath: path),
                      let modified = attrs[.modificationDate] as? Date else { return nil }
                return (path, modified)
            }
            .sorted { $0.1 > $1.1 }
            .first?.0
    }

    @objc func openLog() {
        guard let log = newestLog() else { return }
        run("/usr/bin/open", ["-a", "Console", log])
    }

    @objc func openFolder(_ sender: NSMenuItem) {
        guard let path = sender.representedObject as? String else { return }
        NSWorkspace.shared.open(URL(fileURLWithPath: path))
    }

    @objc func toggleLogin() {
        do {
            if SMAppService.mainApp.status == .enabled {
                try SMAppService.mainApp.unregister()
            } else {
                try SMAppService.mainApp.register()
            }
        } catch {
            let alert = NSAlert()
            alert.messageText = "Не получилось изменить автозапуск"
            alert.informativeText = error.localizedDescription
            alert.runModal()
        }
    }

    func enableLoginCli() {
        do {
            try SMAppService.mainApp.register()
            switch SMAppService.mainApp.status {
            case .enabled:
                print("автозапуск включён")
                exit(0)
            case .requiresApproval:
                print("зарегистрирован, нужно одобрить: Системные настройки → Основные → Объекты входа")
                exit(2)
            case let status:
                print("после регистрации статус: \(status.rawValue)")
                exit(3)
            }
        } catch {
            print("не удалось включить автозапуск: \(error.localizedDescription)")
            exit(1)
        }
    }

    @objc func quit() {
        NSApp.terminate(nil)
    }

    /// Текст меню без интерфейса — для проверки из терминала (ImportBar --dump).
    func dump() {
        refresh()
        menuNeedsUpdate(menu)
        print("фон: \(backgroundOn ? "включён" : "выключен")")
        print("занят: \(busy) (ручной прогон: \(running), замок: \(lockBusy))")
        print("скрипт: \(hasScript ? "на месте" : "нет")")
        let login = SMAppService.mainApp.status
        print("автозапуск: \(login == .enabled ? "вкл" : "выкл (\(login.rawValue))")")
        if let r = lastRun {
            let time = r.finished.map { clockFormatter.string(from: $0) } ?? "?"
            print("последний прогон: \(time) · \(r.triggerText) · \(r.statusText) · \(r.duration) с (всего \(runsTotal))")
            for c in r.converters {
                print("  \(c.ok ? "✓" : "✗") \(c.name) \(c.seconds) с — \(shorten(c.summary, 76))")
            }
            for w in r.warnings { print("  ⚠︎ \(shorten(w, 76))") }
            for e in r.errors { print("  ✗ \(shorten(e, 76))") }
        } else {
            print("прогонов ещё не было")
        }
        print("--- меню ---")
        for mi in menu.items {
            if mi.isSeparatorItem { print("—"); continue }
            print(mi.title + (mi.isEnabled ? "" : " [некликабельно]")
                  + (mi.state == .on ? " ☑" : "") + (mi.submenu != nil ? "  ▸" : ""))
            for sub in mi.submenu?.items ?? [] { print("    " + sub.title + (sub.isEnabled ? "" : " [недоступно]")) }
        }
    }
}

@main
struct ImportBarMain {
    static func main() {
        let app = NSApplication.shared
        let bar = ImportBar()
        let args = CommandLine.arguments
        if args.contains("--enable-login") {
            bar.enableLoginCli()
            return
        }
        if args.contains("--dump") {
            if let i = args.firstIndex(of: "--status"), i + 1 < args.count {
                bar.statePathOverride = args[i + 1]
            }
            bar.dump()
            return
        }
        app.delegate = bar
        app.setActivationPolicy(.accessory)
        withExtendedLifetime(bar) { app.run() } // NSApplication не удерживает delegate.
    }
}
