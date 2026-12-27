console.log("Файл инициализирован");

window.onerror = function(msg, url, line) {
    var text = tr("js_error_alert", {v: msg}) + " (" + line + ")";
    if (window.WarlordUI && WarlordUI.toast) { WarlordUI.toast(text, "error"); }
    else { console.error(text); }
    return true;
};

window.APP_BASE = window.location.origin;
function tr(key, params) {
    return window.WarlordUI ? window.WarlordUI.t(key, params) : key;
}

// Глобальная обработка истёкшей сессии (401): очистить состояние и вернуть на вход
window.__warlordHandle401 = window.__warlordHandle401 || function () {
    document.cookie = "session_token=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/";
    try {
        sessionStorage.clear();
        Object.keys(localStorage).forEach(function (k) {
            if (/session|token|auth|user/i.test(k)) localStorage.removeItem(k);
        });
    } catch (e) {}
    var path = window.location.pathname;
    if (path === "/" || path === "/index.html") {
        document.querySelectorAll('.modal-overlay').forEach(function (el) { el.classList.remove('active'); });
        var modal = document.getElementById('modal-login');
        if (modal) modal.classList.add('active');
        var msg = document.getElementById('msg-login');
        if (msg) {
            msg.textContent = tr("session_expired");
            msg.className = "msg error";
        }
        return;
    }
    window.location.replace("/?expired=1");
};

if (!window.__warlordFetchPatched) {
    window.__warlordFetchPatched = true;
    var __warlordNativeFetch = window.fetch.bind(window);
    window.fetch = function (input, init) {
        return __warlordNativeFetch(input, init).then(function (resp) {
            var url = typeof input === "string" ? input : (input && input.url) || "";
            var exempt = /\/api\/(login|register|admin\/login|auth\/admin)(\?|$)/.test(url);
            if (resp.status === 401 && !exempt) {
                if (window.__warlordHandle401) window.__warlordHandle401();
            }
            return resp;
        });
    };
}

function closeAllModals() {
    document.querySelectorAll('.modal-overlay').forEach(function(el) {
        el.classList.remove('active');
    });
}

// Кнопка Входа
var btnLogin = document.getElementById('btn-main-login');
if (btnLogin) {
    btnLogin.addEventListener('click', function() {
        var modal = document.getElementById('modal-login');
        if (modal) modal.classList.add('active');
    }) ;
} else {
    console.error("Кнопка btn-main-login не найдена");
}

// Отправка логина
var btnLoginSubmit = document.getElementById('btn-login-submit');
if (btnLoginSubmit) {
    btnLoginSubmit.addEventListener('click', function(e) {
        e.preventDefault();
        var tgId = document.getElementById('login-login').value.trim();
        var password = document.getElementById('login-password').value.trim();
        var msg = document.getElementById('msg-login');
        if (!msg) return;
        msg.textContent = '';
        if (!tgId || !password) {
            showMsg('msg-login', tr('fill_fields'));
            return;
        }
        btnLoginSubmit.disabled = true;
        btnLoginSubmit.textContent = tr('btn_logging_in');
        fetch(window.APP_BASE + '/api/login', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            credentials: 'include',
            body: JSON.stringify({ login: tgId, password: password })
        })
        .then(function(response) {
            if (!response.ok) {
                return response.json().then(function(err) { throw new Error(err.detail || tr('error_login')); });
            }
            return response.json();
        })
        .then(function(data) {
            var d = new Date();
            d.setTime(d.getTime() + 24 * 60 * 60 * 1000);
            document.cookie = "session_token=" + data.token + "; expires=" + d.toUTCString() + "; path=/; SameSite=Lax";
            closeAllModals();
            window.location.href = '/dashboard.html';
        })
        .catch(function(err) {
            console.error('Ошибка входа:', err);
            showMsg('msg-login', err.message || tr('network_error'));
        })
        .finally(function() {
            btnLoginSubmit.disabled = false;
            btnLoginSubmit.textContent = tr('login_submit');
        });
    });
} else {
    console.error("Кнопка btn-login-submit не найдена");
}

