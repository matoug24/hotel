import SwiftUI

struct Editor: View {
    @EnvironmentObject var desk: Desk
    @Environment(\.dismiss) private var dismiss
    let original: Reservation
    @State private var item: Reservation
    @State private var busy = false
    @State private var confirm = false
    @State private var review: MoveReview?
    @State private var receiptMethod = ""
    @State private var returnMethod = ""
    @State private var correctionID = ""
    @State private var correctionAmount = ""
    @State private var correctionReason = ""
    @State private var refundable = ""
    @State private var feeReason = ""
    @State private var returned = ""
    @State private var confirmReturn = false
    @State private var reason = ""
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
    private var paid: String { normalized(item.paid) }
    private func normalized(_ text: String) -> String {
        text.map { ch in ch.wholeNumberValue.map { String($0) } ?? String(ch) }
            .joined().replacingOccurrences(of: "٫", with: ".").replacingOccurrences(of: ",", with: ".")
    }

    private var confirmationMessage: String {
        let amount = cancelling ? original.paid : paid
        return "\(item.name) · \(desk.label(item.status)) · \(amount) \(item.currency)"
    }

    private var actionTitle: String {
        if cancelling { return desk.t("Cancel reservation", "إلغاء الحجز") }
        if item.status == "confirmed" && original.status == "pending" {
            return desk.t("Confirm payment and booking", "تأكيد الدفع والحجز")
        }
        return desk.t("Save changes", "حفظ التعديلات")
    }

    @ViewBuilder
    private func methodPicker(_ selection: Binding<String>, refund: Bool) -> some View {
        if let methods = original.payment_methods, !methods.isEmpty {
            Picker(refund ? desk.t("Refund method", "طريقة الاسترداد") :
                    desk.t("Payment method", "طريقة الدفع"), selection: selection) {
                Text(desk.t("Select method", "اختر الطريقة")).tag("")
                ForEach(methods.keys.sorted(), id: \.self) { key in
                    Text(methods[key] ?? key).tag(key)
                }
            }
        }
    }

    private func entryView(_ line: PaymentLine) -> some View {
        let label = line.kind == "received" ? desk.t("Payment", "دفعة") :
            (line.kind == "corrections" ? desk.t("Correction", "تصحيح") :
                desk.t("Refund or legacy adjustment", "استرداد أو تسوية سابقة"))
        return VStack(alignment: .leading, spacing: 5) {
            Text(label + " #\(line.id) · " + line.amount + " " + line.currency).bold()
            Text(line.stamp + " · " + line.actor).font(.footnote)
            Text(original.payment_methods?[line.method] ?? desk.t("Unknown method", "طريقة غير معروفة"))
            if let source = line.original {
                Text(desk.t("Original payment", "الدفعة الأصلية") + " #\(source) · " + (line.reason ?? ""))
            }
            if let proof = line.proof {
                Text(desk.t("Proof", "إثبات") + " #\(proof)")
            }
            ForEach(line.parts) { part in
                Text(part.code + " · #\(part.id) · " + part.amount + " " + part.currency)
                    .font(.footnote)
            }
        }
    }

    private func settlement(_ limit: String) -> some View {
        Section(desk.t("Refund decision", "قرار الاسترداد") + " · " + limit + " " + item.currency) {
            TextField(desk.t("Amount to refund", "المبلغ المسترد"), text: $refundable).keyboardType(.decimalPad)
            TextField(desk.t("Guest-visible reason for any retained fee", "سبب الرسوم المحتجزة للضيف"), text: $feeReason, axis: .vertical)
            Text(desk.t("Record actual refunds separately after returning the money.", "سجّل المبلغ المسترد بشكل منفصل بعد إعادة المال.")).font(.footnote)
        }
    }

    private func save(_ token: String? = nil, repayment: Bool = false, correcting: Bool = false) {
        var changed = repayment || correcting ? original : item
        changed.paid = repayment || cancelling || correcting ? original.paid : paid
        if correcting {
            changed.correction_id = Int(correctionID)
            changed.correction_amount = normalized(correctionAmount)
            changed.correction_reason = correctionReason
        } else if repayment {
            changed.refund_payment = normalized(returned)
        } else if cancelling || token != nil {
            changed.refundable = refundable.isEmpty ? nil : normalized(refundable)
            changed.fee_reason = feeReason
        }
        let channel = repayment ? returnMethod : receiptMethod
        changed.payment_method = correcting || channel.isEmpty ? nil : channel
        changed.review_token = token
        changed.debt_reason = reason
        guard !changed.paid.isEmpty else {
            problem = desk.t("Enter the amount received.", "أدخل المبلغ المستلم.")
            return
        }
        busy = true
        Task {
            defer { busy = false }
            do { review = try await desk.save(changed) }
            catch { problem = desk.explain(error) }
        }
    }

    private func actionLabel(_ state: String) -> String {
        if state == "cancelled" && state != original.status { return desk.t("Cancel", "إلغاء") }
        if state == "confirmed" && original.status == "pending" { return desk.t("Confirm", "تأكيد") }
        return desk.label(state)
    }

