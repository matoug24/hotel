import SwiftUI

struct Editor: View {
    @EnvironmentObject var desk: Desk
    @Environment(\.dismiss) private var dismiss
    let original: Reservation
    @State private var item: Reservation
    @State private var busy = false
    @State private var confirm = false
    @State private var problem: String?

    init(item: Reservation) {
        original = item
        _item = State(initialValue: item)
    }

    private static let day: DateFormatter = {
        let format = DateFormatter()
        format.locale = Locale(identifier: "en_US_POSIX")
        format.calendar = Calendar(identifier: .gregorian)
        format.timeZone = TimeZone(identifier: "Africa/Tripoli")
        format.dateFormat = "yyyy-MM-dd"
        return format
    }()

    private func date(_ value: Binding<String>) -> Binding<Date> {
        Binding(get: { Self.day.date(from: value.wrappedValue) ?? Date() },
                set: { value.wrappedValue = Self.day.string(from: $0) })
    }

    private var closed: Bool { ["checked_out", "cancelled"].contains(original.status) }
    private var cancelling: Bool { item.status == "cancelled" }
    private var moved: Bool { item.start != original.start || item.end != original.end || item.slot != original.slot }
    private var paid: String {
        item.paid.map { ch in ch.wholeNumberValue.map { String($0) } ?? String(ch) }
            .joined().replacingOccurrences(of: "٫", with: ".").replacingOccurrences(of: ",", with: ".")
    }

    private var actionTitle: String {
        if cancelling { return desk.t("Cancel reservation", "إلغاء الحجز") }
        if item.status == "confirmed" && original.status == "pending" {
            return desk.t("Confirm payment and booking", "تأكيد الدفع والحجز")
        }
        return desk.t("Save changes", "حفظ التعديلات")
    }

    private func save() {
        var changed = item
        changed.paid = paid
        guard !changed.paid.isEmpty else {
            problem = desk.t("Enter the amount received.", "أدخل المبلغ المستلم.")
            return
        }
        busy = true
        Task {
            defer { busy = false }
            do { try await desk.save(changed) }
            catch { problem = desk.explain(error) }
        }
    }

    var body: some View {
        NavigationStack {
            Form {
                Section(item.room) {
                    LabeledContent(desk.t("Unit", "الوحدة"), value: item.unit)
                    LabeledContent(desk.t("Guests", "الضيوف"), value: String(item.guests))
                    if let value = item.deadline {
                        LabeledContent(desk.t("Pay by · Tripoli", "مهلة الدفع · طرابلس")) {
                            Text(Date(timeIntervalSince1970: value), format: .dateTime.day().month().hour().minute())
                        }
                    }
                    let digits = item.phone.compactMap { $0.wholeNumberValue }.map { String($0) }.joined()
                    if !digits.isEmpty, let link = URL(string: "tel:" + (item.phone.hasPrefix("+") ? "+" : "") + digits) {
                        Link(destination: link) { Label(item.phone, systemImage: "phone.fill") }
                    }
                }
                if let requests = item.requests, !requests.isEmpty {
                    Section(desk.t("Guest requests", "طلبات الضيوف")) {
                        Text(requests)
                        if let slug = desk.data?.slug, let url = URL(string: Desk.origin + "/" + slug + "/admin/desk?booking_id=" + String(item.id)) {
                            Link(desk.t("Review proof and respond in Safari", "عرض الإثبات والرد في سفاري"), destination: url)
                        }
                    }
                }
                Section(desk.t("Guest details", "بيانات الضيف")) {
                    TextField(desk.t("Name", "الاسم"), text: $item.name)
                    TextField(desk.t("Phone", "الهاتف"), text: $item.phone).keyboardType(.phonePad)
                    TextField(desk.t("Email", "البريد الإلكتروني"), text: $item.email)
                        .keyboardType(.emailAddress).textInputAutocapitalization(.never)
                    TextField(desk.t("Staff notes", "ملاحظات الموظفين"), text: $item.notes, axis: .vertical)
                }.disabled(closed)
                Section(desk.t("Reservation", "الحجز")) {
                    DatePicker(desk.t("Start", "البداية"), selection: date($item.start), displayedComponents: .date)
                    if item.slot.isEmpty {
                        DatePicker(desk.t("Departure", "المغادرة"), selection: date($item.end), displayedComponents: .date)
                    } else {
                        Picker(desk.t("Session", "الفترة"), selection: $item.slot) {
                            ForEach(item.slots.keys.sorted(), id: \.self) { key in
                                Text(item.slots[key] ?? key).tag(key)
                            }
                        }
                    }
                    if moved {
                        Text(desk.t("The server will check availability and recalculate the price for new dates.",
                                    "سيتحقق الخادم من التوفر ويعيد حساب السعر للمواعيد الجديدة.")).font(.footnote)
                    }
                }.disabled(closed || cancelling)
                Section(desk.t("Payment", "الدفع")) {
                    LabeledContent(desk.t("Current total", "الإجمالي الحالي"), value: original.total + " " + item.currency)
                    LabeledContent(desk.t("Current balance", "المتبقي حالياً"), value: original.remaining + " " + item.currency)
                    if original.status == "pending" {
                        LabeledContent(desk.t("Minimum payment", "الحد الأدنى للدفع"), value: original.required + " " + item.currency)
                    }
                    Picker(desk.t("Status", "الحالة"), selection: $item.status) {
                        ForEach(item.options, id: \.self) { state in Text(desk.label(state)).tag(state) }
                    }
                    HStack {
                        Text(desk.t("Total received", "إجمالي المقبوض"))
                        TextField("0", text: $item.paid).keyboardType(.decimalPad).multilineTextAlignment(.trailing)
                        Text(item.currency)
                    }
                    if cancelling {
                        Text(desk.t("Reconcile any refund before setting paid to zero. The app does not transfer funds.",
                                    "سوِّ أي مبلغ مسترد قبل تصفير المدفوع. التطبيق لا يحوّل أموالاً.")).font(.footnote)
                    }
                }.disabled(closed)
                if !closed {
                    Button(actionTitle, role: cancelling ? .destructive : nil) { confirm = true }
                        .disabled(busy || item.name.isEmpty)
                }
            }
            .environment(\.timeZone, TimeZone(identifier: "Africa/Tripoli")!)
            .environment(\.calendar, Calendar(identifier: .gregorian))
            .navigationTitle(item.code).navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button(desk.t("Close", "إغلاق")) { dismiss() }.disabled(busy)
                }
            }
            .confirmationDialog(actionTitle, isPresented: $confirm, titleVisibility: .visible) {
                Button(actionTitle, role: cancelling ? .destructive : nil) { save() }
            } message: {
                Text(item.name + " · " + desk.label(item.status) + " · " + paid + " " + item.currency)
            }
            .alert(desk.t("Unable to save", "تعذر الحفظ"),
                   isPresented: Binding(get: { problem != nil }, set: { if !$0 { problem = nil } })) {
                Button(desk.t("OK", "حسناً")) { problem = nil }
            } message: { Text(problem ?? "") }
        }.interactiveDismissDisabled(busy)
    }
}
