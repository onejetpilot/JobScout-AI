document.querySelector("[data-copy-description]")?.addEventListener("click", async event => {
    const button = event.currentTarget;
    const original = Array.from(button.childNodes);
    button.disabled = true;
    const text = document.getElementById("vacancy-text");
    const value = Array.from(text.children, block => block.tagName === "UL"
        ? Array.from(block.children, li => "• " + li.textContent.trim()).join("\n")
        : block.textContent.trim()).join("\n\n");
    try {
        await navigator.clipboard.writeText(value);
        button.textContent = "Скопировано ✓";
    } catch {
        window.getSelection().selectAllChildren(text);
        button.textContent = "Текст выделен · нажмите Ctrl+C";
    }
    setTimeout(() => { button.replaceChildren(...original); button.disabled = false; }, 3500);
});

document.addEventListener("click", async (event) => {
    const button = event.target.closest("button[data-copy], button[data-copy-field]");
    if (!button) return;
    const value = button.dataset.copy ?? document.getElementById(button.dataset.copyField).value;
    try {
        await navigator.clipboard.writeText(value);
        button.textContent = "Скопировано";
    } catch {
        button.textContent = "Выделите и скопируйте вручную";
    }
});

document.querySelector('.search-panel input[name="compare"]')?.addEventListener("change", event => {
    event.target.form.requestSubmit();
});

let decisionBusy = false;
let decisionTimer;
async function saveDecision(action, data) {
    if (decisionBusy) return;
    decisionBusy = true;
    clearTimeout(decisionTimer);
    document.querySelector(".decision-feedback")?.remove();
    const notice = document.createElement("div");
    notice.className = "decision-feedback";
    notice.setAttribute("role", "status");
    document.body.append(notice);
    notice.textContent = "Сохраняем…";
    try {
        const response = await fetch(action, {method: "POST", body: data, signal: AbortSignal.timeout(12000)});
        if (!response.ok) throw new Error();
        const next = new DOMParser().parseFromString(await response.text(), "text/html");
        const grid = next.querySelector(".vacancy-results, section.empty");
        const pages = next.querySelector(".pagination");
        if (!grid || !pages) throw new Error();
        const checked = new Set(Array.from(document.querySelectorAll(".card-select:checked"), box => box.value));
        for (const box of grid.querySelectorAll(".card-select")) box.checked = checked.has(box.value);
        const previous = document.querySelector(".vacancy-results, section.empty");
        const top = previous.scrollTop, left = previous.scrollLeft;
        previous.replaceWith(grid);
        grid.scrollTo(left, top);
        document.querySelector(".pagination").replaceWith(pages);
        const skipped = data.get("stage") === "SKIPPED";
        notice.textContent = skipped ? "Вакансия пропущена" : "Вакансия возвращена в новые";
        if (skipped) {
            const undo = document.createElement("button");
            undo.textContent = "Отменить";
            undo.addEventListener("click", () => {
                data.set("stage", "NEW");
                saveDecision(action, data);
            });
            notice.append(undo);
        }
    } catch {
        notice.textContent = "Не удалось подтвердить изменение. Обновите страницу.";
    } finally {
        decisionBusy = false;
        decisionTimer = setTimeout(() => notice.remove(), 8000);
    }
}
document.addEventListener("submit", event => {
    if (!event.target.matches(".vacancy-results .skip-action")) return;
    event.preventDefault();
    saveDecision(event.target.action, new FormData(event.target));
});

const titleSearch = document.getElementById("title-search");
if (titleSearch) {
    const list = titleSearch.form.elements.title_filter;
    const options = Array.from(list.options);
    const simplify = text => text.toLowerCase().replaceAll("ё", "е").replace(/[-‐‑–—_]/g, " ");
    titleSearch.addEventListener("input", () => {
        const terms = simplify(titleSearch.value).split(/\s+/).filter(Boolean);
        const results = options.filter(option => terms.every(term => simplify(option.value).includes(term)));
        const selected = list.value;
        list.replaceChildren(...results);
        list.value = results.some(option => option.value === selected) ? selected : results[0]?.value ?? "";
        document.getElementById("title-count").textContent = "Найдено · " + results.length;
        titleSearch.form.querySelector("button").disabled = !results.length;
    });
}

for (const form of document.querySelectorAll(".stage-edit")) {
    const select = form.elements.stage;
    function updateStage() {
        select.dataset.stage = select.value;
        form.querySelector("button").hidden = select.value === form.elements.previous.value;
    }
    select.addEventListener("change", updateStage);
    updateStage();
}

const recommendations = document.getElementById("recommendation-results");
if (recommendations) {
    let pendingRefresh;
    async function refreshRecommendations() {
        pendingRefresh?.abort();
        pendingRefresh = new AbortController();
        try {
            const response = await fetch(location.href, {cache: "no-store", signal: pendingRefresh.signal});
            if (!response.ok) return;
            const html = new DOMParser().parseFromString(await response.text(), "text/html");
            const updated = html.getElementById("recommendation-results");
            if (updated) recommendations.replaceChildren(...updated.childNodes);
        } catch {
            // Keep the current results until the next visit.
        }
    }
    window.addEventListener("pageshow", event => {
        if (event.persisted) refreshRecommendations();
    });
    document.addEventListener("visibilitychange", () => {
        if (!document.hidden) refreshRecommendations();
    });
}

