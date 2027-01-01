import Foundation
import Security
import SwiftUI
import UserNotifications

struct PaymentLine: Codable, Identifiable {
    struct Allocation: Codable, Identifiable {
        let id: Int
        let code, amount, currency: String
    }
    let id: Int
    let stamp, amount, currency, actor, kind, method: String
    let original, proof: Int?
    let reason: String?
    let parts: [Allocation]
}

struct Reservation: Codable, Identifiable {
    let payment_history: [PaymentLine]?
    let payment_methods: [String:String]?
    var payment_method: String?
    let id, version, guests: Int
    let room, unit, code, total, remaining, currency: String
    let deadline: Double?
    let slots: [String:String]
    let local_times: String?
    let required: String
    let requests: String?
    let options: [String]
    let refund_due, refund_paid, retained_fee: String?
    let can_settle: Bool?
    let correction_choices: [String:String]?
    let corrections: [String]?
    var correction_id: Int?
    var correction_amount, correction_reason: String?
    var refundable, fee_reason, refund_payment: String?
    var review_token, debt_reason: String?
    var name, phone, email, notes, start, end, slot, status, paid: String
}

struct MoveReview: Decodable, Identifiable {
    let token, currency: String
    let old, new: [String]
    let length, capacity: Bool
    let excess: String?
    var id: String { token }
}

private struct SaveResponse: Decodable {
    let ok: Bool
    let review: MoveReview?
}

struct ActivityItem: Decodable, Identifiable {
    let id, booking: Int
    let timestamp: Double
    let title: String
    let unread: Bool
}

struct Snapshot: Decodable {
    let name, slug, balance: String
    let hall: Bool
    let site, pending, arrivals, departures: Int
    let more, enabled: Bool
    let bookings: [Reservation]
    let notices: [ActivityItem]
    let older_unread: Bool?

    var unreadLabel: String? {
        if older_unread == true { return "50+" }
        let count = notices.filter { $0.unread }.count
        return count > 0 ? String(count) : nil
    }
}

private enum Keychain {
    static var key: [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: Bundle.main.bundleIdentifier ?? "LibyanBooking",
         kSecAttrAccount as String: "admin-session"]
    }

    static func read() -> String? {
        var lookup = key
        lookup[kSecReturnData as String] = true
        var result: CFTypeRef?
        guard SecItemCopyMatching(lookup as CFDictionary, &result) == errSecSuccess,
              let bytes = result as? Data else { return nil }
        return String(data: bytes, encoding: .utf8)
    }

    static func replace(_ token: String?) throws {
        let status = SecItemDelete(key as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound else { throw DeskError.storage }
        guard let token else { return }
        var entry = key
        entry[kSecValueData as String] = Data(token.utf8)
        entry[kSecAttrAccessible as String] = kSecAttrAccessibleWhenUnlockedThisDeviceOnly
        guard SecItemAdd(entry as CFDictionary, nil) == errSecSuccess else { throw DeskError.storage }
    }
}

enum DeskError: Error {
    case storage, rejected(String), expired
}

final class LockedOrigin: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

@MainActor
final class Desk: ObservableObject {
    static let origin = "https://libyanbooking.com"
    private let session = URLSession(configuration: .ephemeral, delegate: LockedOrigin(), delegateQueue: nil)
    @Published private(set) var token = Keychain.read()
    @Published var data: Snapshot?
    @Published var selected: Reservation?
    @Published var problem: String?
    @Published var locale = UserDefaults.standard.string(forKey: "locale") ?? "ar" {
        didSet { UserDefaults.standard.set(locale, forKey: "locale") }
    }
    @Published var filter = "requests"
    @Published var refreshedAt: Date?
    @Published var query = ""
    @Published var permission = false
    @Published var offset = 0
    private var generation = 0

    func t(_ en: String, _ ar: String) -> String { locale == "ar" ? ar : en }

    func label(_ key: String) -> String {
        switch key {
        case "pending": return t("On hold", "مؤقت")
        case "confirmed": return t("Confirmed", "مؤكد")
        case "checked_in": return t("Checked in", "تم الوصول")
        case "checked_out": return t("Checked out", "تمت المغادرة")
        case "cancelled": return t("Cancelled", "ملغى")
        case "Morning": return t("Morning", "صباحاً")
        case "Evening": return t("Evening", "مساءً")
        default: return key
        }
    }

