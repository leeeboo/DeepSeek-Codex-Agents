import Foundation

public enum Preferences {
  public static let shared = UserDefaults(suiteName: "local.codex.deepseek.preferences")!
  public static let language = "interfaceLanguage"
}

public var englishUI: Bool {
  switch Preferences.shared.string(forKey: Preferences.language) {
  case "en": return true
  case "zh": return false
  default: return !(Locale.preferredLanguages.first ?? "en").hasPrefix("zh")
  }
}

public func L(_ zh: String, _ en: String) -> String { englishUI ? en : zh }

public func englishStep(_ key: String) -> String {
  [
    "preflight": "Preflight", "python": "MCP checks", "swift": "Monitor checks",
    "build": "Verify package", "prepare": "Backup and prepare", "install": "Install MCP",
    "doctor": "Verify Codex tools", "backup": "Back up app", "swap": "Replace app",
    "window": "Check menu and login item",
  ][key] ?? key
}
