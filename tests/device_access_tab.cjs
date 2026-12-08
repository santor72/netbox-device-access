const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const { JSDOM } = require("jsdom");

const plugin = path.join(__dirname, "../device_access");
const script = fs.readFileSync(path.join(plugin, "static/device_access/device_tab.js"), "utf8");
const template = fs.readFileSync(path.join(plugin, "templates/device_access/device_tab.html"), "utf8");
const html = template
    .replace("{{ adapter_label }}", "ZTE GPON / OLT Manager")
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
        assert.match(find("port-source").textContent, /OLT Manager/);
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
        assert.equal(find("cpes-loading").classList.contains("d-none"), true);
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

test("clicking a CPE shows a summary under the row and full details in the side panel", async () => {
    const { dom, find, choose, pending } = setup();
    try {
        choose("gpon-olt_1/2/7");
        find("list").click();
        assert.equal(find("cpes-loading").classList.contains("d-none"), false);
        await pending[0].reply({
            observed_at: timestamp,
            cpes: Array.from({ length: 64 }, (_, index) => ({ id: String(index + 1) })),
        });
        assert.equal(find("cpes-loading").classList.contains("d-none"), true);
        const button = find("cpes-rows").querySelectorAll("button")[8];
        button.click();
        assert.equal(pending[1].url.searchParams.get("cpe_id"), "9");
        assert.equal(find("cpe-panel").classList.contains("show"), true);
        assert.equal(find("cpe-refresh").disabled, true);
        assert.equal(find("cpe-loading").classList.contains("d-none"), false);
        assert.equal(find("cpe-panel").hidden, false);
        assert.match(find("cpe-state").textContent, /Загрузка/);

        await pending[1].reply({
            observed_at: timestamp,
            cpe: {
                id: "9", status: "online", status_raw: "Online", serial_number: "ZTEGC1025054",
                type: null, model: null, vendor: null, last_offline_at: "2026-10-16T16:11:55+03:00",
                last_offline_raw: "2026-10-16 16:11:55", last_offline_reason: "power_loss",
                last_offline_reason_raw: "PowerOff", distance_m: 2482, olt_rx_dbm: -26.271,
                onu_rx_dbm: -24.68, onu_tx_dbm: 2.4,
            },
        });

        const summary = button.closest("tr").nextElementSibling;
        assert.equal(summary.cells[0].colSpan, 6);
        assert.match(summary.textContent, /online.*ZTEGC1025054.*-26\.271.*-24\.68/);
        assert.doesNotMatch(summary.textContent, /2482|Передача ONU/);
        assert.equal(find("cpe-refresh").disabled, false);
        assert.equal(find("cpe-loading").classList.contains("d-none"), true);
        const values = Array.from(find("cpe-fields").querySelectorAll("dd"), (field) => field.textContent);
        assert.equal(find("cpe-title").textContent, "CPE 9");
        assert.match(find("cpe-state").textContent, new RegExp(timestamp));
        assert.deepEqual(values, [
            "online", "Online", "ZTEGC1025054", "—", "—", "—", "2026-10-16 16:11:55",
            "PowerOff", "2482", "-26.271", "-24.68",
        ]);
    } finally {
        dom.window.close();
    }
});

test("reopening details uses the page cache and refresh updates both views", async () => {
    const { dom, find, choose, pending } = setup();
    try {
        choose("gpon-olt_1/2/7");
        find("list").click();
        await pending[0].reply({ observed_at: timestamp, cpes: [{ id: "9" }, { id: "10" }] });
        const [first, second] = find("cpes-rows").querySelectorAll("button");
        first.click();
        first.click();
        assert.equal(pending.length, 2);
        await pending[1].reply({ observed_at: timestamp, cpe: { status: "online" } });
        assert.equal(find("cpe-close").getAttribute("aria-label"), "Закрыть детали CPE");
        find("cpe-close").click();
        assert.equal(find("cpe-panel").hidden, true);
        assert.match(first.closest("tr").nextElementSibling.textContent, /online/);

        second.click();
        await pending[2].reply({ observed_at: timestamp, cpe: { status: "offline" } });
        first.click();
        assert.equal(pending.length, 3);
        assert.match(find("cpe-fields").textContent, /online/);

        find("cpe-refresh").click();
        assert.equal(pending[3].url.searchParams.get("cpe_id"), "9");
        assert.equal(pending[3].url.searchParams.get("refresh"), "true");
        assert.equal(find("cpe-loading").classList.contains("d-none"), false);
        await pending[3].reply({ detail: "Таймаут" }, false);
        assert.equal(find("cpe-loading").classList.contains("d-none"), true);
        assert.match(find("cpe-state").textContent, /Таймаут/);
        assert.match(find("cpe-fields").textContent, /online/);

        find("cpe-refresh").click();
        await pending[4].reply({ observed_at: timestamp, cpe: { status: "updated" } });
        assert.match(first.closest("tr").nextElementSibling.textContent, /updated/);
        assert.match(find("cpe-fields").textContent, /updated/);

        find("list").click();
        await pending[5].reply({ observed_at: timestamp, cpes: [{ id: "9" }] });
        find("cpes-rows").querySelector("button").click();
        assert.equal(pending.length, 6);
        assert.match(find("cpe-fields").textContent, /updated/);
    } finally {
        dom.window.close();
    }
});

test("CPE details with the same ID on different ports are cached separately", async () => {
    const { dom, port, find, choose, pending } = setup();
    try {
        port.add(new dom.window.Option("8", "gpon-olt_1/2/8"));
        for (const [index, portId] of ["gpon-olt_1/2/7", "gpon-olt_1/2/8"].entries()) {
            choose(portId);
            find("list").click();
            await pending[index * 2].reply({ observed_at: timestamp, cpes: [{ id: "9" }] });
            find("cpes-rows").querySelector("button").click();
            assert.equal(pending[index * 2 + 1].url.searchParams.get("port"), portId);
            await pending[index * 2 + 1].reply({ observed_at: timestamp, cpe: { serial_number: portId } });
            assert.ok(find("cpe-fields").textContent.includes(portId));
        }
    } finally {
        dom.window.close();
    }
});