const dashboard = document.getElementById("dashboard-live");
if (dashboard) {
    const connection = document.getElementById("dashboard-connection");
    const start = document.getElementById("check-start");
    let feedbackTimer;
    start?.addEventListener("submit", async event => {
        event.preventDefault();
        const button = start.querySelector("button");
        const feedback = start.querySelector("[role=status]");
        if (button.disabled) return;
        button.disabled = true;
        clearTimeout(feedbackTimer);
        feedback.textContent = "Проверяем очередь…";
        try {
            const response = await fetch(start.action, {
                method: "POST", body: new FormData(start), headers: {Accept: "application/json"},
                signal: AbortSignal.timeout(10000)
            });
            if (!response.ok) throw new Error();
            feedback.textContent = (await response.json()).message;
            feedbackTimer = setTimeout(() => { feedback.textContent = ""; }, 8000);
        } catch {
            feedback.textContent = "Не удалось подтвердить запуск. Обновите страницу и повторите.";
        } finally {
            button.disabled = false;
        }
    });
    let runId = dashboard.dataset.runId;
    let runStatus = dashboard.dataset.runStatus;
    const control = document.getElementById("hh-control");
    const message = document.getElementById("hh-feedback");
    const launch = control.querySelector('[value="search"]');
    const stop = control.querySelector('[value="stop_run"]');
    const bar = document.getElementById("hh-progress");
    let timer, generation = 0;
    control.addEventListener("submit", async event => {
        event.preventDefault();
        const button = event.submitter;
        if (!button || button.disabled || button.hidden) return;
        const data = new FormData(control, button);
        generation++;
        clearTimeout(timer);
        button.disabled = true;
        message.textContent = "";
        try {
            const response = await fetch(control.getAttribute("action"), {
                method: "POST", body: data, headers: {Accept: "application/json"},
                signal: AbortSignal.timeout(10000)
            });
            if (!response.ok) throw new Error();
            message.textContent = (await response.json()).message;
        } catch {
            message.textContent = "Не удалось подтвердить действие. Проверьте журнал поиска.";
        } finally {
            await refreshDashboard();
            button.disabled = false;
        }
    });
    async function refreshDashboard() {
        const current = generation;
        try {
            const params = new URLSearchParams({ run_id: runId, status: runStatus });
            const response = await fetch("/api/dashboard/activity?" + params, {
                cache: "no-store",
                signal: AbortSignal.timeout(10000)
            });
            if (!response.ok) throw new Error("Dashboard unavailable");
            const { activity, stats, csrf, daily } = await response.json();
            if (current !== generation) return;
            control.elements.csrf.value = csrf;
            if (start) start.querySelector("button").disabled = !stats.check_enabled;
            const peak = Math.max(1, ...daily.map(d => d.amount));
            dashboard.querySelectorAll(".days > div").forEach((element, i) => {
                const {day, amount} = daily[i];
                const height = 47 * amount / peak;
                element.title = day + " · " + amount;
                element.querySelector("small").textContent = day;
                element.querySelector("b").textContent = amount;
                const rect = element.querySelector("rect");
                rect.setAttribute("height", height);
                rect.setAttribute("y", 48 - height);
            });
            if (start && csrf) start.elements.csrf.value = csrf;
            for (const element of dashboard.querySelectorAll("[data-stat]")) {
                element.textContent = stats[element.dataset.stat];
            }
            const progress = document.getElementById("check-progress");
            progress.max = stats.total || 1;
            progress.value = stats.checked;
            const analysis = document.getElementById("analysis-progress");
            if (analysis) {
                analysis.max = stats.analysis_total || 1;
                analysis.value = stats.analysis_done;
            }
            if (activity) {
                runId = activity.run_id;
                runStatus = activity.status;
                control.elements.run.value = runId;
                control.closest(".finder").dataset.status = runStatus;
                launch.hidden = activity.busy;
                stop.hidden = !activity.busy;
                bar.max = activity.total || 1;
                bar.value = activity.done;
                for (const element of dashboard.querySelectorAll("[data-activity]")) {
                    element.textContent = activity[element.dataset.activity];
                }
            }
            connection.removeAttribute("data-error");
            connection.textContent = "Обновлено в " + stats.updated_time;
        } catch {
            if (current !== generation) return;
            connection.setAttribute("data-error","");
            connection.textContent = "Счётчики временно недоступны. Повторяем запрос…";
        } finally {
            if (current === generation) timer = window.setTimeout(refreshDashboard, 3000);
        }
    }
    refreshDashboard();
}

document.addEventListener("click", event => {
    const button = event.target.closest("button[data-add-fact]");
    if (!button) return;
    const field = button.closest("section").querySelector("textarea[name='" + button.dataset.addFact + "']");
    const values = new Set(field.value.split("\n").map(value => value.trim()).filter(Boolean));
    values.add(button.dataset.value);
    field.value = [...values].join("\n");
    button.textContent = "В форме";
});
