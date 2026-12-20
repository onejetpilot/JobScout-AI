if (location.port === "8000") {
    document.documentElement.dataset.hhReader = "ready";
    let edited = false;
    const reloadKey = "jobscout.refresh";
    document.addEventListener("input",()=>{edited=true;},true);
    async function read(link,background) {
        if (link.dataset.loading) return;
        link.dataset.loading = "yes";
        const label = link.textContent;
        link.textContent = background ? "Проверяем на HH…" : "Загружаем…";
        try {
            const result = await chrome.runtime.sendMessage({url: link.href,background});
            if (result?.saved) {
                if (result.deleted) {
                    const row = link.closest("tr");
                    if (row) row.remove();
                    else if (/^\/vacancies\/\d+$/.test(location.pathname)) location.replace("/vacancies");
                    else link.replaceWith("Вакансия удалена");
                    return;
                }
                if (!edited && (location.pathname === "/vacancies" || /^\/vacancies\/\d+$/.test(location.pathname))) {
                    if (background && result.availability_status === "UNKNOWN") {
                        link.textContent = label;
                        return;
                    }
                    sessionStorage.setItem(reloadKey,location.href);
                    location.reload();
                    return;
                }
                link.textContent = "Сохранено ✓";
                const status = document.querySelector("[data-hh-status]");
                if (status && result.availability_status)
                    status.textContent = result.availability_status === "ARCHIVED" ? "В архиве" : "Активна";
                const address = link.closest("tr")?.querySelector("[data-work-address]") ||
                    document.querySelector("dd[data-work-address]");
                if (address && result.work_address) address.textContent = result.work_address;
                const scope = link.closest("tr") || document;
                const distance = scope.querySelector("[data-distance]");
                if (distance) distance.textContent = result.distance || "";
                const route = scope.querySelector("[data-route]");
                if (route && result.route_url) {
                    scope.querySelector("[data-origin]").hidden = route.hidden = false;
                    route.querySelector("a").href = result.route_url;
                }
                if (result.work_format || result.inferred_format) {
                    const field = link.closest("tr")?.querySelector("[data-work-format]") ||
                        document.querySelector("dd[data-work-format]");
                    if (field) field.textContent = result.work_format || result.inferred_format + " · по описанию";
                }
            } else {
                link.textContent = (result?.error || "Расширение не ответило") + " · повторить";
                return;
            }
        } catch {
            link.textContent = "Обновите страницу JobScout";
        } finally {
            delete link.dataset.loading;
        }
        setTimeout(() => {if (!link.dataset.loading) link.textContent = label;}, 12000);
    }
    document.addEventListener("click", event => {
        const link = event.target.closest("a[data-jobscout-hh]");
        if (!event.isTrusted || !link || !/^https:\/\/hh\.ru\/vacancy\/\d+\/?$/.test(link.href)) return;
        event.preventDefault();
        read(link,false);
    }, true);
    const refreshed = sessionStorage.getItem(reloadKey) === location.href &&
        performance.getEntriesByType("navigation")[0]?.type === "reload";
    sessionStorage.removeItem(reloadKey);
    const pending = document.querySelector("a[data-jobscout-hh]");
    if (!refreshed && pending && /^\/vacancies\/\d+$/.test(location.pathname)) read(pending,true);
}
