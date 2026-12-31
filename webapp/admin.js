/**
 * Админ-панель: пользователи, страны, топы, статистика, логи
 */
(() => {
    const tg = window.Telegram.WebApp;
    if (tg) tg.expand();

    const APP_BASE = window.location.origin;

    // Элементы DOM
    const usersList = document.getElementById("users-list");
    const countriesList = document.getElementById("countries-list");
    const topsList = document.getElementById("tops-list");
    const logsList = document.getElementById("logs-list");

    const searchUsers = document.getElementById("admin-user-search");
    const searchCountries = document.getElementById("admin-country-search");
    const userRoleFilter = document.getElementById("admin-user-role-filter");
    const countryStatusFilter = document.getElementById("admin-country-status");
    const logTypeSelect = document.getElementById("admin-log-type");

    // =====================================================================
    // Инициализация
    // =====================================================================
    async function initAdmin() {
        // Проверка авторизации
        try {
            const resp = await fetch(`${APP_BASE}/api/me`, { credentials: "include" });
            if (!resp.ok) {
                window.location.href = "/login";
                return;
            }
            const user = await resp.json();
            // Блок 6: три админские роли + legacy admin (нормализуется сервером)
            const ADMIN_ROLE_IDS = ["supreme_admin", "war_curator", "moderator", "admin"];
            window.ADMIN_ME = user;
            if (!ADMIN_ROLE_IDS.includes(user.role)) {
                window.location.href = "/dashboard.html";
                return;
            }
        } catch (e) {
            window.location.href = "/login";
            return;
        }

        document.getElementById("logout-btn").addEventListener("click", async () => {
            await fetch(`${APP_BASE}/api/logout`, { credentials: "include" });
            window.location.href = "/login";
        });

        loadUsers();
        loadCountries();
        loadTops();
        loadStats();
        loadLogs();

        // Поиск пользователей
        searchUsers.addEventListener("input", () => renderUsers());
        userRoleFilter.addEventListener("change", () => renderUsers());

        // Поиск стран
        searchCountries.addEventListener("input", () => renderCountries());
        countryStatusFilter.addEventListener("change", () => renderCountries());

        // Логи
        logTypeSelect.addEventListener("change", () => loadLogs());

        document.getElementById("btn-refresh-users").addEventListener("click", loadUsers);
        document.getElementById("btn-refresh-countries").addEventListener("click", loadCountries);
        document.getElementById("btn-refresh-logs").addEventListener("click", loadLogs);
    }

    // =====================================================================
    // Пользователи
    // =====================================================================
    async function loadUsers() {
        try {
            const resp = await fetch(`${APP_BASE}/api/admin/users`, { credentials: "include" });
            if (!resp.ok) throw new Error("Не удалось загрузить пользователей");
            const users = await resp.json();
            renderUsers(users);
        } catch (err) {
            console.error(err);
            usersList.innerHTML = `<div class="empty-state">Ошибка загрузки пользователей</div>`;
        }
    }

    const ROLE_OPTIONS = [
        { id: "supreme_admin", label: "Верховный администратор" },
        { id: "war_curator", label: "Куратор войны" },
        { id: "moderator", label: "Модератор" },
        { id: "player", label: "Игрок (снять роль)" },
    ];
    const ROLE_LABELS = {
        supreme_admin: "Верховный администратор",
        war_curator: "Куратор войны",
        moderator: "Модератор",
        player: "Игрок",
        admin: "Верховный администратор",
    };
    function normalizeRole(r) { return r === "admin" ? "supreme_admin" : (r || "player"); }
    function canManageRoles() {
        const me = window.ADMIN_ME;
        return !!(me && Array.isArray(me.permissions) && me.permissions.includes("manage_roles"));
    }

    function renderUsers(users = []) {
        const search = searchUsers.value.toLowerCase();
        const roleFilter = userRoleFilter.value;

        const filtered = users.filter(u => {
            const matchSearch = (u.name || u.telegram_username || "").toLowerCase().includes(search);
            const matchRole = !roleFilter || normalizeRole(u.role) === roleFilter || u.role === roleFilter;
            return matchSearch && matchRole;
        });

        const canRoles = canManageRoles();
        usersList.innerHTML = filtered.map(u => {
            const role = normalizeRole(u.role);
            const confirmedBadge = u.is_confirmed ? '<span class="status-chip status-active">Подтверждён</span>' : '<span class="status-chip status-afk">Ожидает</span>';
            const roleBadge = `<span class="status-chip status-active">${escapeHtml(ROLE_LABELS[role] || role)}</span>`;
            const roleSelect = canRoles ? `
                <select id="role-select-${u.id}" class="admin-role-select" style="background:#0b1220;color:#e5e7eb;border:1px solid rgba(255,255,255,.15);border-radius:8px;padding:5px 8px;">
                    ${ROLE_OPTIONS.map(o => `<option value="${o.id}" ${o.id === role ? "selected" : ""}>${escapeHtml(o.label)}</option>`).join("")}
                </select>
                <button class="btn btn-small btn-action" onclick="adminSetRole(${u.id})">Сохранить роль</button>
                ${role !== "player" ? `<button class="btn btn-danger btn-small" onclick="adminRemoveRole(${u.id})">Снять роль</button>` : ""}
            ` : `<span class="status-chip">${escapeHtml(ROLE_LABELS[role] || role)}</span>`;
            return `
                <div class="country-card-item">
                    <div class="country-header-item">
                        <div class="country-name">${escapeHtml(u.telegram_username || u.telegram_id)}</div>
                        ${roleBadge}
                        ${confirmedBadge}
                    </div>
                    <div class="country-stats">
                        <div class="country-stat">
                            <div class="country-stat-label">Telegram ID</div>
                            <div class="country-stat-value">${u.telegram_id}</div>
                        </div>
                        <div class="country-stat country-stat-value country-budget">${u.country_name || u.faction_name || "—"}</div>
                    </div>
                    <div class="country-actions" style="flex-wrap:wrap;gap:8px;align-items:center;">
                        ${roleSelect}
                        <button class="btn btn-danger btn-small" onclick="adminBanUser(${u.id})">${u.is_confirmed ? "Заблокировать" : "Удалить"}</button>
                    </div>
                </div>
            `;
        }).join('');
    }

    async function adminSetRole(userId) {
        const sel = document.getElementById(`role-select-${userId}`);
        const role = sel ? sel.value : "supreme_admin";
        try {
            const resp = await fetch(`${APP_BASE}/api/admin/users/${userId}/make_admin`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                credentials: "include",
                body: JSON.stringify({ role }),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Ошибка назначения роли");
            alert(data.message || "Роль сохранена");
            loadUsers();
        } catch (err) {
            alert("Ошибка: " + err.message);
        }
    }

    async function adminRemoveRole(userId) {
        if (!confirm("Снять админскую роль с пользователя?")) return;
        try {
            const resp = await fetch(`${APP_BASE}/api/admin/users/${userId}/remove_admin`, {
                method: "POST",
                credentials: "include",
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Ошибка снятия роли");
            alert(data.message || "Роль снята");
            loadUsers();
        } catch (err) {
            alert("Ошибка: " + err.message);
        }
    }

    async function adminBanUser(userId) {
        try {
            const resp = await fetch(`${APP_BASE}/api/admin/users/${userId}/ban`, {
                method: "POST",
                credentials: "include",
            });
            if (!resp.ok) throw new Error("Ошибка действия");
            loadUsers();
        } catch (err) {
            alert("Ошибка: " + err.message);
        }
    }

    window.adminSetRole = adminSetRole;
    window.adminRemoveRole = adminRemoveRole;
    window.adminBanUser = adminBanUser;
    window.adminAction = async (userId, action) => {
        if (action === "make_admin") return adminSetRole(userId);
        if (action === "remove_admin") return adminRemoveRole(userId);
        if (action === "ban") return adminBanUser(userId);
    };

    // =====================================================================
    // Страны
    // =====================================================================
    async function loadCountries() {
        try {
            const resp = await fetch(`${APP_BASE}/api/countries`, { credentials: "include" });
            if (!resp.ok) throw new Error("Не удалось загрузить страны");
            const data = await resp.json();
            renderCountries(data.countries || []);
        } catch (err) {
            console.error(err);
            countriesList.innerHTML = `<div class="empty-state">Ошибка загрузки стран</div>`;
        }
    }

    function renderCountries(countries = []) {
        const search = searchCountries.value.toLowerCase();
        const statusFilter = countryStatusFilter.value;

        const filtered = countries.filter(c => {
            const matchSearch = (c.name || "").toLowerCase().includes(search);
            const matchStatus = !statusFilter || c.status === statusFilter;
            return matchSearch && matchStatus;
        });

        countriesList.innerHTML = filtered.map(c => `
            <div class="country-card-item">
                <div class="country-header-item">
                    <div class="country-flag-mini">${c.flag_file_id ? '🏁' : '🏳️'}</div>
                    <div class="country-name">${escapeHtml(c.name)}</div>
                    <span class="status-chip status-${c.status}">${c.status}</span>
                </div>
                <div class="country-stats">
                    <div class="country-stat">
                        <div class="country-stat-label">Население</div>
                        <div class="country-stat-value">${c.population}</div>
                    </div>
                    <div class="country-stat country-stat-value country-budget">${c.budget.toLocaleString()} ₽</div>
                    <div class="country-stat country-stat-value country-army">${c.army_infantry}</div>
                </div>
                <div class="country-actions">
                    <button class="btn btn-small btn-action" onclick="adminEditCountry('${c.name}')">Редактировать</button>
                    <button class="btn btn-danger btn-small" onclick="adminAnregCountry('${c.name}')">Анрег</button>
                </div>
            </div>
        `).join('');
    }

    window.adminEditCountry = async (name) => {
        // Открываем модалку редактирования
        try {
            const resp = await fetch(`${APP_BASE}/api/country/${encodeURIComponent(name)}`, { credentials: "include" });
            if (!resp.ok) throw new Error("Не удалось загрузить страну");
            const c = await resp.json();
            openEditCountryModal(c);
        } catch (err) {
            alert("Ошибка загрузки страны: " + err.message);
        }
    };

    function openEditCountryModal(c) {
        const modal = document.createElement("div");
        modal.className = "modal-overlay";
        modal.innerHTML = `
            <div class="modal">
                <div class="modal-header">
                    <h3>Редактирование: ${escapeHtml(c.name)}</h3>
                    <button class="btn btn-danger btn-small" onclick="this.closest('.modal-overlay').remove()">Закрыть</button>
                </div>
                <div class="modal-body">
                    <div class="form-group">
                        <label>Попulação</div>
                        <input type="number" id="edit-population" value="${c.population}">
                    </div>
                    <div class="form-group">
                        <label>Бюджет</div>
                        <input type="number" id="edit-budget" value="${c.budget}" step="any">
                    </div>
                    <div class="form-group">
                        <div class="country-stat country-stat-value country-army">${c.army_infantry}</div>
                    </div>
                    <div class="form-group">
                        <label>Стабильность</label>
                        <input type="number" id="edit-stability" value="${c.stability}" min="0" max="100">
                    </div>
                    <div class="form-group">
                        <label>Счастье</label>
                        <input type="number" id="edit-happiness" value="${c.happiness}" min="0" max="100">
                    </div>
                    <div class="form-group">
                        <label>Поддержка войны</label>
                        <input type="number" id="edit-war-support" value="${c.war_support}" min="0" max="100">
                    </div>
                </div>
                <div class="modal-footer">
                    <button class="btn btn-primary" id="btn-save-country">Сохранить</button>
                    <button class="btn" onclick="this.closest('.modal-overlay').remove()">Отмена</button>
                </div>
            </div>
        `;
        document.body.appendChild(modal);

        document.getElementById("btn-save-country").addEventListener("click", async () => {
            const fields = {
                population: document.getElementById("edit-population").value,
                budget: document.getElementById("edit-budget").value,
                stability: document.getElementById("edit-stability").value,
                happiness: document.getElementById("edit-happiness").value,
                war_support: document.getElementById("edit-war-support").value,
            };
            try {
                for (const [field, value] of Object.entries(fields)) {
                    await fetch(`${APP_BASE}/api/admin/country/${encodeURIComponent(c.name)}/field`, {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        credentials: "include",
                        body: JSON.stringify({ field, value }),
                    });
                }
                alert("Сохранено");
                modal.remove();
                loadCountries();
            } catch (err) {
                alert("Ошибка: " + err.message);
            }
        });
    }

    window.adminAnregCountry = async (name) => {
        if (!confirm(`Анрегнуть страну "${name}"? Это необратимо.`)) return;
        try {
            const resp = await fetch(`${APP_BASE}/api/admin/country/${encodeURIComponent(name)}/anreg`, {
                method: "POST",
                credentials: "include",
            });
            if (!resp.ok) throw new Error("Не удалось анрегнуть");
            alert("Страна анрегнута");
            loadCountries();
        } catch (err) {
            alert("Ошибка: " + err.message);
        }
    };

    // =====================================================================
    // Топы
    // =====================================================================
    async function loadTops() {
        if (!topsList) return;
        try {
            const resp = await fetch(`${APP_BASE}/api/admin/tops`, { credentials: "include" });
            if (!resp.ok) throw new Error("Не удалось загрузить топы");
            const tops = await resp.json();
            renderTops(tops);
        } catch (err) {
            console.error(err);
            topsList.innerHTML = `<div class="empty-state">Ошибка загрузки топов</div>`;
        }
    }

    function renderTops(tops) {
        topsList.innerHTML = tops.map(top => `
            <div class="country-card-item">
                <div class="country-header-item">
                    <div class="country-name">${escapeHtml(top.name)}</div>
                    <span class="status-chip status-active">${top.field}</span>
                </div>
                <div class="country-stats">
                    <div class="country-stat">
                        <div class="country-stat-label">Порядок</div>
                        <div class="country-stat-value">${top.order_type}</div>
                    </div>
                    <div class="country-stat country-stat-value country-army">${top.items.length} стран</div>
                </div>
                <div class="country-actions">
                    <button class="btn btn-small btn-action" onclick="adminEditTop(${top.id})">Редактировать</button>
                    <button class="btn btn-danger btn-small" onclick="adminDeleteTop(${top.id})">Удалить</button>
                </div>
            </div>
            <div class="top-items">
                ${top.items.map((item, i) => {
                    const medal = i === 0 ? "🥇" : i === 1 ? "🥈" : i === 2 ? "🥉" : "";
                    return `<div class="top-item"><span class="top-name">${escapeHtml(item.name)}</span> <span class="top-value">${item.value}</span></div>`;
                }).join("")}
            </div>
        `).join('');
    }

    window.adminEditTop = async (topId) => {
        const newName = prompt("Введите новое название топа:");
        if (!newName) return;
        try {
            const resp = await fetch(`${APP_BASE}/api/admin/top/${topId}/edit`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                credentials: "include",
                body: JSON.stringify({ name: newName.trim() }),
            });
            if (!resp.ok) throw new Error("Не удалось обновить топ");
            loadTops();
        } catch (err) {
            alert("Ошибка: " + err.message);
        }
    };

    window.adminDeleteTop = async (topId) => {
        if (!confirm("Удалить этот топ?")) return;
        try {
            const resp = await fetch(`${APP_BASE}/api/admin/top/${topId}/delete`, {
                method: "POST",
                credentials: "include",
            });
            if (!resp.ok) throw new Error("Не удалось удалить топ");
            loadTops();
        } catch (err) {
            alert("Ошибка: " + err.message);
        }
    };

    // =====================================================================
    // Статистика
    // =====================================================================
    async function loadStats() {
        try {
            const resp = await fetch(`${APP_BASE}/api/admin/stats`, { credentials: "include" });
            if (!resp.ok) throw new Error("Не удалось загрузить статистику");
            const stats = await resp.json();
            document.getElementById("admin-stat-total").textContent = stats.total;
            document.getElementById("admin-stat-active").textContent = stats.active;
            document.getElementById("admin-stat-inactive").textContent = stats.inactive;
            document.getElementById("admin-stat-afk").textContent = stats.afk;
        } catch (err) {
            console.error(err);
        }
    }

    // =====================================================================
    // Логи
    // =====================================================================
    async function loadLogs() {
        const type = logTypeSelect.value;
        try {
            const resp = await fetch(`${APP_BASE}/api/admin/logs/${logType}`, { credentials: "include" });
            if (!resp.ok) throw new Error("Не удалось загрузить логи");
            const rows = await resp.json();
            renderLogs(rows);
        } catch (err) {
            console.error(err);
            logsList.innerHTML = `<div class="empty-state">Ошибка загрузки логов</div>`;
        }
    }

    function renderLogs(rows) {
        logsList.innerHTML = rows.map(r => {
            const ts = r.timestamp || r.created_at || "";
            return `<div class="country-card-item">
                <div class="country-header-item">
                    <div class="country-name">${escapeHtml(r.text || r.message || "")}</div>
                    <span class="status-chip">${r.reason || ""}</span>
                </div>
                <div class="country-stats">
                    <div class="country-stat"><div class="country-stat-label">Время</div><div class="country-stat-value">${ts}</div></div>
                    <div class="country-stat country-stat-value country-army">${r.user_id || "—"}</div>
                </div>
            </div>`;
        }).join('');
    }

    // =====================================================================
    // Утилиты
    // =====================================================================
    function escapeHtml(str) {
        if (!str) return "";
        return str.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    }

    initAdmin();
})();
