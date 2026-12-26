/**
 * Регистрация и вход пользователя — самодостаточный скрипт
 * Показывает alert при каждой ошибке, чтобы было видно, что происходит
 */

(function () {
    var APP_BASE = window.location.origin;

    var msgLogin = document.getElementById("msg-login");
    var msgRegister = document.getElementById("msg-register");
    var msgAdmin = document.getElementById("msg-admin");
    var btnLogin = document.getElementById("btn-login-submit");
    var btnRegister = document.getElementById("btn-register-submit");
    var btnLoginAdmin = document.getElementById("btn-admin-submit");
    var regCountrySelect = document.getElementById("reg-country");

    // Очистка локального состояния сессии (cookie + storage)
    function clearLocalSession() {
        document.cookie = "session_token=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/";
        try {
            sessionStorage.clear();
            Object.keys(localStorage).forEach(function (k) {
                if (/session|token|auth|user/i.test(k)) localStorage.removeItem(k);
            });
        } catch (e) {}
    }

    // Показать экран входа (или редирект на страницу входа)
    function showLoginScreen(message) {
        clearLocalSession();
        var loginModal = document.getElementById("modal-login");
        if (loginModal) {
            document.querySelectorAll(".modal-overlay").forEach(function (el) { el.classList.remove("active"); });
            loginModal.classList.add("active");
            var msg = document.getElementById("msg-login");
            if (msg) {
                msg.textContent = message || "Сессия истекла. Войдите снова.";
                msg.className = "msg error";
            }
            return;
        }
        if (document.getElementById("msg-login")) {
            var msgEl = document.getElementById("msg-login");
            msgEl.textContent = message || "Сессия истекла. Войдите снова.";
            msgEl.className = "msg error";
            return;
        }
        if (window.location.pathname !== "/" && window.location.pathname !== "/index.html") {
            window.location.href = "/?expired=1";
        }
    }
    window.__warlordShowLogin = showLoginScreen;

    // Глобальный перехват 401: очистить сессию и показать вход
    if (!window.__warlordAuthFetchPatched) {
        window.__warlordAuthFetchPatched = true;
        var nativeFetch = window.fetch.bind(window);
        window.fetch = function (input, init) {
            return nativeFetch(input, init).then(function (resp) {
                var url = typeof input === "string" ? input : (input && input.url) || "";
                var exempt = /\/api\/(login|register|admin\/login|auth\/admin)(\?|$)/.test(url);
                if (resp.status === 401 && !exempt) {
                    showLoginScreen();
                }
                return resp;
            });
        };
    }

    if (!msgLogin || !msgRegister) {
        console.log("auth.js: не на странице входа");
        return;
    }

    function escapeHtml(str) {
        return String(str).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    }

    function showMsg(el, text, type) {
        if (!el) return;
        el.textContent = text;
        el.className = "msg " + (type || "error");
    }

    function setTokenCookie(token, days) {
        if (days === void 0) { days = 1; }
        var d = new Date();
        d.setTime(d.getTime() + days * 24 * 60 * 60 * 1000);
        document.cookie = "session_token=" + token + "; expires=" + d.toUTCString() + "; path=/; SameSite=Strict";
    }

    function apiPost(path, body) {
        return fetch(APP_BASE + path, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            credentials: "include",
            body: JSON.stringify(body),
        });
    }

    // Вход игрока (Telegram ID + пароль)
    if (btnLogin) {
        btnLogin.addEventListener("click", function (e) {
            e.preventDefault();
            showMsg(msgLogin, "");
            var tgId = document.getElementById("login-tg-id").value.trim();
            var password = document.getElementById("login-password").value.trim();
            if (!tgId || !password) {
                showMsg(msgLogin, "Заполните все поля");
                return;
            }
            btnLogin.disabled = true;
            btnLogin.textContent = "Вход...";
            apiPost("/api/login", { login: tgId, password: password })
                .then(function (response) {
                    if (!response.ok) {
                        return response.json().then(function (err) { throw new Error(err.detail || "Ошибка входа"); });
                    }
                    return response.json();
                })
                .then(function (data) {
                    setTokenCookie(data.token);
                    window.location.href = "/dashboard.html";
                })
                .catch(function (err) {
                    console.error("Ошибка входа:", err);
                    showMsg(msgLogin, err.message || "Ошибка сети");
                    alert("Ошибка входа: " + (err.message || "неизвестная ошибка"));
                })
                .finally(function () {
                    btnLogin.disabled = false;
                    btnLogin.textContent = "Войти";
                });
        });
    }

    // Вход админа (только пароль)
    if (btnLoginAdmin) {
        btnLoginAdmin.addEventListener("click", function (e) {
            e.preventDefault();
            showMsg(msgAdmin, "");
            var password = document.getElementById("admin-password").value.trim();
            if (!password) {
                showMsg(msgAdmin, "Введите пароль");
                return;
            }
            btnLoginAdmin.disabled = true;
            btnLoginAdmin.textContent = "Вход...";
            apiPost("/api/admin/login", { password: password })
                .then(function (response) {
                    if (!response.ok) {
                        return response.json().then(function (err) { throw new Error(err.detail || "Неверный пароль"); });
                    }
                    return response.json();
                })
                .then(function (data) {
                    setTokenCookie(data.token);
                    window.location.href = "/admin.html";
                })
                .catch(function (err) {
                    console.error("Ошибка входа админа:", err);
                    showMsg(msgAdmin, err.message || "Ошибка сети");
                    alert("Ошибка входа админа: " + (err.message || "неизвестная ошибка"));
                })
                .finally(function () {
                    btnLoginAdmin.disabled = false;
                    btnLoginAdmin.textContent = "Войти в админ-панель";
                });
        });
    }

    // Регистрация
    if (btnRegister) {
        btnRegister.addEventListener("click", function (e) {
            e.preventDefault();
            showMsg(msgRegister, "");
            var tgId = document.getElementById("reg-tg-id").value.trim();
            var tgUser = document.getElementById("reg-tg-username").value.trim();
            var password = document.getElementById("reg-password").value.trim();
            var passwordConfirm = document.getElementById("reg-password-confirm").value.trim();
            var countryName = document.getElementById("reg-country").value;
            if (!tgId || !password || !countryName) {
                showMsg(msgRegister, "Заполните все поля");
                return;
            }
            if (password !== passwordConfirm) {
                showMsg(msgRegister, "Пароли не совпадают");
                return;
            }
            if (password.length < 6) {
                showMsg(msgRegister, "Пароль должен быть минимум 6 символов");
                return;
            }
            btnRegister.disabled = true;
            btnRegister.textContent = "Отправка...";
            apiPost("/api/register", {
                login: tgId,
                telegram_username: tgUser,
                password: password,
                country_name: countryName,
            })
                .then(function (resp) {
                    if (!resp.ok) {
                        return resp.json().then(function (err) { throw new Error(err.detail || "Ошибка регистрации"); });
                    }
                    return resp.json();
                })
                .then(function () {
                    showMsg(msgRegister, "Заявка отправлена. Ожидайте подтверждения админа.", "success");
                    document.getElementById("reg-form").reset();
                })
                .catch(function (err) {
                    console.error("Ошибка регистрации:", err);
                    showMsg(msgRegister, err.message || "Ошибка сети");
                    alert("Ошибка регистрации: " + (err.message || "неизвестная ошибка"));
                })
                .finally(function () {
                    btnRegister.disabled = false;
                    btnRegister.textContent = "Отправить заявку";
                });
        });
    }

    // Переключение вкладок
    var tabLogin = document.getElementById("tab-login");
    var tabAdmin = document.getElementById("tab-admin");
    var tabRegister = document.getElementById("tab-register");
    var panelLogin = document.getElementById("panel-login");
    var panelAdmin = document.getElementById("panel-admin");
    var panelRegister = document.getElementById("panel-register");

    if (tabLogin && tabAdmin && tabRegister) {
        tabLogin.addEventListener("click", function () {
            panelLogin.classList.remove("hidden");
            panelAdmin.classList.add("hidden");
            panelRegister.classList.add("hidden");
            tabLogin.classList.add("active");
            tabAdmin.classList.remove("active");
            tabRegister.classList.remove("active");
        });
        tabAdmin.addEventListener("click", function () {
            panelLogin.classList.add("hidden");
            panelAdmin.classList.remove("hidden");
            panelRegister.classList.add("hidden");
            tabLogin.classList.remove("active");
            tabAdmin.classList.add("active");
            tabRegister.classList.remove("active");
        });
        tabRegister.addEventListener("click", function () {
            panelLogin.classList.add("hidden");
            panelAdmin.classList.add("hidden");
            panelRegister.classList.remove("hidden");
            tabLogin.classList.remove("active");
            tabAdmin.classList.remove("active");
            tabRegister.classList.add("active");
        });
    }

    // Загрузка стран
    fetch(APP_BASE + "/api/countries")
        .then(function (r) { return r.json(); })
        .then(function (data) {
            var countries = data.countries || [];
            if (regCountrySelect) {
                regCountrySelect.innerHTML = countries
                    .map(function (c) { return "<option value=\"" + escapeHtml(c.name) + "\">" + escapeHtml(c.name) + "</option>"; })
                    .join("");
            }
        })
        .catch(function (e) { console.error("Не удалось загрузить страны:", e); });

    console.log("auth.js загружен, APP_BASE=" + APP_BASE);
})();