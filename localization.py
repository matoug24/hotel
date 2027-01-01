from dates import LIBYA_TZ, get_current_time
from inventory import minimum_payment, payment_terms

STATES = {
    "guest_cancelled": ("Cancelled by guest","إلغاء بطلب الضيف"),
    "declined": ("Declined by property","رفضت المنشأة الحجز"),
    "expired": ("Expired", "انتهت المهلة"),
    "pending": ("On hold", "مؤقت"),
    "confirmed": ("Confirmed", "مؤكد"),
    "checked_in": ("Checked in", "تم الوصول"),
    "checked_out": ("Checked out", "تمت المغادرة"),
    "cancelled": ("Cancelled", "ملغى"),
    "admin": ("Administrator", "مدير"),
    "staff": ("Staff", "موظف"),
    "hotel": ("Hotel", "فندق"),
    "resort": ("Resort", "منتجع"),
    "hall": ("Wedding hall", "قاعة أفراح"),
}


def allowed_states(booking, user):
    states = [booking.status]
    if booking.status == "pending":
        if user.role == "admin":
            states.append("confirmed")
        states.append("cancelled")
    elif booking.status == "confirmed":
        if booking.config.site_type != "hall" and booking.check_in.date() <= get_current_time().date():
            states.append("checked_in")
        states.append("cancelled")
    elif booking.status == "checked_in":
        states.append("checked_out")
    return states


def deadline(booking):
    if not booking.hold_until:
        return ""
    return booking.hold_until.astimezone(LIBYA_TZ).strftime("%Y-%m-%d %H:%M:%S %Z")


def language(request):
    mode = getattr(request.state, "listing_language", None)
    if mode in {"ar", "en"}:
        return mode
    default = "en" if mode == "both_en" else "ar"
    key = "listing_language" if mode else "language"
    lang = request.query_params.get("lang", request.cookies.get(key, default))
    return "en" if lang == "en" else "ar"


def context(request):
    lang = language(request)

    def tr(en, ar):
        return en if lang == "en" else ar

    def label(key):
        return tr(*STATES.get(key, (key, key)))

    def copy_for(item, field):
        if lang == "en" and item.english and item.english.get(field):
            return item.english[field]
        return getattr(item, field) or ""

    def message(value):
        if lang == "en":
            return GUEST_ERRORS.get(value, value)
        return MESSAGES.get(value, value)

    return dict(
        minimum_payment=minimum_payment,
        payment_terms=payment_terms,
        public_path=getattr(request.state, "public_path", ""),
        staff_login=getattr(request.state, "staff_login", ""),
        language_switch=getattr(request.state, "listing_language", None)
        not in {"ar", "en"},
        local_today=get_current_time().date(),
        message=message,
        copy_for=copy_for,
        lang=lang,
        direction="rtl" if lang == "ar" else "ltr",
        tr=tr,
        deadline=deadline,
        status_label=label,
        property_label=label,
        allowed_states=allowed_states,
    )


