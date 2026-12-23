import re
from contextlib import contextmanager
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit, urlunsplit

from playwright.sync_api import Error as BrowserError, TimeoutError as BrowserTimeout
from playwright.sync_api import sync_playwright

from app.config import settings
from app.hh_details import MAX_PAGE_BYTES, HhDetailError, parse_page, retry_after
from app.sources import HOST, canonical

DEMO = "https://fixture.jobscout.invalid"
DEMO_SEARCH = '<a data-qa="serp-item__title" href="/vacancy/900000001">Инженер данных</a><a data-qa="serp-item__title" href="/vacancy/900000001">Дубль</a><a data-qa="serp-item__title" href="/vacancy/900000002">Архив</a><a href="/vacancy/900000003">Рекомендация вне выдачи</a><a href="https://outside.invalid/vacancy/1">Чужой сайт</a>'
DEMO_CARD = '''
<script type="application/ld+json">{
  "@type":"JobPosting","title":"Синтетический инженер данных","identifier":{"value":"900000001"},
  "datePosted":"2026-07-01T10:00:00+03:00","hiringOrganization":{"name":"Учебная компания"},
  "jobLocation":{"address":{"addressLocality":"Москва"}},"employmentType":["FULL_TIME"]
}</script>
<h1 data-qa="vacancy-title">Синтетический инженер данных</h1>
<span data-qa="vacancy-experience">1–3 года</span>
<div data-qa="vacancy-description"><p><strong>Обязанности:</strong></p>
<ul><li>Проектировать ETL и проверять качество данных.</li></ul>
<p><strong>Требования:</strong></p><ul><li>SQL и Python для обработки данных.</li></ul>
<p><strong>Условия:</strong></p><ul><li>Гибрид в Москве, полная занятость.</li></ul></div>
<a data-qa="vacancy-response-link-top">Откликнуться</a>'''
DEMO_ARCHIVED = '<main data-qa="vacancy-archived">Вакансия в архиве</main>'
DEMO_PAGES = {"/search/vacancy": DEMO_SEARCH, "/vacancy/900000001": DEMO_CARD, "/vacancy/900000002": DEMO_ARCHIVED}


def is_allowed_url(url, demo):
    try:
        parsed = urlsplit(url)
        return parsed.scheme == "https" and (
            parsed.netloc == urlsplit(DEMO).netloc if demo else bool(HOST.fullmatch(parsed.netloc.lower()))
        )
    except ValueError:
        return False


@contextmanager
def browser_session(profile, demo=False, channel="chromium", headless=True):
    if not demo and not settings.hh_browser_allowed:
        raise HhDetailError("BLOCKED", "Для реального сайта доступ браузерного агента выключен.")
    with sync_playwright() as pw:
        try:
            context = pw.chromium.launch_persistent_context(
                profile, headless=headless, channel=None if channel == "chromium" else channel,
                service_workers="block",
            )
        except BrowserError as exc:
            raise HhDetailError("RETRY", "Playwright не запустил браузер или профиль занят.", 300) from exc
        def limited_route(route):
            request = route.request
            if request.method != "GET" or not is_allowed_url(request.url, demo):
                route.abort()
            elif demo:
                parsed = urlsplit(request.url)
                content = DEMO_PAGES.get(parsed.path + "?" + parsed.query) if parsed.query else None
                if content is None:
                    content = DEMO_PAGES.get(parsed.path)
                route.fulfill(status=200 if content else 404, content_type="text/html; charset=utf-8",
                              body=content or "Страница не найдена")
            elif request.resource_type in ("image", "media", "font"):
                route.abort()
            else:
                route.continue_()
        context.route("**/*", limited_route)
        try:
            yield context
        finally:
            context.close()


