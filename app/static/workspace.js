(() => {
    const $ = s => document.querySelector(s);
    const all = s => Array.from(document.querySelectorAll(s));
    const root = document.documentElement;
    const form = $('#search'), bulk = $('#bulk'), view = $('#view');
    function save(key, value) {
        try { localStorage.setItem('scout.' + key, value); } catch { /* Session only. */ }
    }
    function sync() {
        const mini = root.dataset.rail === 'mini';
        $('#rail').title = mini ? 'Развернуть навигацию' : 'Свернуть навигацию';
        $('#rail').setAttribute('aria-label',$('#rail').title);
        $('#theme span').textContent = root.dataset.theme === 'dark' ? 'Светлая тема' : 'Тёмная тема';
        $('#theme').title = $('#theme span').textContent;
        $('#theme').setAttribute('aria-label',$('#theme').title);
    }
    sync();
    $('#rail').onclick = () => {
        root.dataset.rail = root.dataset.rail === 'mini' ? 'full' : 'mini';
        save('rail',root.dataset.rail);
        sync();
    };
    $('#theme').onclick = () => {
        root.dataset.theme = root.dataset.theme === 'dark' ? 'light' : 'dark';
        save('theme',root.dataset.theme);
        sync();
    };
    const modal = $('#action-confirm');
    document.addEventListener('submit', e => {
        const button = e.submitter;
        if (!button?.dataset.confirm || button.dataset.approved) return;
        e.preventDefault();
        $('#question').textContent=button.dataset.confirm;
        $('#consequence').textContent=button.dataset.reason || '';
        modal.returnValue='';
        modal.onclose=()=>{
            if(modal.returnValue==='yes'){
                button.dataset.approved='true';
                e.target.requestSubmit(button);
                delete button.dataset.approved;
            }
        };
        modal.showModal();
    });
    document.addEventListener('submit',e=>{
        if (!e.defaultPrevented && e.target!==bulk && e.target.method!=='dialog' &&
            e.submitter?.formTarget!=='_blank') e.target.setAttribute('aria-busy','true');
    });
    window.addEventListener('pageshow',()=>all('[aria-busy]').forEach(el=>el.removeAttribute('aria-busy')));
    for(const node of all('[data-reader-state]')){
        const update=()=>{
            const ready=root.dataset.hhReader==='ready';
            node.textContent=ready?'Расширение подключено':'Расширение не обнаружено';
            node.classList.toggle('chip-green',ready);
        };
        new MutationObserver(update).observe(root,{attributes:true,attributeFilter:['data-hh-reader']});
        update();
    }
    for (const button of all('[data-reveal]')) button.onclick=()=>{
        const panel=document.getElementById(button.dataset.reveal);
        panel.open=true;
        panel.scrollIntoView({block:'start'});
        panel.querySelector('input:not([type=hidden])')?.focus({preventScroll:true});
    };
    function openReview() {
        if (!/^#review-\d+$/.test(location.hash)) return;
        const summary = $(location.hash);
        if (summary) {
            summary.parentElement.open = true;
            summary.scrollIntoView({block:'start'});
            summary.focus();
        }
    }
    openReview();
    window.addEventListener('hashchange', openReview);
    if (!form) return;
    document.addEventListener('click',e => {
        for (const menu of all('.popup[open]')) if (!menu.contains(e.target)) menu.open=false;
    });
    document.addEventListener('keydown',e => {
        if (e.key==='Escape') for (const menu of all('.popup[open]')) {
            menu.open=false;
            menu.querySelector('summary').focus();
        }
        if (e.key==='/' && !e.target.matches('input,textarea,select') && !$('dialog[open]')) {
            e.preventDefault();
            form.elements.q.focus();
        }
    });
    for (const field of all('[data-fast]')) {
        field.title=field.selectedOptions[0]?.textContent || field.getAttribute('aria-label');
        field.onchange = () => form.requestSubmit();
    }
    for (const tab of all('[data-tab]')) tab.onclick = () => {
        const key=tab.dataset.tab;
        form.elements.compare.checked = key==='compare';
        if (key==='week' || form.elements.age.value==='week') form.elements.age.value = key==='week' ? 'week' : '';
        form.requestSubmit();
    };
    form.addEventListener('formdata', e => {
        for (const [key,val] of Array.from(e.formData)) if (!val || key==='sort' && val==='new') e.formData.delete(key);
        if (![...e.formData.keys()].length) e.formData.set("reset","1");
    });
    const active = all('.filters-body select,.filters-body input,[name=run]');
    $('.reset').hidden=![...new FormData(form).keys()].some(k=>k!=='ui' && k!=='reset');
    let count=0;
    for (const field of active) {
        if (field.type==='checkbox' ? !field.checked : !field.value) continue;
        if (field.name==='compare' || (field.name==='age' && field.value==='week' && !form.elements.compare.checked)) continue;
        const btn = document.createElement('button');
        btn.type='button';
        btn.textContent = field.tagName==='SELECT' ? field.selectedOptions[0].textContent :
            field.name==='run' ? 'Запуск №' + field.value : field.name==='salary' ? 'От '+field.value+' ₽' : 'Включая скрытые';
        btn.title='Убрать условие';
        btn.append($('#view .i-close').cloneNode(true));
        btn.onclick=()=>{
            if (field.type==='checkbox') field.checked=false;
            else field.value='';
            form.requestSubmit();
        };
        $('#conditions').append(btn);
        count++;
    }
    if (count) $('#active-filters').textContent=count;
    const emptyPrefs = () => ({widths:{},hidden:[],dense:false});
    let prefs=emptyPrefs();
    try {
        const data=JSON.parse(localStorage.getItem('scout.table'));
        if (data?.widths && Array.isArray(data.hidden)) prefs=data;
    } catch { /* Defaults. */ }
    const persist=()=>save('table',JSON.stringify(prefs));
    function selection() {
        const checked=all('.card-select:checked').length, total=all('.card-select').length;
        bulk.hidden=!checked;
        $('#selected').textContent='Выбрано '+checked+' из '+total;
        if ($('#all')) {
            $('#all').indeterminate=checked>0 && checked<total;
            $('#all').checked=checked===total;
        }
    }
    function selectPage(value) {
        for (const box of all('.card-select')) box.checked=value;
        selection();
    }
    $('#clear').onclick=()=>selectPage(false);
    bulk.onsubmit = e => {
        if (bulk.elements.action.value==='hide') {
            e.preventDefault();
            const modal=$('#confirm');
            modal.returnValue='';
            modal.showModal();
            modal.onclose=()=>{if (modal.returnValue==='yes') HTMLFormElement.prototype.submit.call(bulk);};
        }
    };
    const minWidth = key => ({pick:38,title:205,company:140,pay:109,status:104,actions:144}[key] || 83);
    function layout() {
        const table=$('#results table');
        if (!table) return;
        let min=0;
        for (const [i,th] of Array.from(table.rows[0].cells).entries()) {
            const key=th.dataset.col;
            const hidden=prefs.hidden.includes(key) && !['title','actions','pick'].includes(key);
            for (const tr of table.rows) if (!tr.classList.contains('extra')) tr.cells[i].hidden=hidden;
            const width=prefs.widths[key];
            th.style.width=width ? width+'px' : '';
            if (!hidden) min+=width || minWidth(key);
        }
        table.style.minWidth=min+'px';
        root.dataset.dense=String(prefs.dense);
    }
    function installTable() {
        selection();
        const table=$('#results table');
        $('#columns').disabled=!table;
        $('#choices').replaceChildren();
        if (!table) return;
        $('#all').onchange=e=>selectPage(e.target.checked);
        for (const box of all('.card-select')) box.onchange=selection;
        $('[data-sort]').onclick=()=>{
            form.elements.sort.value=form.elements.sort.value==='salary'?'new':'salary';
            form.requestSubmit();
        };
        for (const th of all('th[data-col]')) {
            const key=th.dataset.col;
            if (key==='pick' || key==='actions') continue;
            const name=th.textContent.trim();
            if (key!=='title') {
                const label=document.createElement('label');
                const toggle=document.createElement('input');
                toggle.type='checkbox';
                toggle.checked=!prefs.hidden.includes(key);
                toggle.onchange=()=>{
                    prefs.hidden=prefs.hidden.filter(k=>k!==key);
                    if (!toggle.checked) prefs.hidden.push(key);
                    layout();persist();
                };
                label.append(toggle,name);
                $('#choices').append(label);
            }
            const grip=document.createElement('span');
            grip.className='grip';
            grip.tabIndex=0;
            grip.setAttribute('role','separator');
            grip.setAttribute('aria-orientation','vertical');
            grip.setAttribute('aria-label','Ширина столбца '+name);
            grip.title='Изменить ширину. Двойной щелчок — сброс';
            const resize=width=>{
                prefs.widths[key]=Math.round(Math.max(minWidth(key),Math.min(640,width)));
                layout();
            };
            grip.onpointerdown=e=>{
                if (e.button!==0) return;
                e.preventDefault();
                const x=e.clientX, w=th.offsetWidth;
                grip.setPointerCapture(e.pointerId);
                grip.onpointermove=event=>resize(w+event.clientX-x);
                grip.onlostpointercapture=()=>{grip.onpointermove=null;persist();};
            };
            grip.onkeydown=e=>{
                if (!['ArrowLeft','ArrowRight'].includes(e.key)) return;
                e.preventDefault();resize(th.offsetWidth+(e.key==='ArrowLeft'?-16:16));persist();
            };
            grip.ondblclick=()=>{delete prefs.widths[key];layout();persist();};
            th.append(grip);
        }
        layout();
        for (const button of all('.info')) button.onclick=()=>{
            const row=button.closest('tr');
            const open=button.getAttribute('aria-expanded')==='true';
            if (open) row.nextElementSibling.remove();
            else {
                const more=document.createElement('tr');
                more.className='extra';
                const cell=more.insertCell();
                cell.colSpan=row.cells.length;
                cell.append(row.querySelector('template').content.cloneNode(true));
                row.after(more);
            }
            button.setAttribute('aria-expanded',String(!open));
        };
    }
    $('#columns').onclick=()=>view.showModal();
    for (const btn of all('[data-close]')) btn.onclick=()=>view.close();
    $('#dense').checked=prefs.dense;
    $('#dense').onchange=e=>{prefs.dense=e.target.checked;layout();persist();};
    $('#defaults').onclick=()=>{
        prefs=emptyPrefs();persist();$('#dense').checked=false;
        for(const box of all('#choices input')) box.checked=true;
        layout();
    };
    installTable();
    new MutationObserver(changes=>{
        if (changes.some(c=>Array.from(c.addedNodes).some(n=>n.id==='results'))) {
            installTable();
            $('[data-total]').textContent=$('.pagination').dataset.count;
        }
    }).observe($('main'),{childList:true});
    window.addEventListener('pageshow',selection);
    // The HH reader temporarily replaces the icon with its status text.
    const linkIcon=$('[data-jobscout-hh] svg')?.cloneNode(true);
    if (linkIcon) new MutationObserver(changes=>{
        for (const {target} of changes) {
            if (target.matches?.('[data-jobscout-hh]') && !target.textContent && !target.children.length)
                target.append(linkIcon.cloneNode(true));
        }
    }).observe($('main'),{childList:true,subtree:true});
})();
