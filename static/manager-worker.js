// Never store private pages or responses in an offline cache.
self.addEventListener("push", event => {
    const data = event.data.json();
    const path = data.review ? "admin/desk?tab=requests&state=open&booking_id="+Number(data.booking) : "admin/edit_booking/" + Number(data.booking);
    event.waitUntil(self.registration.showNotification("LibyanBooking", {
        body: data.title, icon: "/static/icon-192.png", data: {path}
    }));
});
self.addEventListener("notificationclick", event => {
    event.notification.close();
    event.waitUntil(clients.openWindow(new URL(event.notification.data.path, self.registration.scope).href));
});
