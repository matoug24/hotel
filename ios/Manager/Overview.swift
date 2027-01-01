import SwiftUI

struct Overview: View {
    @EnvironmentObject var desk: Desk
    let registrationFailed: Bool
    let enable: () -> Void
    @State private var confirmingRead = false
    @State private var readThrough = 0
    @State private var confirmingLogout = false

    var body: some View {
        TabView {
            NavigationStack {
                Group {
                    if let info = desk.data {
                        reservations(info)
                    } else {
                        VStack(spacing: 16) {
                            ProgressView()
                            Button(desk.t("Retry", "إعادة المحاولة")) { Task { await desk.refresh() } }
                        }
                    }
                }
                .navigationTitle(desk.data?.name ?? "LibyanBooking")
                .toolbar {
                    Button { Task { await desk.refresh() } } label: {
                        Label(desk.t("Refresh", "تحديث"), systemImage: "arrow.clockwise")
                    }
                }
            }
            .tabItem { Label(desk.t("Bookings", "الحجوزات"), systemImage: "calendar") }
            .badge(desk.data?.pending ?? 0)
            NavigationStack { activity }
                .tabItem { Label(desk.t("Alerts", "التنبيهات"), systemImage: "bell") }
                .badge(desk.data?.unreadLabel.map { Text(verbatim: $0) })
            NavigationStack { account }
                .tabItem { Label(desk.t("Account", "الحساب"), systemImage: "person.crop.circle") }
        }
    }

    private func metric(_ name: String, _ value: Int) -> some View {
        VStack(spacing: 6) {
            Text(String(value)).font(.title.bold()).monospacedDigit()
            Text(name).font(.caption).multilineTextAlignment(.center)
        }.frame(maxWidth: .infinity)
    }

    private func reservations(_ info: Snapshot) -> some View {
        List {
            Section {
                HStack {
                    metric(desk.t("On hold", "مؤقت"), info.pending)
                    Divider()
                    if info.hall {
                        metric(desk.t("Events today", "مناسبات اليوم"), info.arrivals)
                    } else {
                        metric(desk.t("Arrivals today", "وصول اليوم"), info.arrivals)
                        Divider()
                        metric(desk.t("Departures today", "مغادرة اليوم"), info.departures)
                    }
                }.padding(.vertical, 10).foregroundStyle(.white)
            }.listRowBackground(Color(red: 0.04, green: 0.32, blue: 0.31))
            Section {
                LabeledContent(desk.t("Balance due · next 7 days", "المستحق خلال ٧ أيام"), value: info.balance)
                    .font(.subheadline)
            }
            if !desk.permission || !info.enabled || registrationFailed {
                Section {
                    notificationSettings
                }
            }
            Section {
                if let refreshed = desk.refreshedAt {
                    HStack { Text(desk.t("Last refreshed", "آخر تحديث")); Text(refreshed, style: .time) }.font(.caption)
                }
                Picker(desk.t("View", "عرض"), selection: $desk.filter) {
                    Text(desk.t("Holds", "مؤقت")).tag("requests")
                    Text(desk.t("Today", "اليوم")).tag("today")
                    Text(desk.t("Upcoming", "القادمة")).tag("upcoming")
                    Text(desk.t("All", "الكل")).tag("all")
                }.pickerStyle(.segmented)
                HStack {
                    TextField(desk.t("Name, phone or code", "الاسم أو الهاتف أو رقم الحجز"), text: $desk.query)
                        .submitLabel(.search).onSubmit { reload() }
                    if !desk.query.isEmpty {
                        Button { desk.query = ""; reload() } label: { Image(systemName: "xmark.circle.fill") }
                    }
                    Button { reload() } label: { Image(systemName: "magnifyingglass") }
                }.buttonStyle(.borderless)
            }
            Section {
                if info.bookings.isEmpty {
                    Text(desk.t("No matching bookings", "لا توجد حجوزات مطابقة")).foregroundStyle(.secondary)
                }
                ForEach(info.bookings) { b in
                    Button { Task { await desk.open(b.id) } } label: {
                        VStack(alignment: .leading, spacing: 7) {
                            HStack {
                                Text(b.name).font(.headline).foregroundStyle(.primary)
                                Spacer()
                                Text(desk.label(b.status)).font(.caption.bold())
                            }
                            Text(b.room + " · " + b.unit).foregroundStyle(.secondary)
                            Text(b.local_times ?? (b.start + " · " + b.end))
                                .font(.subheadline.monospacedDigit())
                            if let deadline = b.deadline {
                                HStack {
                                    Image(systemName: "timer")
                                    Text(Date(timeIntervalSince1970: deadline), style: .relative)
                                }.font(.caption).foregroundStyle(.orange)
                            }
                        }.padding(.vertical, 3)
                    }
                }
                if desk.offset > 0 || info.more {
                    HStack {
                        Button(desk.t("Previous", "السابق")) {
                            desk.offset = max(0, desk.offset - 50)
                            Task { await desk.refresh() }
                        }.disabled(desk.offset == 0)
                        Spacer()
                        Button(desk.t("Next", "التالي")) {
                            desk.offset += 50
                            Task { await desk.refresh() }
                        }.disabled(!info.more)
                    }.buttonStyle(.borderless)
                }
            }
        }.refreshable { await desk.refresh() }
        .onChange(of: desk.filter) { _, _ in reload() }
    }