def read_page(page, url, demo=False, *, check_denial=False):
    if not is_allowed_url(url, demo):
        raise HhDetailError("UNAVAILABLE", "Адрес вне разрешённого сайта.")
    try:
        response = page.goto(url, wait_until="domcontentloaded", timeout=30000)
    except BrowserTimeout as exc:
        raise HhDetailError("RETRY", "Страница HH не загрузилась за 30 секунд.", 300) from exc
    except BrowserError as exc:
        raise HhDetailError("RETRY", "Браузер не смог подключиться к HH.", 300) from exc
    if not response or not is_allowed_url(page.url, demo):
        raise HhDetailError("UNAVAILABLE", "Карточка перенаправила на другой сайт.")
    code = response.status
    path = urlsplit(page.url).path.casefold()
    if (check_denial and code in (200, 401, 403, 404) and path.rstrip("/") == urlsplit(url).path
            and not re.search(r"captcha|капча", page.title(), re.I)
            and not page.locator('input[name="captcha"], iframe[src*="captcha"]').count()
            and not page.locator('[data-qa="vacancy-description"],[data-qa="vacancy-description-text"],[itemprop="description"]:not(meta)').count()
            and page.get_by_text(re.compile(r"^У\s+вас\s+нет\s+доступа\s+к\s+этой\s+вакансии[.!]?$", re.I)).first.is_visible()):
        return "ARCHIVED"
    if (check_denial and code in (200, 401, 403, 404)
            and (path.rstrip("/") == urlsplit(url).path or path.startswith(("/account/login", "/auth/", "/login")))
            and not page.locator('[data-qa="vacancy-description"]').count()
            and page.get_by_text(re.compile(r"^Вам\s+не\s*доступна\s+эта\s+вакансия(?:\.|$)", re.I)).first.is_visible()):
        return "DENIED"
    if code in (401, 403, 429):
        wait = retry_after(response.headers.get("retry-after"))
        if code != 429:
            wait = max(3600, wait)
        raise HhDetailError("BLOCKED", f"Сайт ограничил чтение (HTTP {code}).", wait)
    if code >= 500:
        raise HhDetailError("RETRY", f"Сайт временно недоступен (HTTP {code}).", 300)
    if code != 200:
        raise HhDetailError("UNAVAILABLE", f"Страница недоступна (HTTP {code}).")
    if ("captcha" in path or re.search(r"captcha|капча", page.title(), re.I)
            or page.locator('input[name="captcha"], iframe[src*="captcha"]').count()):
        raise HhDetailError("BLOCKED", "Сайт запросил CAPTCHA. Задача остановлена.", 3600)
    if path.startswith(("/account/login", "/auth/")):
        raise HhDetailError("BLOCKED", "HH запросил вход. Задача остановлена.", 3600)


def parse_result_count(text):
    text = " ".join(text.split()).lower()
    if re.fullmatch(r"(?:по запросу .+ )?ничего не (?:нашлось|найдено)[.!]?", text):
        return 0
    if re.search(r"более|больше|около|свыше|менее|примерно|от \d", text):
        return None
    match = re.search(r"(?<![\d.,])(\d{1,9}(?: \d{3}){0,2}) ваканс(?:ия|ии|ий)\b", text)
    return int(match[1].replace(" ", "")) if match else None


def displayed_result_count(page):
    # Search headings exclude counts on vacancy cards and in recommendations.
    headings = page.locator("h1, [data-qa='vacancy-serp__found']")
    for heading in headings.all():
        count = parse_result_count(heading.inner_text())
        if count is not None:
            return count
    if page.get_by_text(re.compile(r"^(?:По запросу .+ )?Ничего не (?:нашлось|найдено)[.!]?$", re.I)).count():
        return 0
    return None


TITLE_LINKS = 'a[data-qa="serp-item__title"][href], a[data-qa="vacancy-serp__vacancy-title"][href]'


def wait_for_results(page, params):
    # HH initially renders only 20 titles, then fills a 50-result page
    # and replaces the navigation. Read both from the hydrated list.
    total = displayed_result_count(page)
    index = params.get("page", ["0"])[0]
    if total == 0 or not index.isdecimal():
        return
    remaining = total - int(index) * 50 if total is not None else 50
    target = min(50, max(1, remaining))
    try:
        page.locator(TITLE_LINKS).nth(target - 1).wait_for(state="attached", timeout=8000)
    except BrowserTimeout:
        # Preserve partial results. The query audit reports any shortfall.
        pass


