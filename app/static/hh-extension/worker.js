// Inject only into the specific tab opened from a JobScout link.
async function capture(id) {
    if (!/^(?:[a-z0-9-]+\.)?hh\.ru$/.test(location.hostname)) return null;
    const same = location.pathname.replace(/\/$/, "") === "/vacancy/" + id;
    const qa = key => document.querySelector('[data-qa="' + key + '"]');
    if (!document.body) return null;
    const desc = qa("vacancy-description") || qa("vacancy-description-text") ||
        document.querySelector('[itemprop="description"]:not(meta)');
    if (document.querySelector('input[name="captcha"],iframe[src*="captcha"]') ||
        /captcha|капча/i.test(document.title)) return {error:"HH запросил капчу"};
    if (same && !desc && /^\s*У\s+вас\s+нет\s+доступа\s+к\s+этой\s+вакансии[.!]?\s*$/im.test(document.body.innerText)) {
        return {state:"ARCHIVED",archive_marker:"vacancy-restricted"};
    }
    if (!desc && (same || /^\/(account\/login|login|auth)(\/|$)/.test(location.pathname)) &&
        /^\s*Вам\s+не\s*доступна\s+эта\s+вакансия(?:\.|$)/im.test(document.body.innerText)) {
        return {state:"UNAVAILABLE",denial:"Вам недоступна эта вакансия."};
    }
    if (!same) return {error:/^\/(account\/login|login|auth)(\/|$)/.test(location.pathname)
        ? "HH запросил вход" : "HH перенаправил на другую страницу"};
    const archived = /вакансия\s+в\s+архиве/i.test(document.title) ||
        /^В\s+архиве(?:\s|$)/i.test(qa("vacancy-title-archived-text")?.innerText.trim() || "") ||
        /вакансия\s+в\s+архиве/i.test((qa("vacancy-archived") || qa("vacancy-archive"))?.innerText || "") ||
        /^[ \t]*Вакансия\s+в\s+архиве[.!]?[ \t]*$/im.test(document.body.innerText);
    if (archived) return {state:"ARCHIVED",archive_marker:"vacancy-archived"};
    const title = qa("vacancy-title") || document.querySelector("h1");
    let heading = title?.innerText?.trim();
    let description = desc?.innerText?.trim() || "";
    const fragment = document.createElement("div");
    function field(name, text) {
        if (!text) return;
        const node = document.createElement("div");
        node.dataset.qa = name;
        node.innerText = text.trim();
        fragment.append(node);
    }
    const jobs = [];
    for (const tag of document.querySelectorAll('script[type="application/ld+json"]')) {
        let data;
        try { data = JSON.parse(tag.textContent); } catch { continue; }
        for (const entry of [data].flat()) {
            for (const item of [entry,entry?.["@graph"]].flat()) {
                if (item?.["@type"] === "JobPosting") jobs.push(item);
            }
        }
    }
    const job = jobs.find(j=>String(j.identifier?.value) === id) ||
        (jobs.length === 1 && !jobs[0].identifier?.value ? jobs[0] : null);
    if (!job && jobs.length) return {error:"Номер вакансии на HH не совпал"};
    if (job) {
        if (!heading && typeof job.title === "string") heading = job.title.trim();
        if (description.length < 40 && typeof job.description === "string") {
            const template = document.createElement("template");
            template.innerHTML = job.description.slice(0,150000);
            template.content.querySelectorAll("script,style").forEach(node=>node.remove());
            template.content.querySelectorAll("br,p,li,div").forEach(node=>node.after("\n"));
            description = template.content.textContent.trim();
        }
        const locations = Array.isArray(job.jobLocation) ? job.jobLocation : [job.jobLocation];
        const meta = document.createElement("script");
        const pay = job.baseSalary;
        const amount = pay?.value;
        meta.type = "application/ld+json";
        meta.textContent = JSON.stringify({
            "@type":"JobPosting", identifier:{value:id}, datePosted:job.datePosted,
            baseSalary:pay && {currency:pay.currency,value:{
                minValue:amount?.minValue,maxValue:amount?.maxValue,unitText:amount?.unitText,
                value:typeof amount === "object" ? amount?.value : amount
            }},
            jobLocationType:job.jobLocationType, employmentType:job.employmentType,
            hiringOrganization:{name:job.hiringOrganization?.name},
            jobLocation:locations.slice(0,10).map(loc=>({
                geo:{latitude:loc?.geo?.latitude,longitude:loc?.geo?.longitude},address:{
                addressLocality:loc?.address?.addressLocality,addressRegion:loc?.address?.addressRegion,
                streetAddress:loc?.address?.streetAddress
            }}))
        }).replaceAll("<","\\u003c");
        fragment.append(meta);
    }
    if (!heading) return {error:"HH не показал название вакансии"};
    if (!description) return {error:"На странице HH не найдено описание"};
    if (description.length < 40) return {error:"В описании меньше 40 символов"};
    field("vacancy-title", heading);
    field("vacancy-description", description.slice(0,40000));
    const salary = ["vacancy-salary","vacancy-compensation","vacancy-salary-compensation-type-net",
        "vacancy-salary-compensation-type-gross"].map(k=>qa(k)?.innerText).find(s=>s && /\d/.test(s));
    field("vacancy-salary",salary);
    for (const k of ["vacancy-company-name","vacancy-experience"])
        field(k, qa(k)?.innerText);
    const addresses = document.querySelectorAll('[data-qa="vacancy-view-raw-address"],[data-qa="vacancy-address-text"],[data-qa="vacancy-address"],[data-qa="vacancy-view-address"],[itemprop="streetAddress"]');
    for (const node of addresses) field("vacancy-view-raw-address",node.innerText?.slice(0,500));
    const formats = ["vacancy-work-format","work-formats","vacancy-view-work-formats",
        "vacancy-view-work-format","vacancy-work-formats"];
    let format = formats.map(k=>qa(k)?.innerText).find(Boolean);
    if (!format) {
        const lines = document.body.innerText.split("\n").map(s=>s.trim()).filter(Boolean);
        const idx = lines.findIndex(s=>/^формат работы\s*:?/i.test(s));
        if (idx >= 0) format = lines[idx].replace(/^формат работы\s*:?\s*/i,"") || lines[idx+1];
    }
    if (format && format.length<=150) field("vacancy-work-format",format);
    for (const skill of document.querySelectorAll('[data-qa="skills-element"]'))
        field("skills-element",skill.innerText);
    return {html:fragment.innerHTML,state:"ACTIVE"};
}

