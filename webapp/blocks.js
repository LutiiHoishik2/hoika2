/* blocks.js — блоки 3/9/10: набор группировки, заявки на технику, постройки.
   Самостоятельный модуль: свои fetch-вызовы, модалки и стили. Не ломает основной UI. */
(function () {
  "use strict";
  var APP_BASE = window.location.origin;
  var ME = null;

  function h(html) {
    var t = document.createElement("template");
    t.innerHTML = html.trim();
    return t.content.firstElementChild;
  }
  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }
  async function api(path, method, body) {
    var opts = { method: method || "GET", headers: { "Content-Type": "application/json" }, credentials: "include" };
    if (body) opts.body = JSON.stringify(body);
    var resp = await fetch(APP_BASE + path, opts);
    var data = await resp.json().catch(function () { return {}; });
    if (!resp.ok) {
      var d = data.detail;
      var msg = typeof d === "string" ? d : (d && d.message) || JSON.stringify((d && d.errors) || data) || ("HTTP " + resp.status);
      var err = new Error(msg);
      err.detail = d;
      throw err;
    }
    return data;
  }

  var CSS = "" +
    ".wb-panel{display:flex;flex-wrap:wrap;gap:8px;margin:10px 0 14px;}" +
    ".wb-btn{border:1px solid var(--border,rgba(255,255,255,.12));background:linear-gradient(135deg,rgba(59,130,246,.18),rgba(139,92,246,.14));color:var(--text,#e5e7eb);padding:9px 14px;border-radius:12px;font-weight:600;font-size:13px;cursor:pointer;transition:.15s;}" +
    ".wb-btn:hover{transform:translateY(-1px);border-color:rgba(96,165,250,.6);}" +
    ".wb-btn.wb-green{background:linear-gradient(135deg,rgba(16,185,129,.22),rgba(5,150,105,.14));}" +
    ".wb-btn.wb-amber{background:linear-gradient(135deg,rgba(245,158,11,.22),rgba(217,119,6,.14));}" +
    ".wb-overlay{position:fixed;inset:0;background:rgba(2,6,23,.72);backdrop-filter:blur(4px);z-index:9999;display:flex;align-items:flex-start;justify-content:center;padding:24px 12px;overflow-y:auto;}" +
    ".wb-modal{background:var(--card,#0f172a);border:1px solid var(--border,rgba(255,255,255,.1));border-radius:18px;max-width:860px;width:100%;padding:20px;box-shadow:0 30px 80px rgba(0,0,0,.5);}" +
    ".wb-modal h3{margin:0 0 4px;font-size:18px;}" +
    ".wb-sub{color:var(--muted,#94a3b8);font-size:12.5px;margin:0 0 14px;}" +
    ".wb-close{float:right;background:none;border:none;color:var(--muted,#94a3b8);font-size:22px;cursor:pointer;line-height:1;}" +
    ".wb-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:10px;}" +
    ".wb-card{border:1px solid var(--border,rgba(255,255,255,.1));border-radius:14px;padding:12px;background:rgba(255,255,255,.03);}" +
    ".wb-card h4{margin:0 0 6px;font-size:14px;display:flex;justify-content:space-between;gap:8px;align-items:center;}" +
    ".wb-slot{display:flex;justify-content:space-between;align-items:center;gap:8px;padding:6px 8px;border-radius:9px;font-size:12.5px;background:rgba(255,255,255,.03);margin-top:5px;}" +
    ".wb-slot b{font-variant-numeric:tabular-nums;}" +
    ".wb-slot button{border:none;border-radius:8px;padding:5px 10px;font-weight:700;font-size:12px;cursor:pointer;background:#2563eb;color:#fff;}" +
    ".wb-slot button:disabled{background:#334155;color:#94a3b8;cursor:not-allowed;}" +
    ".wb-slot.wb-full{opacity:.65;}" +
    ".wb-field{margin-bottom:10px;}" +
    ".wb-field label{display:block;font-size:12px;color:var(--muted,#94a3b8);margin-bottom:4px;font-weight:600;}" +
    ".wb-field input,.wb-field select,.wb-field textarea{width:100%;box-sizing:border-box;background:rgba(2,6,23,.5);border:1px solid var(--border,rgba(255,255,255,.12));color:var(--text,#e5e7eb);border-radius:10px;padding:9px 10px;font-size:13px;font-family:inherit;}" +
    ".wb-field textarea{min-height:64px;resize:vertical;}" +
    ".wb-row2{display:grid;grid-template-columns:1fr 1fr;gap:10px;}" +
    ".wb-actions{display:flex;gap:10px;justify-content:flex-end;margin-top:14px;flex-wrap:wrap;}" +
    ".wb-primary{background:#2563eb;color:#fff;border:none;border-radius:11px;padding:10px 18px;font-weight:700;cursor:pointer;}" +
    ".wb-ghost{background:transparent;color:var(--text,#e5e7eb);border:1px solid var(--border,rgba(255,255,255,.18));border-radius:11px;padding:10px 16px;font-weight:600;cursor:pointer;}" +
    ".wb-msg{border-radius:10px;padding:9px 12px;font-size:12.5px;margin:8px 0;display:none;white-space:pre-wrap;}" +
    ".wb-msg.err{display:block;background:rgba(239,68,68,.15);border:1px solid rgba(239,68,68,.4);color:#fecaca;}" +
    ".wb-msg.ok{display:block;background:rgba(16,185,129,.15);border:1px solid rgba(16,185,129,.4);color:#a7f3d0;}" +
    ".wb-tag{font-size:10.5px;font-weight:800;padding:2px 7px;border-radius:999px;text-transform:uppercase;letter-spacing:.03em;}" +
    ".wb-tag.pending{background:rgba(245,158,11,.2);color:#fcd34d;}" +
    ".wb-tag.approved{background:rgba(16,185,129,.2);color:#6ee7b7;}" +
    ".wb-tag.rejected,.wb-tag.banned{background:rgba(239,68,68,.2);color:#fca5a5;}" +
    ".wb-tag.rework,.wb-tag.info_requested{background:rgba(59,130,246,.2);color:#93c5fd;}" +
    ".wb-req{border:1px solid var(--border,rgba(255,255,255,.1));border-radius:12px;padding:10px 12px;margin-top:8px;font-size:12.5px;}" +
    ".wb-req .top{display:flex;justify-content:space-between;gap:8px;align-items:center;}" +
    ".wb-muted{color:var(--muted,#94a3b8);font-size:11.5px;}" +
    ".wb-recruit{display:flex;gap:10px;flex-wrap:wrap;}" +
    ".wb-recruit .wb-card{flex:1 1 240px;}" +
    "@media(max-width:640px){.wb-row2{grid-template-columns:1fr;}.wb-modal{padding:15px;}}" +
    "";

  function injectCss() {
    if (document.getElementById("wb-blocks-css")) return;
    var st = document.createElement("style");
    st.id = "wb-blocks-css";
    st.textContent = CSS;
    document.head.appendChild(st);
  }

  function closeModal(overlay) { if (overlay && overlay.remove) overlay.remove(); }
  function openModal(title, sub, bodyNode) {
    injectCss();
    var ov = h('<div class="wb-overlay"></div>');
    var modal = h('<div class="wb-modal"></div>');
    var close = h('<button class="wb-close" aria-label="Закрыть">×</button>');
    close.onclick = function () { closeModal(ov); };
    modal.appendChild(close);
    modal.appendChild(h("<h3>" + esc(title) + "</h3>"));
    if (sub) modal.appendChild(h('<p class="wb-sub">' + sub + "</p>"));
    modal.appendChild(bodyNode);
    ov.appendChild(modal);
    ov.addEventListener("click", function (e) { if (e.target === ov) closeModal(ov); });
    document.body.appendChild(ov);
    return ov;
  }
  function msgBox() { return h('<div class="wb-msg"></div>'); }
  function showMsg(box, text, ok) {
    box.className = "wb-msg " + (ok ? "ok" : "err");
    box.textContent = text;
  }

  // --------------------------------------------------------------- Buildings
  async function openBuildings() {
    var body = h("<div><div class='wb-muted'>Загрузка населённых пунктов и лимитов…</div></div>");
    var ov = openModal("🏗 Построить / купить", "Объект → населённый пункт. Деньги списываются сразу, стройка идёт по таймеру.", body);
    var data;
    try { data = await api("/api/buildings/catalog", "GET"); }
    catch (e) { body.innerHTML = ""; var b = msgBox(); showMsg(b, e.message, false); body.appendChild(b); return; }
    body.innerHTML = "";
    var box = msgBox(); body.appendChild(box);
    var settlements = data.settlements || [];
    if (!settlements.length) { body.appendChild(h("<div class='wb-muted'>Нет населённых пунктов страны.</div>")); return; }

    var grid = h('<div class="wb-grid"></div>');
    settlements.forEach(function (s) {
      var card = h('<div class="wb-card"></div>');
      card.appendChild(h("<h4><span>" + esc(s.name) + " <span class='wb-muted'>(" + esc(s.type_label) + ")</span></span>" +
        (s.waterfront ? "<span class='wb-tag approved'>у воды</span>" : "") + "</h4>"));
      (s.slots || []).forEach(function (sl) {
        var row = h('<div class="wb-slot' + (sl.available ? "" : " wb-full") + '"></div>');
        var info = h("<span>" + esc(sl.name) + " <b>" + sl.used + "/" + sl.limit + "</b>" +
          (sl.building ? " <span class='wb-muted'>(строится " + sl.building + ")</span>" : "") + "</span>");
        var btn = h("<button>" + (sl.available ? "Купить · " + sl.price.toLocaleString() + " ₽" : (sl.limit === 0 ? "Нельзя" : "Нет слотов")) + "</button>");
        btn.disabled = !sl.available;
        btn.title = sl.effect || "";
        btn.onclick = async function () {
          if (!confirm("Купить «" + sl.name + "» в «" + s.name + "» за " + sl.price + " ВР?\n" + (sl.effect || ""))) return;
          btn.disabled = true;
          try {
            var res = await api("/api/buildings/buy", "POST", { settlement: s.name, building_type: sl.building_type });
            showMsg(box, "✅ " + res.message + (res.ends_at ? " Завершение: " + new Date(res.ends_at).toLocaleString() : ""), true);
            setTimeout(function () { closeModal(ov); openBuildings(); }, 900);
          } catch (e) { showMsg(box, "❌ " + e.message, false); btn.disabled = false; }
        };
        row.appendChild(info); row.appendChild(btn);
        card.appendChild(row);
      });
      grid.appendChild(card);
    });
    body.appendChild(grid);
    body.appendChild(settlementSection(data, box, ov));
    body.appendChild(h('<p class="wb-muted">Лимиты — черновые (draft=true), утверждаются владельцем проекта. Порт/верфь — только у воды. Одновременно строится не более 3 зданий и не более 2 НП/дорог.</p>'));
  }

  function settlementSection(data, box, ov) {
    var sec = h('<div style="margin-top:16px;"></div>');
    sec.appendChild(h('<h4 style="margin:0 0 6px;">🏘 Новые населённые пункты и трассы</h4>'));
    var cat = data.settlement_catalog || {};
    var building = (data.settlement_construction || []).concat(data.road_construction || []);
    if (building.length) {
      var list = h('<div class="wb-grid" style="margin-bottom:10px;"></div>');
      building.forEach(function (b) {
        var c = h('<div class="wb-card"></div>');
        var until = b.ends_at ? new Date(b.ends_at).toLocaleString() : "—";
        c.appendChild(h("<strong>" + esc(b.name) + "</strong>"));
        c.appendChild(h('<div class="wb-muted">Строится до ' + esc(until) + "</div>"));
        list.appendChild(c);
      });
      sec.appendChild(list);
    }
    var row = h('<div class="wb-row2"></div>');
    var typeF = h('<div class="wb-field"><label>Тип</label><select data-stl-kind></select></div>');
    var nameF = h('<div class="wb-field"><label>Название (для трассы можно не указывать)</label><input data-stl-name placeholder="Например: Новоград"></div>');
    row.appendChild(typeF); row.appendChild(nameF);
    sec.appendChild(row);
    var kindSel = typeF.querySelector("select");
    Object.keys(cat).forEach(function (k) {
      var c = cat[k];
      var opt = h("<option value='" + k + "'>" + esc(c.name) + " · " + c.price.toLocaleString() + " ₽ · " + c.hours + " ч" + (c.capacity ? " · до " + c.capacity + " жит." : "") + "</option>");
      kindSel.appendChild(opt);
    });
    var btn = h('<button class="wb-primary">🏗 Основать / построить</button>');
    btn.style.marginTop = "4px";
    btn.onclick = async function () {
      var kind = kindSel.value;
      var name = nameF.querySelector("input").value.trim();
      if (kind !== "road" && name.length < 2) { showMsg(box, "Введите название населённого пункта.", false); return; }
      btn.disabled = true;
      try {
        var res = await api("/api/settlements/build", "POST", { kind: kind, name: name });
        showMsg(box, "✅ " + res.message, true);
        setTimeout(function () { closeModal(ov); openBuildings(); }, 900);
      } catch (e) { showMsg(box, "❌ " + e.message, false); btn.disabled = false; }
    };
    sec.appendChild(btn);
    return sec;
  }

  // ------------------------------------------------- Faction base buildings
  async function openFactionBuildings() {
    var body = h("<div><div class='wb-muted'>Загрузка объектов базы…</div></div>");
    var ov = openModal("🏗 Военные объекты базы", "Группировкам доступны только военные объекты; постройки привязаны к текстовому полю «База».", body);
    var data;
    try { data = await api("/api/faction/buildings", "GET"); }
    catch (e) {
      body.innerHTML = "";
      var b0 = msgBox(); showMsg(b0, e.message, false); body.appendChild(b0); return;
    }
    body.innerHTML = "";
    var box = msgBox(); body.appendChild(box);
    body.appendChild(h('<p class="wb-muted">📍 База: <b>' + esc(data.base_name || "—") + "</b> · бюджет: <b>" +
      Number((data.faction && data.faction.budget) || 0).toLocaleString() + " ₽</b></p>"));

    var owned = data.buildings || [];
    if (owned.length) {
      var list = h('<div class="wb-grid" style="margin-bottom:12px;"></div>');
      owned.slice(-12).reverse().forEach(function (b) {
        var card = h('<div class="wb-card"></div>');
        var label = (data.catalog[b.building_type] && data.catalog[b.building_type].name) || b.building_type;
        card.appendChild(h("<h4>" + esc(label) + " <span class='wb-tag " + (b.status === "built" ? "approved" : "pending") + "'>" +
          (b.status === "built" ? "Построен" : "Строится") + "</span></h4>"));
        if (b.status === "building" && b.ends_at) {
          card.appendChild(h('<div class="wb-muted">Готовность: ' + esc(new Date(b.ends_at).toLocaleString()) + "</div>"));
        }
        list.appendChild(card);
      });
      body.appendChild(list);
    }

    var grid = h('<div class="wb-grid"></div>');
    Object.keys(data.catalog || {}).forEach(function (key) {
      var c = data.catalog[key];
      var card = h('<div class="wb-card"></div>');
      card.appendChild(h("<h4>" + esc(c.name) + "</h4>"));
      card.appendChild(h('<p class="wb-muted">' + esc(c.effect || "") + "</p>"));
      var row = h('<div class="wb-slot"></div>');
      row.appendChild(h("<span><b>" + Number(c.price).toLocaleString() + " ₽</b> · " + c.hours + " ч</span>"));
      var btn = h("<button>Купить</button>");
      btn.onclick = async function () {
        if (!confirm("Купить «" + c.name + "» для базы за " + c.price + " ВР?")) return;
        btn.disabled = true;
        try {
          var res = await api("/api/faction/buildings/buy", "POST", { building_type: key });
          showMsg(box, "✅ " + res.message, true);
          setTimeout(function () { closeModal(ov); openFactionBuildings(); }, 900);
        } catch (e) { showMsg(box, "❌ " + e.message, false); btn.disabled = false; }
      };
      row.appendChild(btn);
      card.appendChild(row);
      grid.appendChild(card);
    });
    body.appendChild(grid);
    body.appendChild(h('<p class="wb-muted">Одновременно строится не более 3 объектов. Объекты появятся в карточке группировки после завершения таймера.</p>'));
  }

  // --------------------------------------------------------------- Recruit
  async function openRecruit() {
    var body = h("<div><div class='wb-muted'>Загрузка вариантов набора…</div></div>");
    var ov = openModal("📣 Набор в группировку", "Без населения: листовки/агитация +1, призыв/добровольцы +2. Каждый тип — раз в 24 ч, всего не более +3 в сутки.", body);
    var data;
    try { data = await api("/api/faction/recruit/options", "GET"); }
    catch (e) {
      body.innerHTML = ""; var b = msgBox(); showMsg(b, e.message + " (доступно только привязанной группировке)", false); body.appendChild(b); return;
    }
    body.innerHTML = "";
    var box = msgBox(); body.appendChild(box);
    var wrap = h('<div class="wb-recruit"></div>');
    (data.options || []).forEach(function (o) {
      var card = h('<div class="wb-card"></div>');
      card.appendChild(h("<h4>" + esc(o.label) + " <span class='wb-tag " + (o.available ? "approved" : "pending") + "'>+" + o.delta + "</span></h4>"));
      card.appendChild(h('<p class="wb-muted">' + (o.available ? "Доступно" : esc(o.reason || "Недоступно")) + "</p>"));
      var btn = h('<button class="wb-primary" ' + (o.available ? "" : "disabled") + ">" + (o.available ? "Набрать" : "Кулдаун") + "</button>");
      btn.onclick = async function () {
        btn.disabled = true;
        try {
          var res = await api("/api/faction/recruit", "POST", { recruit_type: o.type });
          showMsg(box, "✅ " + res.message, true);
          setTimeout(function () { closeModal(ov); openRecruit(); }, 800);
        } catch (e) { showMsg(box, "❌ " + e.message, false); btn.disabled = false; }
      };
      card.appendChild(btn);
      wrap.appendChild(card);
    });
    body.appendChild(wrap);
  }

  // --------------------------------------------------------------- Weapon request
  var FIELD_SETS = {
    vehicle: [
      ["title", "Название", "text", true],
      ["speed_forward", "Скорость вперёд, км/ч", "text", true],
      ["speed_backward", "Скорость назад, км/ч", "text", true],
      ["passability", "Проходимость", "text", true],
      ["armament_type", "Вооружение: тип", "text", true],
      ["armament_caliber", "Вооружение: калибр, мм", "text", true],
      ["armor_type", "Броня: тип", "text", true],
      ["armor_mm", "Броня: мм", "text", true],
      ["features", "Особенности (плавает, десантируется и т.п.)", "textarea", true],
      ["real_analog", "Реальный аналог", "text", true],
      ["free_text", "Дополнительно (свободный текст)", "textarea", false]
    ],
    weapon: [
      ["title", "Название", "text", true],
      ["weapon_type", "Тип (ракета/ОМ/хим/био/АХОВ и т.п.)", "text", true],
      ["speed", "Скорость", "text", true],
      ["range", "Дальность (например: 3 квадрата / 300 км)", "text", true],
      ["range_squares", "Дальность в квадратах (для ракет)", "number", false],
      ["warhead", "Боевая начинка", "text", true],
      ["warhead_kg", "БЧ, кг (для ракет)", "number", false],
      ["missile_class", "Класс ракеты (small/medium/high/vh)", "text", false],
      ["launch_type", "Тип запуска (шахта/самоходка)", "text", true],
      ["features", "Особенности", "textarea", true],
      ["real_analog", "Реальный аналог", "text", true],
      ["substance", "Для ОМ/хим/био/АХОВ: что за вещество/начинка", "textarea", false],
      ["contact_effect", "Что происходит при контакте (игровое описание)", "textarea", false]
    ],
    firearm: [
      ["title", "Название", "text", true],
      ["caliber", "Калибр, мм", "text", true],
      ["range", "Дальность, м", "text", true],
      ["real_analog", "Реальный аналог", "text", true],
      ["features", "Особенности", "textarea", true]
    ]
  };

  async function loadTechOptions() {
    try {
      var tree = await api("/api/research/tree", "GET");
      var opts = [];
      (tree.branches || []).forEach(function (b) {
        (b.nodes || []).forEach(function (n) {
          if (n.secret && !(ME && (ME.role === "supreme_admin" || ME.role === "war_curator"))) return;
          opts.push({ id: n.id, name: n.name });
        });
      });
      return opts;
    } catch (e) { return []; }
  }

  function weaponForm(prefill, onSubmit) {
    var type = (prefill && prefill.request_type) || "vehicle";
    var fields = (prefill && prefill.fields) || {};
    var wrap = h("<div></div>");
    var row = h('<div class="wb-row2"></div>');
    var typeF = h('<div class="wb-field"><label>Тип заявки</label><select>' +
      '<option value="vehicle">Техника</option><option value="weapon">Вооружение (ракеты/ОМ/хим/био)</option>' +
      '<option value="firearm">Автоматы/пистолеты</option></select></div>');
    typeF.querySelector("select").value = type;
    var techF = h('<div class="wb-field"><label>Привязка к исследованию (tech_id)</label>' +
      '<input list="wb-tech-list" data-tech-id placeholder="Начните вводить название или tech_id">' +
      '<datalist id="wb-tech-list"></datalist></div>');
    row.appendChild(typeF); row.appendChild(techF);
    wrap.appendChild(row);
    var fieldsWrap = h("<div></div>");
    wrap.appendChild(fieldsWrap);
    var box = msgBox(); wrap.appendChild(box);
    var actions = h('<div class="wb-actions"></div>');
    var cancel = h('<button class="wb-ghost">Отмена</button>');
    var submit = h('<button class="wb-primary">' + (prefill && prefill.id ? "Отправить доработку" : "Подать заявку") + "</button>");
    actions.appendChild(cancel); actions.appendChild(submit);
    wrap.appendChild(actions);

    function renderFields(t) {
      fieldsWrap.innerHTML = "";
      (FIELD_SETS[t] || []).forEach(function (f) {
        var key = f[0], label = f[1], kind = f[2], required = f[3];
        var val = fields[key] != null ? fields[key] : "";
        var el = h('<div class="wb-field"><label>' + esc(label) + (required ? " *" : "") + "</label>" +
          (kind === "textarea"
            ? '<textarea data-k="' + key + '">' + esc(val) + "</textarea>"
            : '<input data-k="' + key + '" type="' + kind + '" value="' + esc(val) + '">') +
          "</div>");
        fieldsWrap.appendChild(el);
      });
    }
    renderFields(type);
    typeF.querySelector("select").onchange = function () { type = this.value; fields = {}; renderFields(type); };

    var techInput = techF.querySelector("[data-tech-id]");
    loadTechOptions().then(function (opts) {
      var dl = techF.querySelector("datalist");
      dl.innerHTML = opts.map(function (o) {
        return '<option value="' + esc(o.id) + '">' + esc(o.name) + "</option>";
      }).join("");
    });
    if (prefill && prefill.tech_id) techInput.value = prefill.tech_id;

    function collect() {
      var out = {};
      fieldsWrap.querySelectorAll("[data-k]").forEach(function (el) { out[el.getAttribute("data-k")] = el.value.trim(); });
      return out;
    }
    submit.onclick = async function () {
      var f = collect();
      var techId = (techInput.value || "").trim();
      if (!techId) return showMsg(box, "Укажите исследование (tech_id или выберите из списка).", false);
      var missing = (FIELD_SETS[type] || []).filter(function (x) { return x[3] && !String(f[x[0]] || "").trim(); }).map(function (x) { return x[1]; });
      if (missing.length) return showMsg(box, "Заполните обязательные поля: " + missing.join("; "), false);
      submit.disabled = true;
      try {
        await onSubmit({ request_type: type, tech_id: techId, fields: f, title: f.title });
      } catch (e) { showMsg(box, "❌ " + e.message, false); submit.disabled = false; }
    };
    cancel.onclick = function () { var ov = wrap.closest(".wb-overlay"); if (ov) closeModal(ov); };
    return wrap;
  }

  function statusLabel(s) {
    return { pending: "На проверке", approved: "Одобрено", rejected: "Отказано", rework: "На доработке", banned: "Запрещено", info_requested: "Запрошены сведения" }[s] || s;
  }

  async function openWeapon(prefill) {
    var body = h("<div><div class='wb-muted'>Загрузка…</div></div>");
    var ov = openModal("🔫 Заявка на технику / оружие", "Поля обязательны. Превышение лимитов помечается «абуз», решение — за куратором.", body);
    body.innerHTML = "";
    var listWrap = h("<div></div>");
    var newBtn = h('<button class="wb-btn wb-green" style="margin-bottom:10px;">➕ Новая заявка</button>');
    body.appendChild(newBtn);
    var formHost = h("<div></div>");
    body.appendChild(formHost);
    body.appendChild(h("<h4 style='margin:14px 0 6px;'>Мои заявки</h4>"));
    body.appendChild(listWrap);

    function showForm(pf) {
      formHost.innerHTML = "";
      var form = weaponForm(pf, async function (payload) {
        if (pf && pf.id) {
          await api("/api/weapon-requests/" + pf.id + "/resubmit", "POST", { fields: payload.fields, title: payload.title });
        } else {
          await api("/api/weapon-requests", "POST", payload);
        }
        closeModal(ov); openWeapon();
      });
      formHost.appendChild(form);
    }
    newBtn.onclick = function () { showForm(null); };
    if (prefill) showForm(prefill);

    try {
      var data = await api("/api/weapon-requests/mine", "GET");
      var reqs = data.requests || [];
      if (!reqs.length) { listWrap.innerHTML = "<p class='wb-muted'>Заявок пока нет.</p>"; return; }
      reqs.slice(0, 30).forEach(function (r) {
        var item = h('<div class="wb-req"></div>');
        item.appendChild(h('<div class="top"><strong>#' + r.id + " " + esc(r.title) + "</strong>" +
          '<span class="wb-tag ' + esc(r.status) + '">' + esc(statusLabel(r.status)) + " v" + (r.version || 1) + "</span></div>"));
        item.appendChild(h('<div class="wb-muted">' + esc(r.request_type) + " · " + esc(r.research_name || r.tech_id || "") + "</div>"));
        if (r.decision_comment) item.appendChild(h('<div>💬 ' + esc(r.decision_comment) + "</div>"));
        if ((r.abuse_flags || []).length) item.appendChild(h('<div style="color:#fca5a5;">⚠️ Абуз: ' + esc(r.abuse_flags.join("; ")) + "</div>"));
        if (r.status === "rework" || r.status === "info_requested" || r.status === "rejected") {
          var b = h('<button class="wb-btn wb-amber" style="margin-top:6px;">✏️ Доработать и подать снова</button>');
          b.onclick = function () {
            closeModal(ov);
            openWeapon({ id: r.id, request_type: r.request_type, tech_id: r.tech_id, fields: r.fields, title: r.base_title || r.title });
          };
          item.appendChild(b);
        }
        listWrap.appendChild(item);
      });
    } catch (e) { listWrap.innerHTML = "<p class='wb-muted'>" + esc(e.message) + "</p>"; }
  }

  // --------------------------------------------------------------- Panel
  function addPanel() {
    if (document.getElementById("wb-action-panel")) return;
    var host = document.getElementById("tab-my-country") || document.querySelector(".tab-panel.active") || document.body;
    var panel = h('<div class="wb-panel" id="wb-action-panel"></div>');
    var b1 = h('<button class="wb-btn">🏗 Построить / купить</button>');
    var b2 = h('<button class="wb-btn wb-green">🔫 Заявка на технику/оружие</button>');
    var b3 = h('<button class="wb-btn wb-amber">📣 Набор группировки</button>');
    b1.onclick = function () {
      if (ME && (ME.entity_type === "faction" || (ME.faction_name && !ME.country_name))) openFactionBuildings();
      else openBuildings();
    };
    b2.onclick = function () { openWeapon(null); }; b3.onclick = openRecruit;
    panel.appendChild(b1); panel.appendChild(b2); panel.appendChild(b3);
    host.insertBefore(panel, host.firstChild);
  }

  async function init() {
    injectCss();
    try { ME = await api("/api/me", "GET"); } catch (e) { ME = null; }
    function tryAdd() {
      if (document.getElementById("tab-my-country") || document.querySelector(".tab-panel")) addPanel();
      else setTimeout(tryAdd, 400);
    }
    tryAdd();
    var hash = (location.hash || "").replace("#", "");
    if (hash === "buildings") setTimeout(openBuildings, 800);
    if (hash === "weapon-request") setTimeout(function () { openWeapon(null); }, 800);
    if (hash === "faction-recruit") setTimeout(openRecruit, 800);
    window.addEventListener("hashchange", function () {
      var h2 = (location.hash || "").replace("#", "");
      if (h2 === "buildings") openBuildings();
      if (h2 === "weapon-request") openWeapon(null);
      if (h2 === "faction-recruit") openRecruit();
    });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
