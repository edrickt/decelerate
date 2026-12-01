import Foundation

/// Persistence for Decelerate preferences.
///
/// A tiny `UserDefaults` wrapper: no Core Data, no files, so writes go straight
/// to `UserDefaults` and there is nothing to corrupt. The HID layer is the
/// only thing that touches system-wide state.
struct PreferencesStore {
    private let defaults: UserDefaults
    private enum Key {
        static let trackpad = "pointer.trackpad"
        static let mouse = "pointer.mouse"
        static let launchAtLogin = "general.launchAtLogin"
        static let showDockIcon = "general.showDockIcon"
        static let accelerationOriginals = "system.accelerationOriginals"
        static let accelerationWrites = "system.accelerationWrites"
        static let scrollOriginals = "system.scrollOriginals"
        static let scrollWrites = "system.scrollWrites"
    }

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
    }

    func load() -> [PointerClass: CategoryPreferences] {
        var result: [PointerClass: CategoryPreferences] = [:]
        result[.trackpad] = decode(Key.trackpad) ?? CategoryPreferences()
        result[.mouse] = decode(Key.mouse) ?? CategoryPreferences()
        // Only the mouse card offers the scroll-invert toggle
        // (`PointerClassCard`), and the documented behavior is that inverting
        // flips the wheel while the trackpad keeps macOS's direction. A stored
        // `invertScroll` of `true` for the trackpad can only come from a
        // hand-edited/imported blob or an older build, so it is dropped here
        // instead of inverting trackpad scrolling with no way to turn it back
        // off. The stored blob is left as it is; this is the value the app uses.
        if var trackpad = result[.trackpad] {
            trackpad.invertScroll = false
            result[.trackpad] = trackpad
        }
        return result
    }

    func save(_ preferences: [PointerClass: CategoryPreferences]) {
        for (pointerClass, value) in preferences {
            encode(value, forKey: key(for: pointerClass))
        }
    }

    var launchAtLogin: Bool {
        get { defaults.bool(forKey: Key.launchAtLogin) }
        nonmutating set { defaults.set(newValue, forKey: Key.launchAtLogin) }
    }

    var showDockIcon: Bool {
        get { defaults.bool(forKey: Key.showDockIcon) }
        nonmutating set { defaults.set(newValue, forKey: Key.showDockIcon) }
    }

    // MARK: - Snapshot of the user's original HID parameters, so Decelerate can
    // put the Mac back exactly as it was, including after a crash, because the
    // snapshot survives relaunch.

    func saveAccelerationOriginals(_ values: [String: Int32]) {
        encode(values, forKey: Key.accelerationOriginals)
    }

    func loadAccelerationOriginals() -> [String: Int32] {
        decode(Key.accelerationOriginals) ?? [:]
    }

    func clearAccelerationOriginals() {
        defaults.removeObject(forKey: Key.accelerationOriginals)
    }

    /// Values Decelerate last wrote into the HID parameter dictionary. They are
    /// persisted so a crash or relaunch can still tell Decelerate's own output
    /// (for example an index-scaled value) apart from the user's own setting
    /// when rebuilding the snapshot of the original parameters.
    func saveAccelerationWrites(_ values: [String: Int32]) {
        encode(values, forKey: Key.accelerationWrites)
    }

    func loadAccelerationWrites() -> [String: Int32] {
        decode(Key.accelerationWrites) ?? [:]
    }

    func clearAccelerationWrites() {
        defaults.removeObject(forKey: Key.accelerationWrites)
    }

    // MARK: - Scroll snapshot (same crash-safe pattern as pointer)

    func saveScrollOriginals(_ values: [String: Int32]) {
        encode(values, forKey: Key.scrollOriginals)
    }

    func loadScrollOriginals() -> [String: Int32] {
        decode(Key.scrollOriginals) ?? [:]
    }

    func clearScrollOriginals() {
        defaults.removeObject(forKey: Key.scrollOriginals)
    }

    func saveScrollWrites(_ values: [String: Int32]) {
        encode(values, forKey: Key.scrollWrites)
    }

    func loadScrollWrites() -> [String: Int32] {
        decode(Key.scrollWrites) ?? [:]
    }

    func clearScrollWrites() {
        defaults.removeObject(forKey: Key.scrollWrites)
    }

    // MARK: - Helpers

    private func key(for pointerClass: PointerClass) -> String {
        switch pointerClass {
        case .trackpad: return Key.trackpad
        case .mouse: return Key.mouse
        }
    }

    private func encode<T: Encodable>(_ value: T, forKey key: String) {
        guard let data = try? JSONEncoder().encode(value) else { return }
        defaults.set(data, forKey: key)
    }

    private func decode<T: Decodable>(_ key: String) -> T? {
        guard let data = defaults.data(forKey: key) else { return nil }
        // A throw here now only means "not a JSON object we can read", because
        // `CategoryPreferences` decodes each field independently, so a single
        // wrong-typed field no longer throws the whole blob away.
        return try? JSONDecoder().decode(T.self, from: data)
    }
}
