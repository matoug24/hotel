import SwiftUI
import UIKit
import UserNotifications

final class PushDelegate: NSObject, UIApplicationDelegate, ObservableObject, UNUserNotificationCenterDelegate {
    @Published var device: String?
    @Published var failed = false
    @Published var target: [Int] = []
    @Published var changed = 0

    func application(_ application: UIApplication, didFinishLaunchingWithOptions options: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        UNUserNotificationCenter.current().delegate = self
        return true
    }

    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
        failed = false
        device = deviceToken.map { String(format: "%02x", $0) }.joined()
    }

    func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {
        failed = true
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        DispatchQueue.main.async { self.changed += 1 }
        completionHandler([.banner, .sound, .list])
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                withCompletionHandler completionHandler: @escaping () -> Void) {
        let fields = response.notification.request.content.userInfo
        if let site = fields["site"] as? Int, let booking = fields["booking"] as? Int {
            DispatchQueue.main.async { self.target = [site, booking] }
        }
        completionHandler()
    }
}

@main
struct ManagerApp: App {
    @UIApplicationDelegateAdaptor(PushDelegate.self) private var pushes
    @StateObject private var desk = Desk()
    @Environment(\.scenePhase) private var phase

    @MainActor
    func syncNotifications(ask: Bool = false) async {
        guard desk.token != nil else { return }
        let center = UNUserNotificationCenter.current()
        let current = await center.notificationSettings()
        if ask && current.authorizationStatus == .denied {
            if let url = URL(string: UIApplication.openSettingsURLString) {
                _ = await UIApplication.shared.open(url)
            }
            return
        }
        if ask && current.authorizationStatus == .notDetermined {
            _ = try? await center.requestAuthorization(options: [.alert, .sound])
        }
        let status = await center.notificationSettings()
        desk.permission = [.authorized, .provisional, .ephemeral].contains(status.authorizationStatus)
        if desk.permission {
            UIApplication.shared.registerForRemoteNotifications()
            guard pushes.device != nil else { return }
        }
        await desk.register(desk.permission ? pushes.device : nil)
    }

    @MainActor
    func route() async {
        guard pushes.target.count == 2, let site = desk.data?.site else { return }
        let target = pushes.target
        pushes.target = []
        if site == target[0] {
            if desk.selected?.id != target[1] { desk.selected = nil }
            await desk.open(target[1])
        }
        else { await desk.refresh() }
    }

    var body: some Scene {
        WindowGroup {
            Group {
                if desk.token == nil {
                    LoginScreen()
                } else {
                    Overview(registrationFailed: pushes.failed, enable: { Task { await syncNotifications(ask: true) } })
                        .sheet(item: $desk.selected) { reservation in
                            Editor(item: reservation)
                        }
                }
            }
            .environmentObject(desk)
            .environment(\.layoutDirection, desk.locale == "ar" ? .rightToLeft : .leftToRight)
            .environment(\.locale, Locale(identifier: desk.locale))
            .tint(Color(red: 0.04, green: 0.47, blue: 0.43))
            .overlay {
                if phase != .active { Color(uiColor: .systemBackground).ignoresSafeArea() }
            }
            .task(id: desk.token) {
                guard desk.token != nil else { return }
                await desk.refresh()
                await route()
                await syncNotifications()
                while !Task.isCancelled {
                    do { try await Task.sleep(for: .seconds(40)) } catch { return }
                    if phase == .active { await desk.refresh(quiet: true) }
                }
            }
            .onChange(of: phase) { _, value in
                if value == .active && desk.token != nil {
                    Task { await desk.refresh(); await route(); await syncNotifications() }
                }
            }
            .onChange(of: pushes.changed) { _, _ in Task { await desk.refresh(quiet: true) } }
            .onChange(of: pushes.target) { _, _ in Task { await route() } }
            .onChange(of: pushes.device) { _, value in Task { await desk.register(value) } }
            .onChange(of: desk.locale) { _, _ in Task { await syncNotifications() } }
            .alert(desk.t("LibyanBooking", "ليبيان بوكينج"),
                   isPresented: Binding(get: { desk.problem != nil }, set: { if !$0 { desk.problem = nil } })) {
                Button(desk.t("OK", "حسناً")) { desk.problem = nil }
            } message: { Text(desk.problem ?? "") }
        }
    }
}

struct LanguageButton: View {
    @EnvironmentObject var desk: Desk
    var body: some View {
        Button(desk.t("العربية", "English")) { desk.locale = desk.locale == "en" ? "ar" : "en" }
    }
}

struct LoginScreen: View {
    @EnvironmentObject var desk: Desk
    @State private var slug = ""
    @State private var user = ""
    @State private var password = ""
    @State private var code = ""
    @State private var waiting = false

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    Label("LibyanBooking", systemImage: "building.2.fill").font(.title.bold()).foregroundStyle(.teal)
                    Text(desk.t("Property management", "إدارة المنشأة")).foregroundStyle(.secondary)
                }
                Section(desk.t("Administrator sign-in", "دخول مدير المنشأة")) {
                    TextField(desk.t("Listing ID · yasmine", "معرّف المنشأة · yasmine"), text: $slug)
                    TextField(desk.t("Username", "اسم المستخدم"), text: $user).textContentType(.username)
                    SecureField(desk.t("Password", "كلمة المرور"), text: $password).textContentType(.password)
                    TextField(desk.t("Authenticator code, if enabled", "رمز المصادقة عند التفعيل"), text: $code).textContentType(.oneTimeCode).keyboardType(.numberPad)
                }.autocorrectionDisabled().textInputAutocapitalization(.never)
                Button {
                    waiting = true
                    Task { await desk.login(slug, user, password, code); password = ""; code = ""; waiting = false }
                } label: {
                    if waiting { ProgressView() } else { Text(desk.t("Sign in", "دخول")).bold() }
                }.disabled(waiting || user.isEmpty || password.isEmpty || slug.isEmpty)
                Text(desk.t("Use your original LibyanBooking listing ID even if your site has its own domain.",
                            "استخدم معرّف منشأتك الأصلي حتى بعد ربط نطاقك الخاص.")).font(.footnote)
            }
            .toolbar { LanguageButton() }
        }
    }
}
