const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { JSDOM } = require("jsdom");

const plugin = path.join(__dirname, "../device_access");
const script = fs.readFileSync(path.join(plugin, "static/device_access/device_tab.js"), "utf8");
const template = fs.readFileSync(path.join(plugin, "templates/device_access/device_tab.html"), "utf8");
const html = template
    .replace(/{% url .*?object.pk '(\w+)' %}/g, "/plugins/device-access/devices/1/$1/")
    .replace(/{% if configuration_error %}.*?{% endif %}/g, "")
    .replace(/{% if not can_poll %}.*?{% endif %}/g, "")
    .replace(/{%[^%]*%}/g, "")
    .replace(/<option value="{{ port.id }}">.*?<\/option>/, '<option value="gpon-olt_1/2/7">7</option>');

const timestamp = "2026-11-28T09:00:00Z";

function setup() {
    const dom = new JSDOM(html, { url: "https://netbox.test", runScripts: "outside-only" });
    const { window } = dom;
    const pending = [];
    window.fetch = (url, options) => new Promise((resolve) => pending.push({
        url, options,
        async reply(body, ok = true) {
            resolve({ ok, json: async () => body });
            await new Promise(setImmediate);
        },
    }));
    window.eval(script);
    const find = (key) => window.document.querySelector(`[data-${key}]`);
    const port = window.document.querySelector("select");
    const choose = (value) => {
        port.value = value;
        port.dispatchEvent(new window.Event("change"));
    };
    return { dom, find, port, choose, pending };
}

test("refresh replaces ports on success and keeps them on timeout", async () => {
    const { dom, find, port, pending } = setup();
    try {
        assert.equal(pending.length, 0);
        find("refresh").click();
        assert.equal(pending[0].url.searchParams.get("refresh"), "true");
        assert.match(find("ports-state").textContent, /Загрузка/);
        await pending[0].reply({ detail: "Таймаут" }, false);
        assert.equal(port.options.length, 2);
        assert.equal(find("ports-state").textContent, "Таймаут");
        assert.match(find("port-source").textContent, /NetBox/);
        find("refresh").click();
        await pending[1].reply({ observed_at: timestamp, ports: [] });
        assert.equal(port.options.length, 1);
        assert.equal(find("port-empty").hidden, false);
        assert.match(find("port-source").textContent, new RegExp(timestamp));
    } finally {
        dom.window.close();
    }
});

test("refresh populates the native port dropdown and preserves the selected port", async () => {
    const { dom, find, port, choose, pending } = setup();
    try {
        assert.equal(port.classList.contains("no-ts"), true);
        choose("gpon-olt_1/2/7");
        find("refresh").click();
        const ports = Array.from({ length: 16 }, (_, index) => {
            const id = `gpon-olt_1/2/${index + 1}`;
            return { id, name: id };
        });
        await pending[0].reply({ observed_at: timestamp, ports });
        assert.deepEqual(Array.from(port.options, (option) => option.value), ["", ...ports.map((item) => item.id)]);
        assert.equal(port.value, "gpon-olt_1/2/7");
        choose("gpon-olt_1/2/16");
        assert.equal(find("list").disabled, false);
        find("list").click();
        assert.equal(pending[1].url.searchParams.get("port"), "gpon-olt_1/2/16");
    } finally {
        dom.window.close();
    }
});

test("selection changes discard late CPE lists and details", async () => {
    const { dom, find, port, choose, pending } = setup();
    try {
        port.add(new dom.window.Option("8", "gpon-olt_1/2/8"));
        choose("gpon-olt_1/2/7");
        find("list").click();
        assert.equal(pending[0].url.searchParams.get("port"), "gpon-olt_1/2/7");
        choose("gpon-olt_1/2/8");
        assert.equal(pending[0].options.signal.aborted, true);
        find("list").click();
        await pending[1].reply({ observed_at: timestamp, cpes: [] });
        await pending[0].reply({ observed_at: timestamp, cpes: [{ id: "99" }] });
        assert.match(find("cpes-state").textContent, /нет CPE/);
        assert.equal(find("cpes-rows").children.length, 0);
        find("list").click();
        await pending[2].reply({ observed_at: timestamp, cpes: [{ id: "2", status: "online" }] });
        find("cpes-rows").querySelector("button").click();
        assert.equal(pending[3].url.searchParams.get("cpe_id"), "2");
        choose("gpon-olt_1/2/7");
        await pending[3].reply({ observed_at: timestamp, cpe: { serial_number: "late" } });
        assert.equal(find("cpe-panel").hidden, true);
        assert.equal(find("cpe-fields").children.length, 0);
        find("list").click();
        await pending[4].reply({ detail: "Ошибка oltsnmp" }, false);
        assert.equal(find("cpes-state").textContent, "Ошибка oltsnmp");
        assert.equal(find("cpes-table").hidden, true);
    } finally {
        dom.window.close();
    }
});