    var body: some View {
        NavigationStack {
            Form {
                Section(item.room) {
                    Text(original.name).font(.headline)
                    LabeledContent(desk.t("Current balance", "المتبقي حالياً"),
                                   value: original.remaining + " " + item.currency)
                    if let times = original.local_times { Text(desk.t("Tripoli", "طرابلس") + " · " + times).font(.subheadline.monospacedDigit()) }
                    if !item.unit.isEmpty {
                        LabeledContent(desk.t("Unit", "الوحدة"), value: item.unit)
                    }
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
                        if let slug = desk.data?.slug, let url = URL(string: Desk.origin + "/" + slug + "/admin/desk?tab=requests&state=open&booking_id=" + String(item.id)) {
                            Link(desk.t("Review proof and respond in Safari", "عرض الإثبات والرد في سفاري"), destination: url)
                        }
                    }
                }
                Section(desk.t("Booking actions", "إجراءات الحجز")) {
                    LabeledContent(desk.t("Current total", "الإجمالي الحالي"), value: original.total + " " + item.currency)
                    if original.status == "pending" {
                        LabeledContent(desk.t("Minimum payment", "الحد الأدنى للدفع"), value: original.required + " " + item.currency)
                    }
                    Picker(desk.t("Status", "الحالة"), selection: $item.status) {
                        ForEach(item.options, id: \.self) { state in Text(actionLabel(state)).tag(state) }
                    }.pickerStyle(.segmented)
                    HStack {
                        Text(desk.t("Total received", "إجمالي المقبوض"))
                        TextField("0", text: $item.paid).disabled(cancelling).keyboardType(.decimalPad).multilineTextAlignment(.trailing)
                        Text(item.currency)
                    }
                    if !cancelling {
                        methodPicker($receiptMethod, refund: false)
                    }
                    if item.status == "checked_out" {
                        TextField(desk.t("Reason if balance remains", "سبب المغادرة برصيد مستحق"), text: $reason)
                    }
                }.disabled(closed)
                if cancelling && !closed && original.can_settle == true && (Double(original.paid) ?? 0) > 0 {
                    settlement(original.paid)
                }
                if !closed {
                    Button(actionTitle, role: cancelling ? .destructive : nil) { confirm = true }
                        .disabled(busy || item.name.isEmpty)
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
                if let lines = original.payment_history, !lines.isEmpty {
                    Section(desk.t("Payment timeline · Tripoli", "سجل المدفوعات · طرابلس")) {
                        ForEach(lines) { line in entryView(line) }
                    }
                } else if let history = original.corrections, !history.isEmpty {
                    Section(desk.t("Payment corrections", "تصحيحات الدفع")) {
                        ForEach(history.indices, id: \.self) { i in Text(history[i]) }
                    }
                }
                if let options = original.correction_choices, !options.isEmpty, original.can_settle == true {
                    Section(desk.t("Correct a payment entry", "تصحيح دفعة مسجلة")) {
                        Picker(desk.t("Original payment", "الدفعة الأصلية"), selection: $correctionID) {
                            Text("—").tag("")
                            ForEach(options.keys.sorted(), id: \.self) { key in
                                Text("#" + key + " · " + (options[key] ?? "")).tag(key)
                            }
                        }
                        TextField(desk.t("Reduce recorded payment by", "تخفيض الدفعة بمقدار"), text: $correctionAmount).keyboardType(.decimalPad)
                        TextField(desk.t("Reason shown to guest", "السبب الظاهر للضيف"), text: $correctionReason)
                        Button(desk.t("Record correction only", "تسجيل التصحيح فقط")) { save(correcting: true) }
                            .disabled(busy || correctionID.isEmpty || correctionAmount.isEmpty || correctionReason.isEmpty)
                    }
                }
                if let due = original.refund_due, original.can_settle == true {
                    Section(desk.t("Refunds", "الاسترداد")) {
                        LabeledContent(desk.t("Retained fee", "رسوم محتجزة"), value: original.retained_fee ?? "0")
                        LabeledContent(desk.t("Refunded", "المسترد"), value: original.refund_paid ?? "0")
                        LabeledContent(desk.t("Refund due", "المتبقي للاسترداد"), value: due)
                        if (Double(due) ?? 0) > 0 {
                            TextField(desk.t("Amount just returned", "المبلغ المعاد الآن"), text: $returned).keyboardType(.decimalPad)
                            methodPicker($returnMethod, refund: true)
                            Button(desk.t("Record refund", "تسجيل الاسترداد")) { confirmReturn = true }
                                .disabled(busy || returned.isEmpty)
                                .confirmationDialog(desk.t("Confirm money returned", "تأكيد إعادة المبلغ"), isPresented: $confirmReturn) {
                                    Button(returned + " " + item.currency) { save(repayment: true) }
                                }
                        }
                    }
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
                Text(verbatim: confirmationMessage)
            }
            .sheet(item: $review) { quote in
                NavigationStack {
                    Form {
                        let labels = [desk.t("Total", "الإجمالي"), desk.t("Discount", "الخصم"), desk.t("Balance", "المتبقي")]
                        ForEach(labels.indices, id: \.self) { index in
                            LabeledContent(labels[index], value: quote.old[index] + " → " + quote.new[index] + " " + quote.currency)
                        }
                        if quote.length { Text(desk.t("Override stay length", "تجاوز مدة الإقامة")) }
                        if quote.capacity { Text(desk.t("Override capacity", "تجاوز السعة")) }
                        if let excess = quote.excess, (Double(excess) ?? 0) > 0 {
                            settlement(excess)
                        }
                        Button(desk.t("Accept and save", "موافقة وحفظ")) {
                            review = nil
                            save(quote.token)
                        }
                        Button(desk.t("Back", "رجوع")) { review = nil }
                    }.navigationTitle(desk.t("Review changes", "مراجعة التعديلات"))
                }
            }
            .alert(desk.t("Unable to save", "تعذر الحفظ"),
                   isPresented: Binding(get: { problem != nil }, set: { if !$0 { problem = nil } })) {
                Button(desk.t("OK", "حسناً")) { problem = nil }
            } message: { Text(problem ?? "") }
        }.interactiveDismissDisabled(busy)
    }
}
