const root = document.querySelector("#device-access");
const find = (key) => root.querySelector(`[data-${key}]`);
const port = root.querySelector("select");
const refresh = find("refresh");
const list = find("list");
const requests = new Map();

function cancel(operation) {
    requests.get(operation)?.abort();
    requests.delete(operation);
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
        }
    }
}

function clearDetail() {
    cancel("cpe");
    find("cpe-panel").hidden = true;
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

function showDetail(id) {
    clearDetail();
    find("cpe-panel").hidden = false;
    find("cpe-title").textContent = `CPE ${id}`;
    load("cpe", root.dataset.cpeUrl, {port: port.value, cpe_id: id}, (result) => {
        showState("cpe", source(result));
        const fields = find("cpe-fields");
        for (const [key, label] of Object.entries(details)) {
            const name = document.createElement("dt");
            name.textContent = label;
            const value = document.createElement("dd");
            value.textContent = result.cpe[key] ?? "—";
            fields.append(name, value);
        }
    });
}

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
            button.addEventListener("click", () => showDetail(item.id));
            row.insertCell().append(button);
            for (const key of ["status", "serial_number", "type", "model", "vendor"]) {
                row.insertCell().textContent = item[key] ?? "—";
            }
        }
    });
});
