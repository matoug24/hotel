// Exercise the same delegated click and one-use state restoration as the dashboard.
const assert = require("node:assert/strict");
const events = {};
const root = "/inn/admin";
const table = { id: "tableRequests" };
const state = { page: 4, length: 25, search: "يوسف", order: [[1, "asc"]] };
const api = { draw: () => api };
for (const key of Object.keys(state)) {
    api[key] = value => {
        if (value === undefined) return state[key];
        state[key] = value;
        return api;
    };
}
api.page.len = api.length;
api.page.info = () => ({ pages: 4 });
const jQuery = () => ({ DataTable: () => api });
jQuery.fn = { dataTable: { isDataTable: element => element === table } };
global.window = { jQuery };
global.location = new URL("https://example.org" + root);
global.document = {
    currentScript: { dataset: {root} },
    addEventListener: (event, handler) => { events[event] = handler; },
    getElementById: id => id === table.id ? table : null,
};
global.crypto ??= require("node:crypto").webcrypto;
global.history = {replaceState: (_, title, url) => { global.location = url; }};
const storage = new Map();
global.sessionStorage = {
    setItem: (key, value) => storage.set(key, value),
    getItem: key => storage.get(key),
    removeItem: key => storage.delete(key),
};
require("../static/list-return.js");
const link = new URL(root + "/edit_booking/9", location);
link.closest = selector => selector === "table" ? table : {id: "requests"};
events.click({target: {closest: () => link}});
const back = link.searchParams.get("back");
assert.ok(back.startsWith(root + "?resume="));
assert.ok(back.endsWith("#requests"));
assert.ok(!decodeURIComponent(back).includes(state.search));
global.location = new URL(back, location);
Object.assign(state, {page: 0, length: 50, search: "", order: []});
events.DOMContentLoaded();
assert.deepEqual(state, {page: 3, length: 25, search: "يوسف", order: [[1, "asc"]]});
assert.equal(storage.size, 0);
assert.equal(location.search, "");