// Кнопка Регистрации
var btnRegister = document.getElementById('btn-main-register');
if (btnRegister) {
    btnRegister.addEventListener('click', function() {
        var modal = document.getElementById('modal-register');
        if (modal) modal.classList.add('active');
    });
} else {
    console.error("Кнопка btn-main-register не найдена");
}

// Отправка регистрации
var btnRegisterSubmit = document.getElementById('btn-register-submit');
if (btnRegisterSubmit) {
    btnRegisterSubmit.addEventListener('click', function(e) {
        e.preventDefault();
        var tgId = document.getElementById('reg-login').value.trim();
        var password = document.getElementById('reg-password').value.trim();
        var passwordConfirm = document.getElementById('reg-password-confirm').value.trim();
        var countryName = document.getElementById('reg-country').value;
        var entityTypeEl = document.getElementById('reg-entity-type');
        var entityType = entityTypeEl ? entityTypeEl.value : 'country';
        var captchaInput = document.getElementById('reg-captcha-input');
        var msg = document.getElementById('msg-register');
        if (!msg) return;
        msg.textContent = '';
        if (!tgId || !password || !countryName) {
            showMsg('msg-register', tr('fill_fields'));
            return;
        }
        if (password !== passwordConfirm) {
            showMsg('msg-register', tr('passwords_mismatch'));
            return;
        }
        if (password.length < 6) {
            showMsg('msg-register', tr('password_min_error'));
            return;
        }
        if (!valCaptcha('register')) {
            showMsg('msg-register', tr('invalid_captcha'));
            genCaptcha('register');
            return;
        }
        var captcha = window.CAPTCHA_DATA['register'] || {};
        btnRegisterSubmit.disabled = true;
        btnRegisterSubmit.textContent = tr('btn_registering');
        fetch(window.APP_BASE + '/api/register', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            credentials: 'include',
            body: JSON.stringify({
                login: tgId,
                password: password,
                entity_type: entityType,
                country_name: countryName,
                captcha_a: captcha.a,
                captcha_b: captcha.b,
                captcha_answer: parseInt(captchaInput.value, 10)
            })
        })
        .then(function(response) {
            if (!response.ok) {
                return response.json().then(function(err) { throw new Error(err.detail || tr('register_error')); });
            }
            return response.json();
        })
        .then(function() {
            showMsg('msg-register', tr('register_sent'), 'success');
        })
        .catch(function(err) {
            console.error('Ошибка регистрации:', err);
            showMsg('msg-register', err.message || tr('network_error'));
            genCaptcha('register');
        })
        .finally(function() {
            btnRegisterSubmit.disabled = false;
            btnRegisterSubmit.textContent = tr('register_submit');
        });
    });
} else {
    console.error("Кнопка btn-register-submit не найдена");
}

// Кнопка Входа админа
var btnAdmin = document.getElementById('btn-main-admin');
if (btnAdmin) {
    btnAdmin.addEventListener('click', function() {
        var modal = document.getElementById('modal-admin');
        if (modal) modal.classList.add('active');
    });
} else {
    console.error("Кнопка btn-main-admin не найдена");
}

// Отправка входа админа
var btnAdminSubmit = document.getElementById('btn-admin-submit');
if (btnAdminSubmit) {
    btnAdminSubmit.addEventListener('click', function(e) {
        e.preventDefault();
        var password = document.getElementById('admin-password').value.trim();
        var msg = document.getElementById('msg-admin');
        if (!msg) return;
        msg.textContent = '';
        if (!password) {
            showMsg('msg-admin', tr('enter_password'));
            return;
        }
        btnAdminSubmit.disabled = true;
        btnAdminSubmit.textContent = tr('btn_logging_in');
        fetch(window.APP_BASE + '/api/admin/login', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            credentials: 'include',
            body: JSON.stringify({ password: password })
        })
        .then(function(response) {
            if (!response.ok) {
                return response.json().then(function(err) { throw new Error(err.detail || tr('wrong_password')); });
            }
            return response.json();
        })
        .then(function(data) {
            var d = new Date();
            d.setTime(d.getTime() + 24 * 60 * 60 * 1000);
            document.cookie = "session_token=" + data.token + "; expires=" + d.toUTCString() + "; path=/; SameSite=Lax";
            closeAllModals();
            window.location.href = '/admin.html';
        })
        .catch(function(err) {
            console.error('Ошибка входа админа:', err);
            showMsg('msg-admin', err.message || tr('network_error'));
        })
        .finally(function() {
            btnAdminSubmit.disabled = false;
            btnAdminSubmit.textContent = tr('admin_submit');
        });
    });
} else {
    console.error("Кнопка btn-admin-submit не найдена");
}

