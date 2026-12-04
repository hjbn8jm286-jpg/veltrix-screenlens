import Foundation

private struct MessageTemplate {
    let expression: NSRegularExpression
    let prefix: String
    let translation: [String]

    init?(key: String, value: String) {
        let literals = key.components(separatedBy: "%@")
        translation = value.components(separatedBy: "%@")
        guard literals.count > 1, literals.count == translation.count else { return nil }
        prefix = literals[0]
        let numericIndex = ["画面%@", "场景%@", "场景 %@", "音轨%@"].contains(key)
        let placeholder = numericIndex ? "([0-9]+)" : "(.*?)"
        let pattern = literals.map(NSRegularExpression.escapedPattern(for:)).joined(separator: placeholder)
        guard let expression = try? NSRegularExpression(pattern: "\\A" + pattern + "\\z", options: .dotMatchesLineSeparators) else { return nil }
        self.expression = expression
    }

    func render(_ message: String) -> String? {
        guard message.hasPrefix(prefix),
              let match = expression.firstMatch(in: message, range: NSRange(message.startIndex..., in: message))
        else { return nil }
        let original = message as NSString
        var result = translation[0]
        for i in 1..<translation.count {
            result += original.substring(with: match.range(at: i)) + translation[i]
        }
        return result
    }
}

private struct LanguageTable {
    let values: [String: String]
    let templates: [MessageTemplate]
    let prefixes: [String]

    init?(_ language: String) {
        guard let path = Bundle.main.path(forResource: language, ofType: "lproj"),
              let file = Bundle(path: path)?.url(forResource: "Localizable", withExtension: "strings"),
              let data = try? Data(contentsOf: file),
              let values = try? PropertyListSerialization.propertyList(from: data, format: nil) as? [String: String]
        else { return nil }
        self.values = values
        // Prefer the most specific message. Never translate characters inside a variable.
        let keys = values.keys.sorted { $0.count > $1.count }
        templates = keys.compactMap { MessageTemplate(key: $0, value: values[$0]!) }
        prefixes = keys.filter { $0.hasSuffix("：") || $0.hasSuffix(" · ") || $0.hasSuffix("： ") }
    }

    func render(_ message: String) -> String {
        if let exact = values[message] { return exact }
        for template in templates {
            if let rendered = template.render(message) { return rendered }
        }
        for prefix in prefixes where message.hasPrefix(prefix) {
            return values[prefix]! + message.dropFirst(prefix.count)
        }
        return message
    }
}

private let interfaceLanguages = ["en", "zh-Hant"].reduce(into: [String: LanguageTable]()) {
    $0[$1] = LanguageTable($1)
}

/// For application-authored interface text. User notes, filenames and recognized text stay verbatim.
func L(_ key: String) -> String {
    let language = UserDefaults.standard.string(forKey: "classroom.language") ?? "zh-Hans"
    return interfaceLanguages[language]?.render(key) ?? key
}
