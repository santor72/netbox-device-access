const root = document.querySelector("#device-access");
const find = (key) => root.querySelector(`[data-${key}]`);
const port = root.querySelector("select");
const refresh = find("refresh");
const list = find("list");
const requests = new Map();
const cpeCache = new Map();
const cpePanel = find("cpe-panel");
const cpeRefresh = find("cpe-refresh");
const cpeClose = find("cpe-close");
let selectedCpe = null;

function showLoading(operation, loading) {
    find(`${operation}-loading`)?.classList.toggle("d-none", !loading);
}

function cancel(operation) {
    requests.get(operation)?.abort();
    requests.delete(operation);
    showLoading(operation, false);
}

function showState(operation, message, error = false) {
    const state = find(`${operation}-state`);
    state.textContent = message;
    state.classList.toggle("text-danger", error);
}

function source(result) {
    return `Источник: oltsnmp · время наблюдения: ${result.observed_at}`;
}

async function load(operation, url, params, apply) {
    cancel(operation);
    const controller = new AbortController();
    requests.set(operation, controller);
    showState(operation, "Загрузка…");
    showLoading(operation, true);
    try {
        const endpoint = new URL(url, window.location.href);
        endpoint.search = new URLSearchParams(params);
        const response = await fetch(endpoint, {
            signal: controller.signal,
            headers: { Accept: "application/json" },
            cache: "no-store",
        });
        const result = await response.json();
        if (!response.ok) {
            throw new Error(result.detail || "Запрос завершился ошибкой.");
        }
        if (requests.get(operation) === controller) {
            showState(operation, "");
            apply(result);
        }
    } catch (error) {
        if (requests.get(operation) === controller) {
            showState(operation, error instanceof SyntaxError ? "Некорректный ответ NetBox." : error.message, true);
        }
    } finally {
        if (requests.get(operation) === controller) {
            requests.delete(operation);
            showLoading(operation, false);
        }
    }
}

function closeDetail(restoreFocus = false) {
    cpePanel.classList.remove("show");
    cpePanel.hidden = true;
    selectedCpe?.button.setAttribute("aria-expanded", "false");
    if (restoreFocus) {
        selectedCpe?.button.focus({ preventScroll: true });
    }
}

function clearDetail() {
    cancel("cpe");
    closeDetail();
    selectedCpe?.summary.remove();
    selectedCpe = null;
    find("cpe-fields").replaceChildren();
}

function clearList() {
    cancel("cpes");
    clearDetail();
    find("cpes-panel").hidden = true;
    find("cpes-table").hidden = true;
    find("cpes-rows").replaceChildren();
    list.disabled = !port.value;
}

const details = {
    status: "Статус",
    status_raw: "Исходный статус",
    serial_number: "Серийный номер",
    type: "Тип",
    model: "Модель",
    vendor: "Вендор",
    last_offline_at: "Последнее отключение",
    last_offline_raw: "Исходное время отключения",
    last_offline_reason: "Причина отключения",
    last_offline_reason_raw: "Исходная причина",
    distance_m: "Расстояние, м",
    olt_rx_dbm: "Приём на OLT, дБм",
    onu_rx_dbm: "Приём на ONU, дБм",
    onu_tx_dbm: "Передача ONU, дБм",
};

const summaryKeys = ["status", "serial_number", "olt_rx_dbm", "onu_rx_dbm", "onu_tx_dbm"];

function renderDetail(selection, result) {
    selection.summaryCell.textContent = summaryKeys
        .map((key) => `${details[key]}: ${result.cpe[key] ?? "—"}`)
        .join(" · ");
    showState("cpe", source(result));

    const fields = find("cpe-fields");
    fields.replaceChildren();
    for (const [key, label] of Object.entries(details)) {
        const name = document.createElement("dt");
        name.textContent = label;
        const value = document.createElement("dd");
        value.textContent = result.cpe[key] ?? "—";
        fields.append(name, value);
    }
}

async function fetchDetail(selection, refreshCpe = false) {
    cpeRefresh.disabled = true;
    const params = {port: selection.port, cpe_id: selection.id};
    if (refreshCpe) {
        params.refresh = "true";
    }
    await load("cpe", root.dataset.cpeUrl, params, (result) => {
        renderDetail(selection, result);
        cpeCache.set(selection.key, result);
    });
    if (selectedCpe === selection) {
        cpeRefresh.disabled = false;
        if (!cpeCache.has(selection.key)) {
            selection.summaryCell.textContent = find("cpe-state").textContent;
        }
    }
}

function showDetail(id, row, button) {
    const key = JSON.stringify([port.value, id]);
    if (selectedCpe?.key !== key) {
        clearDetail();
        const summary = document.createElement("tr");
        const summaryCell = summary.insertCell();
        summaryCell.colSpan = row.cells.length;
        summaryCell.className = "text-body-secondary";
        summaryCell.textContent = "Загрузка…";
        row.after(summary);
        selectedCpe = {id, port: port.value, key, button, summary, summaryCell};
    }
    button.setAttribute("aria-expanded", "true");

    cpePanel.hidden = false;
    cpePanel.classList.add("show");
    find("cpe-title").textContent = `CPE ${id}`;
    cpeClose.focus({ preventScroll: true });

    if (requests.has("cpe")) {
        return;
    }
    const cached = cpeCache.get(key);
    if (cached) {
        renderDetail(selectedCpe, cached);
        cpeRefresh.disabled = false;
    } else {
        fetchDetail(selectedCpe);
    }
}

cpeClose.addEventListener("click", () => closeDetail(true));
cpePanel.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
        closeDetail(true);
    }
});
cpeRefresh.addEventListener("click", () => fetchDetail(selectedCpe, true));

port.addEventListener("change", clearList);

refresh.addEventListener("click", async () => {
    refresh.disabled = true;
    await load("ports", root.dataset.portsUrl, {refresh: "true"}, (result) => {
        const selected = port.value;
        port.replaceChildren(new Option("Выберите порт", ""));
        for (const item of result.ports) {
            port.add(new Option(item.name, item.id));
        }
        if (result.ports.some((item) => item.id === selected)) {
            port.value = selected;
        }
        clearList();
        find("port-source").textContent = source(result);
        find("port-empty").hidden = result.ports.length !== 0;
    });
    refresh.disabled = false;
});

list.addEventListener("click", () => {
    clearList();
    find("cpes-panel").hidden = false;
    load("cpes", root.dataset.cpesUrl, {port: port.value}, (result) => {
        showState("cpes", result.cpes.length ? source(result) : `На порту нет CPE. ${source(result)}`);
        find("cpes-table").hidden = result.cpes.length === 0;
        const rows = find("cpes-rows");
        for (const item of result.cpes) {
            const row = rows.insertRow();
            const button = document.createElement("button");
            button.type = "button";
            button.className = "btn btn-link p-0";
            button.textContent = item.id;
            button.setAttribute("aria-controls", cpePanel.id);
            button.setAttribute("aria-expanded", "false");
            button.addEventListener("click", () => showDetail(item.id, row, button));
            row.insertCell().append(button);
            for (const key of ["status", "serial_number", "type", "model", "vendor"]) {
                row.insertCell().textContent = item[key] ?? "—";
            }
        }
    });
});