async function openAndSave(origin,url,id,background) {
    const tab = await chrome.tabs.create({url,active:!background});
    let untouched = background;
    const endpoint = origin + "/api/open-card";
    let error = "Страница HH не загрузилась за 30 секунд";
    for (let i=0;i<40;i++) {
        await new Promise(resolve=>setTimeout(resolve,750));
        const current = await chrome.tabs.get(tab.id).catch(()=>null);
        if (!current) return {error:"Вкладка HH закрыта до чтения"};
        if (current.active) untouched = false;
        if (!current.url || current.url === "about:blank") continue;
        const results = await chrome.scripting.executeScript({
            target:{tabId:tab.id},func:capture,args:[id]
        }).catch(()=>null);
        if (!results) {
            error = "Расширение не получило доступ к странице HH";
            continue;
        }
        const [result] = results;
        if (!result?.result) continue;
        if (result.result.error) {
            error = result.result.error;
            continue;
        }
        if (current.status !== "complete" && (i < 4 || result.result.denial)) continue;
        const opts = {credentials:"omit",redirect:"error",cache:"no-store"};
        const token = await fetch(endpoint,opts);
        if (!token.ok) return {error:"JobScout не выдал ключ сохранения (HTTP " + token.status + ")"};
        const {csrf} = await token.json();
        const res = await fetch(endpoint,{...opts,method:"POST",
            body:new URLSearchParams({...result.result,url,csrf})});
        if (!res.ok) return {error:({
            403:"JobScout отклонил запрос. Обновите страницу",
            404:"Карточки уже нет в JobScout",
            422:"JobScout не распознал описание HH"
        })[res.status] || "Ошибка сохранения в JobScout (HTTP " + res.status + ")"};
        const saved = await res.json();
        if (untouched) {
            const last = await chrome.tabs.get(tab.id).catch(()=>null);
            if (last && !last.active && current.url && last.url === current.url && !last.pendingUrl)
                await chrome.tabs.remove(tab.id).catch(()=>{});
        }
        return {...saved,saved:true};
    }
    return {saved:false,error};
}

chrome.runtime.onMessage.addListener((message,sender,reply)=>{
    const match = /^https:\/\/hh\.ru\/vacancy\/(\d{1,24})\/?$/.exec(message.url);
    const origin = new URL(sender.url).origin;
    if (!match || !["http://localhost:8000","http://127.0.0.1:8000"].includes(origin)) return;
    openAndSave(origin,message.url,match[1],message.background === true).then(reply)
        .catch(()=>reply({saved:false,error:"Не удалось связаться с JobScout. Проверьте Docker"}));
    return true;
});