def search_page(page, url, demo=False):
    read_page(page, url, demo)
    if urlsplit(page.url).path.rstrip("/") != "/search/vacancy":
        raise HhDetailError("UNAVAILABLE", "Вместо выдачи HH открылась другая страница.")
    scope_keys = ("text", "area", "search_period", "salary", "only_with_salary", "experience", "work_format")
    expected = {k: v for k, v in parse_qs(urlsplit(url).query).items() if k in scope_keys}
    actual = parse_qs(urlsplit(page.url).query)
    if any(sorted(actual.get(key, [])) != sorted(values) for key, values in expected.items()):
        raise HhDetailError("UNAVAILABLE", "HH изменил условия запроса. Выдача сохранена частично.")
    if not demo:
        wait_for_results(page, actual)
    next_link = page.locator('a[data-qa="pager-next"][href], a[rel="next"][href]').first
    next_url = urljoin(page.url, next_link.get_attribute("href") or "") if next_link.count() else None
    if not next_url:
        current = actual.get("page", ["0"])[0]
        current_index = int(current) if current.isdecimal() else 0
        options = []
        for href in page.locator('[data-qa="pager-block"] a[data-qa="pager-page"][href]').evaluate_all(
            "elements => elements.map(element => element.getAttribute('href'))"
        ):
            absolute = urljoin(page.url, href)
            number = parse_qs(urlsplit(absolute).query).get("page", [""])[0]
            if number.isdecimal() and int(number) > current_index:
                options.append((int(number), absolute))
        if options:
            next_url = min(options)[1]
    if next_url and (not is_allowed_url(next_url, demo) or urlsplit(next_url).path.rstrip("/") != "/search/vacancy"):
        raise HhDetailError("UNAVAILABLE", "Ссылка на следующую страницу ведёт вне выдачи HH.")
    if next_url:
        parsed = urlsplit(next_url)
        page_params = parse_qs(parsed.query)
        for key, values in expected.items():
            if key in page_params and sorted(page_params[key]) != sorted(values):
                raise HhDetailError("UNAVAILABLE", "В следующей странице изменились фильтры поиска.")
            page_params.setdefault(key, values)
        next_url = urlunsplit(parsed._replace(query=urlencode(page_params, doseq=True)))
    found = {}
    for raw in page.locator(TITLE_LINKS).evaluate_all("els => els.map(el => el.getAttribute('href'))"):
        absolute = urljoin(page.url, raw)
        if demo and is_allowed_url(absolute, True):
            absolute = "https://hh.ru" + urlsplit(absolute).path
        vacancy = canonical(absolute)
        if vacancy:
            found.setdefault(vacancy[0], vacancy[1])
    if not found and page.locator('a[href*="/vacancy/"]').count():
        empty = page.get_by_text(re.compile(r"^По\s+запросу .* ничего\s+не\s+найдено$|^Ничего\s+не\s+нашлось$", re.I))
        if empty.count():
            return {}, None
        raise HhDetailError("UNAVAILABLE", "Не удалось отличить карточки выдачи от рекомендаций HH.")
    return found, next_url


def listings(page, url, demo=False):
    visited = set()
    while url:
        parsed = urlsplit(url)
        parameters = parse_qs(parsed.query)
        signature = (parsed.path.rstrip("/"), tuple(sorted((k, tuple(v)) for k, v in parameters.items())))
        if signature in visited:
            raise HhDetailError("UNAVAILABLE", "HH повторил ссылку на страницу. Выдача собрана частично.")
        visited.add(signature)
        found, url = search_page(page, url, demo)
        yield found


def search_cards(page, url, demo=False, limit=5):
    found, _ = search_page(page, url, demo)
    return dict(list(found.items())[:limit])


def read_card(page, external, demo=False, status_only=False):
    if not re.fullmatch(r"[0-9]{1,24}", external):
        raise HhDetailError("UNAVAILABLE", "Некорректный номер вакансии.")
    root = DEMO if demo else "https://hh.ru"
    outcome = read_page(page, f"{root}/vacancy/{external}", demo, check_denial=True)
    if outcome in ("ARCHIVED", "DENIED"):
        return outcome, {}
    if urlsplit(page.url).path.rstrip("/") != f"/vacancy/{external}":
        raise HhDetailError("UNAVAILABLE", "Открылась другая страница HH.")
    if not status_only:
        html = page.content()
        if len(html.encode("utf-8")) > MAX_PAGE_BYTES:
            raise HhDetailError("UNAVAILABLE", "Содержимое карточки превышает лимит размера.")
    if (re.search(r"вакансия\s+в\s+архиве", page.title(), re.I)
            or page.locator('[data-qa="vacancy-title-archived-text"]').filter(
                has_text=re.compile(r"В\s+архиве", re.I)).count()):
        return "ARCHIVED", {}
    if page.locator('[data-qa="vacancy-archived"], [data-qa="vacancy-archive"]'
                    ).get_by_text(re.compile("вакансия в архиве", re.I)).count() or page.get_by_text(
                        re.compile(r"^Вакансия в архиве[.!]?$", re.I)
                    ).count():
        if status_only:
            return "ARCHIVED", {}
        try:
            return "ARCHIVED", parse_page(html, external)
        except HhDetailError as exc:
            if exc.status != "UNAVAILABLE":
                raise
            return "ARCHIVED", {}
    active = page.locator('[data-qa="vacancy-response-link-top"]').count()
    state = "ACTIVE" if active or not status_only else "UNKNOWN"
    return state, {} if status_only else parse_page(html, external)


def demo_check(profile):
    with browser_session(profile, demo=True) as context:
        page = context.pages[0]
        links = search_cards(page, DEMO + "/search/vacancy", demo=True)
        page.evaluate("localStorage.setItem('jobscout-test', 'persisted')")
        fields = [read_card(page, key, demo=True) for key in links]
    with browser_session(profile, demo=True) as context:
        page = context.pages[0]
        read_page(page, DEMO + "/search/vacancy", demo=True)
        persisted = page.evaluate("localStorage.getItem('jobscout-test')") == "persisted"
    return {"found": len(links), "parsed": sum(bool(f) for _, f in fields),
            "archived": sum(s == "ARCHIVED" for s, _ in fields), "session": persisted}