GUEST_ERRORS = {
    "تحقق من التاريخ والمدة وعدد الضيوف. يمكن الحجز حتى سنة مقدماً.": "Check your dates, stay length and party size. Book up to a year ahead.",
    "تم استلام هذا الطلب من قبل. تواصل مع المنشأة لمتابعته.": "Already received. Contact the property to follow up.",
    "تم استلام هذا الطلب من قبل.": "This request was already received.",
    "أدخل الاسم ورقم هاتف صحيحاً.": "Enter your name and a valid phone number.",
    "عدد الضيوف أو الغرف يتجاوز السعة المتاحة.": "Check the guest count and room limit. Each room needs at least one guest.",
    "لم يعد هذا الموعد متاحاً. اختر تاريخاً آخر.": "These dates are no longer available. Choose different dates.",
    "الصفحة غير متاحة حالياً": "This page is currently unavailable.",
    "تحقق من التواريخ وعدد الغرف": "Check dates and room count.",
    "عدد الغرف المطلوب غير متاح لهذه التواريخ": "The requested rooms are unavailable for these dates.",
}
MESSAGES = {
    "The required deposit has not been received": "لم يتم استلام الحد الأدنى للدفعة المطلوبة",
    "Check the phone verification code": "تحقق من رمز الهاتف",
    "Phone verification is unavailable": "خدمة التحقق من الهاتف غير متوفرة",
    "Check your booking code and phone": "راجع رقم الحجز والهاتف",
    "Invalid request": "الطلب غير صالح",
    "Choose a receipt image.": "اختر صورة إيصال الدفع.",
    "Choose an image of 5 MB or less.": "اختر صورة حجمها 5 ميغابايت أو أقل.",
    "Use a JPEG, PNG or WebP image.": "استخدم صورة بصيغة JPEG أو PNG أو WebP.",
    "Reduce the image to 15 megapixels or less.": "قلّل دقة الصورة إلى 15 ميغابكسل أو أقل.",
    "Cannot read this image. Choose a new photo or screenshot.": "تعذرت قراءة الصورة. اختر صورة جديدة أو لقطة شاشة.",
    "Review your settings": "راجع الإعدادات",
    "Enter a valid authenticator code": "أدخل رمز تطبيق المصادقة الصحيح",
    "Domain settings saved": "تم حفظ إعدادات النطاق",
    "Domain": "النطاق",
    "Enter an unused domain without https or paths": "أدخل نطاقاً غير مستخدم بدون بروتوكول أو مسار",
    "Set PUBLIC_IPV4 on the server first": "اضبط عنوان الخادم PUBLIC_IPV4 أولاً",
    "DNS check failed. Check both records and try again.": "تعذر التحقق من النطاق. راجع السجلين ثم أعد المحاولة.",
    "Domain settings changed. Refresh and try again.": "تغيرت إعدادات النطاق. حدّث الصفحة وأعد المحاولة.",
    "Create": "إنشاء حجز",
    "Update": "تعديل",
    "Request": "طلب حجز",
    "Auto-cancel": "إلغاء تلقائي",
    "Security": "الأمان",
    "Unpublish": "إيقاف النشر",
    "Upload Photos": "رفع صور",
    "Upload Logo": "رفع الشعار",
    "Update Settings": "تعديل الإعدادات",
    "Create User": "إضافة مستخدم",
    "Create Room": "إضافة غرفة",
    "Delete Room": "حذف غرفة",
    "Add Season": "إضافة موسم",
    "Delete Season": "حذف موسم",
    "Block Unit": "حجب وحدة",
    "Unblock Unit": "إتاحة وحدة",
    "Too many attempts. Try again later.": "محاولات كثيرة. يرجى المحاولة لاحقاً.",
    "Invalid Credentials": "بيانات الدخول غير صحيحة",
    "Admin permission required": "يتطلب هذا الإجراء صلاحية المدير",
    "Not Found": "الصفحة غير موجودة",
    "Forbidden": "ليس لديك صلاحية لهذا الإجراء",
    "Hotel not found": "المنشأة غير موجودة",
    "Property not found": "المنشأة غير موجودة",
    "Invalid CSRF token": "انتهت صلاحية النموذج. حدّث الصفحة وحاول مرة أخرى.",
    "Invalid or reserved site details": "تحقق من اسم المنشأة والرابط والعملة",
    "Invalid Extension": "اسم الرابط غير صالح",
    "Extension exists": "الرابط مستخدم بالفعل",
    "Invalid Role": "صلاحية غير صالحة",
    "Password Too Short": "كلمة المرور قصيرة جداً",
    "User Not Found": "المستخدم غير موجود",
    "Incorrect Owner Password": "كلمة مرور المالك غير صحيحة",
    "Site Created": "تم إنشاء الموقع",
    "Site address already in use": "عنوان الموقع مستخدم بالفعل",
    "Site offline": "تم إيقاف النشر",
    "Settings Updated": "تم حفظ الإعدادات",
    "Logo Updated": "تم تحديث الشعار",
    "Logo Deleted": "تم حذف الشعار",
    "User Created": "تم إنشاء المستخدم",
    "User Deleted": "تم حذف المستخدم",
    "User Exists": "اسم المستخدم محجوز",
    "Password Reset": "تم تعيين كلمة المرور",
    "Password Updated": "تم تحديث كلمة المرور",
    "Room Updated": "تم تحديث الغرفة",
    "Room Deleted": "تم حذف الغرفة",
    "Room Not Found": "الغرفة غير موجودة",
    "Cannot Delete: Active Bookings Exist": "توجد حجوزات نشطة تمنع الحذف",
    "End Date Must Be After Start": "يجب أن تكون النهاية بعد البداية",
    "Dates overlap": "التواريخ متداخلة",
    "Invalid staff details": "تحقق من اسم المستخدم وكلمة المرور (١٠ أحرف على الأقل)",
    "Invalid reservation": "تحقق من بيانات الحجز",
    "No unit is available for these dates": "لا توجد وحدة متاحة لهذه التواريخ",
    "Invalid dates or session": "التاريخ أو الفترة غير صالحين",
    "Invalid or inactive room": "الغرفة غير موجودة أو غير نشطة",
    "Check the payment amount": "تحقق من المبلغ المدفوع",
    "Record the manual payment before confirming": "سجّل المبلغ المستلم قبل تأكيد الحجز",
    "Confirm the reservation when recording payment": "عند تسجيل الدفعة اختر حالة مؤكد",
    "Check property settings": "تحقق من إعدادات المنشأة ومدة الحجز",
    "Add a contact phone before publishing": "أضف رقم هاتف للتواصل قبل النشر",
    "Use HTTPS links": "استخدم روابط HTTPS",
    "Reservation changed. Reload before editing.": "تغير الحجز، حدّث الصفحة قبل التعديل",
    "Invalid status change": "لا يمكن تغيير الحالة بهذه الطريقة",
    "The payment deadline has passed": "انتهت مهلة الدفع",
    "This reservation is closed": "الحجز مغلق",
    "Reconcile the recorded payment before cancellation": "سوِّ المبلغ المدفوع قبل الإلغاء",
    "Cannot remove a unit with history": "لا يمكن حذف وحدة لها سجل سابق",
    "Room has history. Disable it instead.": "للغرفة سجل سابق، يمكنك تعطيلها",
    "Passwords must be 10–128 characters": "يجب أن تكون كلمة المرور بين ١٠ و١٢٨ حرفاً",
    "Maximum 12 images": "الحد الأقصى ١٢ صورة",
    "Use a valid JPEG, WebP or PNG under 24 megapixels": "استخدم صورة JPEG أو WebP أو PNG أصغر من ٢٤ مليون بكسل",
    "Check the required fields and their limits.": "تحقق من الحقول المطلوبة والقيم المسموح بها.",
    "Please wait and try again.": "يرجى الانتظار وإعادة المحاولة.",
}