    func explain(_ error: Error) -> String {
        switch error {
        case DeskError.rejected(let detail): return detail
        case DeskError.storage: return t("Unlock the phone and try again.", "افتح قفل الهاتف وحاول مرة أخرى.")
        case DeskError.expired: return t("Sign in again.", "سجل الدخول من جديد.")
        default: return t("Could not reach the service. Check your connection and retry.",
                          "تعذر الاتصال بالخدمة. تحقق من الشبكة وحاول مرة أخرى.")
        }
    }

    private func call<T: Decodable>(_ path: String, json: Data? = nil, params: [String: String] = [:]) async throws -> T {
        var url = URLComponents(string: Self.origin + "/mobile/v1/" + path)!
        url.queryItems = params.merging(["lang": locale]) { _, new in new }.map { URLQueryItem(name: $0.key, value: $0.value) }
        var request = URLRequest(url: url.url!, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 20)
        request.httpShouldHandleCookies = false
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        let original = token
        if let original { request.setValue("Bearer " + original, forHTTPHeaderField: "Authorization") }
        if let json {
            request.httpMethod = "POST"
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = json
        }
        let (bytes, response) = try await session.data(for: request)
        guard original == token else { throw CancellationError() }
        let code = (response as? HTTPURLResponse)?.statusCode ?? 0
        if code == 401 && original != nil {
            try clear()
            throw DeskError.expired
        }
        guard (200...299).contains(code) else {
            let message = (try? JSONDecoder().decode([String: String].self, from: bytes))?["detail"]
            throw DeskError.rejected(message ?? t("Request failed. Try again.", "تعذر تنفيذ الطلب. حاول مجدداً."))
        }
        return try JSONDecoder().decode(T.self, from: bytes)
    }

    func login(_ slug: String, _ user: String, _ password: String, _ code: String) async {
        do {
            let body = try JSONEncoder().encode(["slug": slug, "username": user, "password": password, "code": code, "locale": locale])
            let result: [String: String] = try await call("login", json: body)
            guard let value = result["token"] else { throw DeskError.storage }
            try Keychain.replace(value)
            token = value
        } catch { problem = explain(error) }
    }

    private func clear() throws {
        try Keychain.replace(nil)
        generation += 1
        selected = nil
        token = nil
        data = nil
        filter = "requests"
        query = ""
        offset = 0
        UNUserNotificationCenter.current().removeAllDeliveredNotifications()
    }

    func logout() async {
        do {
            let _: [String: Bool] = try await call("logout", json: Data("{}".utf8))
            try clear()
        } catch {
            try? clear()
            problem = t("Signed out locally. Server revocation was not verified. Disable notifications in Settings if needed.",
                        "تم الخروج محلياً. لم نتأكد من إلغاء الجلسة على الخادم. أوقف الإشعارات من الإعدادات عند الحاجة.")
        }
    }

    func refresh(quiet: Bool = false) async {
        guard token != nil else { return }
        generation += 1
        let index = generation
        do {
            let result: Snapshot = try await call("dashboard", params: ["view": filter, "q": query, "offset": String(offset)])
            if index == generation { data = result; refreshedAt = Date() }
        } catch {
            if !quiet && !Task.isCancelled { problem = explain(error) }
        }
    }

    func open(_ id: Int) async {
        do {
            let booking: Reservation = try await call("bookings/\(id)")
            selected = booking
        } catch { problem = explain(error) }
    }

    func save(_ item: Reservation) async throws -> MoveReview? {
        let result: SaveResponse = try await call("bookings/\(item.id)", json: JSONEncoder().encode(item))
        if let preview = result.review { return preview }
        guard result.ok else { throw DeskError.rejected(t("Reload and try again.", "حدّث الصفحة وحاول مجدداً.")) }
        selected = nil
        await refresh()
        return nil
    }

    func read(through id: Int) async {
        do {
            let _: [String: Bool] = try await call("read/\(id)", json: Data("{}".utf8))
            await refresh()
        } catch { problem = explain(error) }
    }

    func register(_ device: String?) async {
        guard token != nil else { return }
        do {
            var fields = ["locale": locale]
            fields["token"] = device
            let _: [String: Bool] = try await call("device", json: JSONEncoder().encode(fields))
            await refresh()
        } catch { problem = explain(error) }
    }
}
