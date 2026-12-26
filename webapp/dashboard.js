/**
 * Дашборд страны — вкладки: Моя страна / Общая статистика / Топы
 */
(() => {
    const tg = window.Telegram.WebApp;
    if (tg) tg.expand();

    const APP_BASE = window.location.origin;

    // Элементы DOM
    const listSection = document.getElementById("list-section");
    const countrySection = document.getElementById("country-section");
    const countriesList = document.getElementById("countries-list");
    const searchInput = document.getElementById("search");
    const statusFilter = document.getElementById("status-filter");
    const countText = document.getElementById("count-text");

    // Детальная карточка
    const countryNameEl = document.getElementById("country-name");
    const flagEl = document.getElementById("country-flag");
    const statusChip = document.getElementById("status-chip");
    const taxChip = document.getElementById("tax-chip");
    const countryRuler = document.getElementById("country-ruler");
    const countryParty = document.getElementById("country-party");

    const statPopulation = document.getElementById("stat-population");
    const statCapacity = document.getElementById("stat-capacity");
    const statBudget = document.getElementById("stat-budget");
    const statBudgetFlow = document.getElementById("stat-budget-flow");
    const statIncome = document.getElementById("stat-income");
    const statExpenses = document.getElementById("stat-expenses");
    const statStability = document.getElementById("stat-stability");
    const statHappiness = document.getElementById("stat-happiness");
    const statWarSupport = document.getElementById("stat-war-support");
    const statBarStability = document.getElementById("stat-bar-stability");
    const statBarHappiness = document.getElementById("stat-bar-happiness");
    const statBarWarSupport = document.getElementById("stat-bar-war-support");

    const statArmyInfantry = document.getElementById("stat-army-infantry");
    const statArmyLight = document.getElementById("stat-army-light");
    const statArmyHeavy = document.getElementById("stat-army-heavy");
    const statArmyArtillery = document.getElementById("stat-army-artillery");
    const statArmyDrones = document.getElementById("stat-army-drones");
    const statArmyNavy = document.getElementById("stat-army-navy");

    const researchList = document.getElementById("research-list");
    const infraList = document.getElementById("infra-list");
    const resourcesList = document.getElementById("resources-list");

    const updatedAt = document.getElementById("updated-at");

    let currentCountry = null;
    let allCountries = [];
    let prevData = null;

    // =====================================================================
    // Инициализация
    // =====================================================================
    function init() {
        loadCountries();
        if (tg) {
            tg.expand();
            tg.setHeaderColor('#0a0b0e');
            tg.setBackgroundColor('#0a0b0e');
        }

        // URL параметр country (из бота), иначе — своя страна пользователя
        const urlParams = new URLSearchParams(window.location.search);
        const countryParam = urlParams.get('country');
        if (countryParam) {
            fetchCountry(countryParam);
        } else {
            loadMyCountry();
        }

        // Автообновление каждые 60 секунд
        setInterval(() => {
            if (currentCountry) {
                fetchCountry(currentCountry.name);
            } else {
                loadMyCountry();
            }
        }, 60 * 1000);
    }

    async function loadMyCountry() {
        try {
            const resp = await fetch(`${APP_BASE}/api/my_country`, {
                credentials: 'include',
            });
            if (resp.status === 401) {
                if (window.__warlordHandle401) window.__warlordHandle401();
                return;
            }
            if (resp.status === 404) {
                showNoCountry();
                return;
            }
            if (!resp.ok) throw new Error('Ошибка загрузки страны');
            const data = await resp.json();
            if (!data || !data.name) {
                showNoCountry();
                return;
            }
            currentCountry = data;
            renderCountry(data);
            showCountrySection();
        } catch (err) {
            console.error(err);
            showNoCountry();
        }
    }

    function showNoCountry() {
        currentCountry = null;
        if (countryNameEl) countryNameEl.textContent = 'Страна не привязана';
        if (countryRuler) countryRuler.textContent = 'Правитель: —';
        if (countryParty) countryParty.textContent = 'Партия: — | Идеология: —';
        if (statusChip) { statusChip.textContent = '—'; statusChip.className = 'status-chip'; }
        if (flagEl) flagEl.textContent = '🏳️';
        [statPopulation, statCapacity, statBudget, statBudgetFlow, statIncome,
         statExpenses, statStability, statHappiness, statWarSupport,
         statArmyInfantry, statArmyLight, statArmyHeavy, statArmyArtillery,
         statArmyDrones, statArmyNavy].forEach(el => {
            if (el) el.textContent = '—';
        });
        [statBarStability, statBarHappiness, statBarWarSupport].forEach(el => {
            if (el) el.style.width = '0%';
        });
        if (updatedAt) updatedAt.textContent = 'Обновлено: —';
        showCountrySection();
    }

    // =====================================================================
    // Загрузка стран
    // =====================================================================
    async function loadCountries() {
        try {
            const resp = await fetch(`${APP_BASE}/api/countries`, {
                credentials: 'include',
            });
            if (!resp.ok) throw new Error('Ошибка загрузки стран');
            const data = await resp.json();
            allCountries = data.countries || [];
            renderCountries(allCountries);
        } catch (err) {
            console.error(err);
            countriesList.innerHTML = `<div class="empty-state">Ошибка загрузки: ${err.message}</div>`;
            countText.textContent = 'Ошибка';
        }
    }

    function renderCountries(countries) {
        const search = (searchInput.value || '').toLowerCase();
        const statusFilterVal = statusFilter.value;

        const filtered = countries.filter(c => {
            const matchSearch = (c.name || '').toLowerCase().includes(search);
            const matchStatus = !statusFilterVal || c.status === statusFilterVal;
            return matchSearch && matchStatus;
        });

        countText.textContent = `${filtered.length} стран`;

        if (filtered.length === 0) {
            countriesList.innerHTML = `<div class="empty-state">Страны не найдены</div>`;
            return;
        }

        countriesList.innerHTML = filtered.map(c => {
            const pop = c.population || 0;
            const bud = c.budget || 0;
            const army = c.army_infantry || 0;
            const status = (c.status || 'active').toLowerCase();
            return `
                <div class="country-card-item" onclick="openCountry('${c.name.replace(/'/g, "\\'")}')">
                    <div class="country-header-item">
                        <div class="country-flag-mini">${c.flag_file_id ? '🏁' : '🏳️'}</div>
                        <div class="country-name">${escapeHtml(c.name)}</div>
                        <span class="status-chip status-${status}">${c.status}</span>
                    </div>
                    <div class="country-stats">
                        <div class="country-stat">
                            <div class="country-stat-label">Население</div>
                            <div class="country-stat-value">${pop.toLocaleString()}</div>
                        </div>
                        <div class="country-stat country-stat-value country-budget">${bud.toLocaleString()} ₽</div>
                        <div class="country-stat country-stat-value country-army">${army.toLocaleString()}</div>
                    </div>
                </div>
            `;
        }).join('');
    }

    // =====================================================================
    // Открыть страну
    // =====================================================================
    window.openCountry = function (name) {
        fetchCountry(name);
    };

    async function fetchCountry(name) {
        try {
            const resp = await fetch(`${APP_BASE}/api/country/${encodeURIComponent(name)}`);
            if (!resp.ok) throw new Error('Страна не найдена');
            const data = await resp.json();
            currentCountry = data;
            renderCountry(data);
            showCountrySection();
        } catch (err) {
            console.error(err);
            alert('Ошибка загрузки страны: ' + err.message);
        }
    }

    function renderCountry(c) {
        const pop = c.population || 0;
        const bud = c.budget || 0;
        const inc = c.income_daily || 0;
        const exp = c.expenses_daily || 0;
        const army = c.army_infantry || 0;
        const light = c.army_light_vehicles || 0;
        const heavy = c.army_heavy_wheeled || 0;
        const art = c.army_artillery || 0;
        const drones = c.army_drones || 0;
        const navy = c.army_navy || 0;
        const stab = c.stability || 0;
        const hap = c.happiness || 0;
        const ws = c.war_support || 0;

        countryNameEl.textContent = escapeHtml(c.name);
        countryRuler.textContent = `Правитель: ${c.ruler || '—'}`;
        countryParty.textContent = `Партия: ${c.party || '—'} | Идеология: ${c.ideology || '—'}`;
        flagEl.textContent = c.flag_file_id ? '🏁' : '🏳️';

        const status = (c.status || 'active').toLowerCase();
        statusChip.textContent = c.status || 'active';
        statusChip.className = 'status-chip';
        if (status === 'afk') statusChip.classList.add('status-afk');
        else if (status === 'inactive') statusChip.classList.add('status-inactive');
        else statusChip.classList.add('status-active');

        taxChip.textContent = c.tax_level || 'Средний';

        // Статистика
        statPopulation.textContent = pop.toLocaleString();
        statCapacity.textContent = `/ ${c.population_capacity || 0}`;
        statBudget.textContent = bud.toLocaleString() + ' ₽';
        statIncome.textContent = `+${inc.toLocaleString()} ₽`;
        statExpenses.textContent = `-${exp.toLocaleString()} ₽`;

        const net = inc - exp;
        statBudgetFlow.textContent = net >= 0 ? `+${net.toLocaleString()} ₽/день` : `${net.toLocaleString()} ₽/день`;
        statBudgetFlow.className = `stat-flow ${net >= 0 ? 'positive' : 'negative'}`;

        statStability.textContent = stab.toFixed(1) + '%';
        statHappiness.textContent = hap.toFixed(1) + '%';
        statWarSupport.textContent = ws.toFixed(1) + '%';

        statBarStability.style.width = Math.max(0, Math.min(100, stab)) + '%';
        statBarHappiness.style.width = Math.max(0, Math.min(100, hap)) + '%';
        statBarWarSupport.style.width = Math.max(0, Math.min(100, ws)) + '%';

        statBarStability.style.backgroundColor = getStatColor(stab);
        statBarHappiness.style.backgroundColor = getStatColor(hap);
        statBarWarSupport.style.backgroundColor = getStatColor(ws);

        statArmyInfantry.textContent = army.toLocaleString();
        statArmyLight.textContent = light.toLocaleString();
        statArmyHeavy.textContent = heavy.toLocaleString();
        statArmyArtillery.textContent = art.toLocaleString();
        statArmyDrones.textContent = drones.toLocaleString();
        statArmyNavy.textContent = navy.toLocaleString();

        // Динамика
        if (prevData) {
            renderDyn(statPopulation, prevData.population, pop);
            renderDyn(statBudget, prevData.budget, bud);
            renderDyn(statArmyInfantry, prevData.army_infantry, army);
            renderDyn(statStability, prevData.stability, stab);
            renderDyn(statHappiness, prevData.happiness, hap);
            renderDyn(statWarSupport, prevData.war_support, ws);
        }

        updatedAt.textContent = 'Обновлено: ' + new Date().toLocaleTimeString('ru-RU');
        prevData = { ...c };

        // Исследования
        renderList(researchList, c.research_json || [], 'Исследований нет');
        // Инфраструктура
        renderList(infraList, c.settlements_json || [], 'Нет населённых пунктов');
        // Ресурсы
        renderList(resourcesList, c.resources_json || [], 'Нет ресурсов');
    }

    function getStatColor(val) {
        if (val >= 70) return 'linear-gradient(90deg, #42b883, #3aa371)';
        if (val >= 40) return 'linear-gradient(90deg, #faa61a, #f09323)';
        return 'linear-gradient(90deg, #f04747, #c43a3a)';
    }

    function renderDyn(el, old, cur) {
        const diff = cur - old;
        if (Math.abs(diff) < 0.001) {
            el.style.color = varTextMuted();
            return;
        }
        if (diff > 0) {
            el.style.color = '#42b883';
            el.innerHTML = `<span style="color:#42b883">+(+) ${diff.toLocaleString()}</span> ${cur.toLocaleString()}`;
        } else {
            el.style.color = '#f04747';
            el.innerHTML = `<span style="color:#f04747">(-) ${Math.abs(diff).toLocaleString()}</span> ${cur.toLocaleString()}`;
        }
    }

    function varTextMuted() { return '#9aa3ad'; }

    function renderList(container, items, emptyText) {
        if (!items || items.length === 0) {
            container.innerHTML = `<div class="empty-list">${emptyText}</div>`;
            return;
        }
        container.innerHTML = items.map(item => {
            const name = typeof item === 'object' ? (item.name || item) : item;
            const val = typeof item === 'object' && item.value !== undefined ? ` ×${item.value}` : '';
            return `<div class="${getItemClass(item)}">${escapeHtml(String(name))}${escapeHtml(String(val))}</div>`;
        }).join('');
    }

    function getItemClass(item) {
        if (typeof item === 'object') {
            const name = String(item.name || '').toLowerCase();
            if (name.includes('исследов') || name.includes('техн')) return 'research-item';
            if (name.includes('город') || name.includes('деревн') || name.includes('посёл') || name.includes('село')) return 'infra-item';
            return 'resource-item';
        }
        return 'resource-item';
    }

    // =====================================================================
    // Навигация
    // =====================================================================
    window.showList = function () {
        listSection.classList.remove('hidden');
        countrySection.classList.add('hidden');
        currentCountry = null;
        prevData = null;
        loadCountries();
    };

    function showCountrySection() {
        listSection.classList.add('hidden');
        countrySection.classList.remove('hidden');
    }

    // Поиск
    searchInput.addEventListener('input', () => {
        renderCountries(allCountries);
    });

    statusFilter.addEventListener('change', () => {
        renderCountries(allCountries);
    });

    // Кнопка обновления
    window.refreshData = function () {
        loadCountries();
        loadMyCountry();
    };

    // =====================================================================
    // Утилиты
    // =====================================================================
    function escapeHtml(str) {
        if (!str) return '';
        return str
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;');
    }

    // Запуск
    init();
})();
