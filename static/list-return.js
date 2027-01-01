(() => {
    const root = document.currentScript.dataset.root;
    const key = root + ':booking-list';
    const tableFor = table => table && window.jQuery?.fn?.dataTable?.isDataTable(table)
        ? window.jQuery(table).DataTable() : null;

    document.addEventListener('click', event => {
        const link = event.target.closest('a[href]');
        if (!link || link.origin !== location.origin || !link.pathname.startsWith(root + '/edit_booking/')) return;
        const back = new URL(location.href);
        back.searchParams.delete('resume');
        if (back.pathname === root) {
            back.hash = link.closest('.tab-pane')?.id || '';
            const table = link.closest('table');
            const api = tableFor(table);
            if (api) {
                // Keep typed table searches out of the URL and expire them after a single return.
                try {
                    const token = crypto.randomUUID();
                    sessionStorage.setItem(key, JSON.stringify({
                        token, time: Date.now(), id: table.id, page: api.page(),
                        length: api.page.len(), search: api.search(), order: api.order()
                    }));
                    back.searchParams.set('resume', token);
                } catch { /* Tab navigation still works without browser storage. */ }
            }
        }
        const url = new URL(link.href);
        url.searchParams.set('back', back.pathname + back.search + back.hash);
        link.href = url.href;
    }, true);

    document.addEventListener('DOMContentLoaded', () => {
        const url = new URL(location.href);
        const token = url.searchParams.get('resume');
        if (!token) return;
        url.searchParams.delete('resume');
        history.replaceState(history.state, '', url);
        try {
            const state = JSON.parse(sessionStorage.getItem(key));
            if (!state || state.token !== token) return;
            sessionStorage.removeItem(key);
            if (Date.now() - state.time > 1800000) return;
            const api = tableFor(document.getElementById(state.id));
            if (!api) return;
            api.page.len(state.length).search(state.search).order(state.order).draw();
            api.page(Math.max(0, Math.min(state.page, api.page.info().pages - 1))).draw('page');
        } catch { /* Leave the requested tab open if storage is unavailable. */ }
    });
})();