    private func reload() {
        desk.offset = 0
        Task { await desk.refresh() }
    }

    @ViewBuilder private var notificationSettings: some View {
        if !desk.permission || registrationFailed {
            Button(action: enable) {
                Label(desk.t("Enable booking notifications", "تفعيل إشعارات الحجوزات"), systemImage: "bell.badge")
            }
            if registrationFailed { Text(desk.t("Registration failed. Tap to retry.", "تعذر التسجيل. اضغط لإعادة المحاولة.")) }
        } else if desk.data?.enabled == true {
            Label(desk.t("Push notifications enabled", "الإشعارات مفعلة"), systemImage: "bell.fill")
        } else {
            Text(desk.t("Push delivery isn't connected yet. Check the Alerts tab for updates.",
                        "لم يتصل إرسال الإشعارات بعد. راجع تبويب التنبيهات للمستجدات.")).font(.footnote)
        }
    }

    private var activity: some View {
        List {
            Section { notificationSettings }
            if desk.data?.older_unread == true {
                Text(desk.t("50+ unread alerts. Only the latest 50 are shown.",
                            "أكثر من ٥٠ تنبيهاً غير مقروء. تظهر أحدث ٥٠ فقط."))
                    .font(.footnote)
            }
            Section(desk.t("Latest activity", "آخر التحديثات")) {
                if desk.data?.notices.isEmpty != false {
                    Text(desk.t("No alerts yet", "لا توجد تنبيهات حالياً"))
                }
                ForEach(desk.data?.notices ?? []) { item in
                    Button { Task { await desk.open(item.booking) } } label: {
                        HStack {
                            if item.unread { Circle().fill(.teal).frame(width: 8, height: 8) }
                            VStack(alignment: .leading, spacing: 5) {
                                Text(item.title).fontWeight(item.unread ? .bold : .regular)
                                Text(Date(timeIntervalSince1970: item.timestamp), style: .relative)
                                    .font(.caption).foregroundStyle(.secondary)
                            }
                        }
                    }
                }
            }
        }.navigationTitle(desk.t("Alerts", "التنبيهات"))
        .toolbar {
            Button(desk.t("Mark all read", "تحديد الكل كمقروء")) {
                guard let latest = desk.data?.notices.first else { return }
                readThrough = latest.id
                confirmingRead = true
            }.disabled(desk.data?.unreadLabel == nil)
        }
        .confirmationDialog(desk.t("Mark all alerts as read?", "تحديد كل التنبيهات كمقروءة؟"),
                            isPresented: $confirmingRead, titleVisibility: .visible) {
            Button(desk.t("Mark all read", "تحديد الكل كمقروء")) {
                let id = readThrough
                Task { await desk.read(through: id) }
            }
        } message: {
            Text(desk.t("This includes older alerts outside this list. New alerts will stay unread.",
                        "يشمل هذا التنبيهات الأقدم خارج القائمة. ستبقى التنبيهات الجديدة غير مقروءة."))
        }.refreshable { await desk.refresh() }
    }

    private var account: some View {
        Form {
            Section {
                Text(desk.data?.name ?? "LibyanBooking").bold()
                LanguageButton()
                if let slug = desk.data?.slug, let url = URL(string: Desk.origin + "/" + slug + "/admin") {
                    Link(desk.t("Full dashboard in Safari", "لوحة الإدارة الكاملة في سفاري"), destination: url)
                }
            }
            Section { notificationSettings }
            Section {
                Button(desk.t("Sign out", "خروج"), role: .destructive) { confirmingLogout = true }
            }
        }.navigationTitle(desk.t("Account", "الحساب"))
        .confirmationDialog(desk.t("Sign out of this device?", "تسجيل الخروج من هذا الجهاز؟"), isPresented: $confirmingLogout) {
            Button(desk.t("Sign out", "خروج"), role: .destructive) { Task { await desk.logout() } }
        }
    }
}