// Заполнить список стран/группировок в форме регистрации
(function loadRegisterEntities() {
    var select = document.getElementById('reg-country');
    if (!select) return;
    var typeSelect = document.getElementById('reg-entity-type');
    var label = document.getElementById('reg-entity-label');
    var entities = { country: [], faction: [] };

    function fillSelect() {
        var type = typeSelect ? typeSelect.value : 'country';
        var list = entities[type] || [];
        select.innerHTML = '';
        list.forEach(function(item) {
            var opt = document.createElement('option');
            opt.value = item.name;
            opt.textContent = item.name;
            select.add(opt);
        });
        if (list.length === 0) {
            var opt = document.createElement('option');
            opt.value = '';
            opt.textContent = type === 'faction' ? tr('reg_entities_none_faction') : tr('reg_entities_none_country');
            opt.disabled = true;
            opt.selected = true;
            select.add(opt);
        }
        if (label) label.textContent = type === 'faction' ? tr('bind_faction') : tr('bind_country');
    }

    Promise.all([
        fetch(window.APP_BASE + '/api/countries', { credentials: 'include' })
            .then(function(r) { return r.ok ? r.json() : {}; })
            .then(function(data) { entities.country = (data && data.countries) || []; })
            .catch(function() { entities.country = []; }),
        fetch(window.APP_BASE + '/api/factions', { credentials: 'include' })
            .then(function(r) { return r.ok ? r.json() : {}; })
            .then(function(data) { entities.faction = (data && data.factions) || []; })
            .catch(function() { entities.faction = []; })
    ]).then(function() {
        fillSelect();
        if (typeSelect) typeSelect.addEventListener('change', fillSelect);
    });
})();

// CAPTCHA helpers: a и b — от 1 до 10, генерируются заново при каждой загрузке страницы
window.CAPTCHA_DATA = window.CAPTCHA_DATA || {};
// Для регистрации id элементов начинаются с "reg-", для остальных — совпадают с type
function captchaPrefix(type) {
    return type === 'register' ? 'reg' : type;
}
function genCaptcha(type) {
    var a = Math.floor(Math.random() * 10) + 1;
    var b = Math.floor(Math.random() * 10) + 1;
    window.CAPTCHA_DATA[type] = { a: a, b: b };
    var prefix = captchaPrefix(type);
    var el = document.getElementById(prefix + '-captcha-q');
    if (el) el.textContent = a + ' + ' + b + ' = ?';
    var el2 = document.getElementById(prefix + '-captcha-input');
    if (el2) el2.value = '';
}
function valCaptcha(type) {
    var inp = document.getElementById(captchaPrefix(type) + '-captcha-input');
    var data = window.CAPTCHA_DATA[type];
    if (!inp || !data) return false;
    var val = parseInt(inp.value, 10);
    return !isNaN(val) && val === data.a + data.b;
}
function refreshCaptcha(type) {
    genCaptcha(type);
}

// Пример генерируется сразу при открытии/обновлении страницы
genCaptcha('register');
genCaptcha('admin');
function showMsg(elId, text, type) {
    var el = document.getElementById(elId);
    if (!el) return;
    el.textContent = text;
    el.className = 'msg ' + (type || 'error');
}
function setBtnLoad(btnId, loading) {
    var btn = document.getElementById(btnId);
    if (!btn) return;
    if (loading) { btn.classList.add('btn-loading'); btn.disabled = true; }
    else { btn.classList.remove('btn-loading'); btn.disabled = false; }
}
