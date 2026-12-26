console.log("Файл инициализирован");

window.onerror = function(msg, url, line) {
    alert("ОШИБКА JS: " + msg + "\nСтрока: " + line);
    return true;
};

window.APP_BASE = window.location.origin;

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
            msg.textContent = "Сессия истекла. Войдите снова.";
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
            showMsg('msg-login', 'Заполните все поля');
            return;
        }
        btnLoginSubmit.disabled = true;
        btnLoginSubmit.textContent = 'Вход...';
        fetch(window.APP_BASE + '/api/login', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            credentials: 'include',
            body: JSON.stringify({ login: tgId, password: password })
        })
        .then(function(response) {
            if (!response.ok) {
                return response.json().then(function(err) { throw new Error(err.detail || 'Ошибка входа'); });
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
            showMsg('msg-login', err.message || 'Ошибка сети');
        })
        .finally(function() {
            btnLoginSubmit.disabled = false;
            btnLoginSubmit.textContent = 'Войти';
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
        var captchaInput = document.getElementById('reg-captcha-input');
        var msg = document.getElementById('msg-register');
        if (!msg) return;
        msg.textContent = '';
        if (!tgId || !password || !countryName) {
            showMsg('msg-register', 'Заполните все поля');
            return;
        }
        if (password !== passwordConfirm) {
            showMsg('msg-register', 'Пароли не совпадают');
            return;
        }
        if (password.length < 6) {
            showMsg('msg-register', 'Пароль минимум 6 символов');
            return;
        }
        if (!valCaptcha('register')) {
            showMsg('msg-register', 'Неверный ответ на пример');
            genCaptcha('register');
            return;
        }
        var captcha = window.CAPTCHA_DATA['register'] || {};
        btnRegisterSubmit.disabled = true;
        btnRegisterSubmit.textContent = 'Регистрация...';
        fetch(window.APP_BASE + '/api/register', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            credentials: 'include',
            body: JSON.stringify({
                login: tgId,
                password: password,
                country_name: countryName,
                captcha_a: captcha.a,
                captcha_b: captcha.b,
                captcha_answer: parseInt(captchaInput.value, 10)
            })
        })
        .then(function(response) {
            if (!response.ok) {
                return response.json().then(function(err) { throw new Error(err.detail || 'Ошибка регистрации'); });
            }
            return response.json();
        })
        .then(function() {
            showMsg('msg-register', 'Заявка отправлена. Ожидайте подтверждения админа.', 'success');
        })
        .catch(function(err) {
            console.error('Ошибка регистрации:', err);
            showMsg('msg-register', err.message || 'Ошибка сети');
            genCaptcha('register');
        })
        .finally(function() {
            btnRegisterSubmit.disabled = false;
            btnRegisterSubmit.textContent = 'Зарегистрироваться';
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
            showMsg('msg-admin', 'Введите пароль');
            return;
        }
        btnAdminSubmit.disabled = true;
        btnAdminSubmit.textContent = 'Вход...';
        fetch(window.APP_BASE + '/api/admin/login', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            credentials: 'include',
            body: JSON.stringify({ password: password })
        })
        .then(function(response) {
            if (!response.ok) {
                return response.json().then(function(err) { throw new Error(err.detail || 'Неверный пароль'); });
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
            showMsg('msg-admin', err.message || 'Ошибка сети');
        })
        .finally(function() {
            btnAdminSubmit.disabled = false;
            btnAdminSubmit.textContent = 'Войти как админа';
        });
    });
} else {
    console.error("Кнопка btn-admin-submit не найдена");
}

// Заполнить список стран в форме регистрации из /api/countries
(function loadRegisterCountries() {
    var select = document.getElementById('reg-country');
    if (!select) return;
    fetch(window.APP_BASE + '/api/countries', { credentials: 'include' })
        .then(function(response) {
            if (!response.ok) return [];
            return response.json();
        })
        .then(function(data) {
            var countries = data && data.countries ? data.countries : [];
            select.innerHTML = '';
            countries.forEach(function(c) {
                var opt = document.createElement('option');
                opt.value = c.name;
                opt.textContent = c.name;
                select.add(opt);
            });
            if (countries.length === 0) {
                var opt = document.createElement('option');
                opt.value = '';
                opt.textContent = 'Нет стран (зарегистрируйте через админа)';
                opt.disabled = true;
                select.add(opt);
            }
        })
        .catch(function(err) {
            console.error('Ошибка загрузки стран для регистрации:', err);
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
