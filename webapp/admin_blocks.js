/* admin_blocks.js — блоки 5/9/10 для админки:
   создание группировки, очередь заявок на технику, лимиты и правка зданий. */
(function () {
  "use strict";
  var APP_BASE = window.location.origin;
  var ME = window.ADMIN_ME || null;

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }
  function h(html) { var t = document.createElement("template"); t.innerHTML = html.trim(); return t.content.firstElementChild; }
  async function api(path, method, body) {
    var opts = { method: method || "GET", headers: { "Content-Type": "application/json" }, credentials: "include" };
    if (body) opts.body = JSON.stringify(body);
    var resp = await fetch(APP_BASE + path, opts);
    var data = await resp.json().catch(function () { return {}; });
    if (!resp.ok) {
      var d = data.detail;
      var msg = typeof d === "string" ? d : (d && d.message) || JSON.stringify(d || data) || ("HTTP " + resp.status);
      throw new Error(msg);
    }
    return data;
  }
  function can(p) { return ME && Array.isArray(ME.permissions) && ME.permissions.includes(p); }

  var CSS = "" +
    ".ab-panel{display:flex;flex-wrap:wrap;gap:8px;margin:12px 0;padding:12px;border:1px solid rgba(96,165,250,.25);border-radius:14px;background:rgba(37,99,235,.08);}" +
    ".ab-btn{border:1px solid rgba(255,255,255,.14);background:#1e293b;color:#e5e7eb;padding:9px 14px;border-radius:11px;font-weight:700;font-size:13px;cursor:pointer;}" +
    ".ab-btn:hover{border-color:#60a5fa;}" +
    ".ab-btn.green{background:#065f46;border-color:#10b981;}.ab-btn.amber{background:#78350f;border-color:#f59e0b;}.ab-btn.red{background:#7f1d1d;border-color:#ef4444;}" +
    ".ab-overlay{position:fixed;inset:0;background:rgba(2,6,23,.75);z-index:10000;display:flex;justify-content:center;align-items:flex-start;padding:24px 12px;overflow-y:auto;}" +
    ".ab-modal{background:#0f172a;border:1px solid rgba(255,255,255,.12);border-radius:18px;max-width:920px;width:100%;padding:20px;}" +
    ".ab-close{float:right;background:none;border:none;color:#94a3b8;font-size:22px;cursor:pointer;}" +
    ".ab-field{margin-bottom:10px;}.ab-field label{display:block;font-size:12px;color:#94a3b8;margin-bottom:4px;font-weight:700;}" +
    ".ab-field input,.ab-field select,.ab-field textarea{width:100%;box-sizing:border-box;background:#020617;border:1px solid rgba(255,255,255,.14);color:#e5e7eb;border-radius:10px;padding:9px 10px;font-size:13px;}" +
    ".ab-row2{display:grid;grid-template-columns:1fr 1fr;gap:10px;}" +
    ".ab-actions{display:flex;gap:10px;justify-content:flex-end;margin-top:12px;flex-wrap:wrap;}" +
    ".ab-primary{background:#2563eb;color:#fff;border:none;border-radius:10px;padding:10px 18px;font-weight:800;cursor:pointer;}" +
    ".ab-ghost{background:transparent;color:#e5e7eb;border:1px solid rgba(255,255,255,.2);border-radius:10px;padding:10px 16px;cursor:pointer;}" +
    ".ab-msg{border-radius:10px;padding:9px 12px;font-size:12.5px;margin:8px 0;display:none;white-space:pre-wrap;}" +
    ".ab-msg.err{display:block;background:rgba(239,68,68,.15);border:1px solid rgba(239,68,68,.4);color:#fecaca;}" +
    ".ab-msg.ok{display:block;background:rgba(16,185,129,.15);border:1px solid rgba(16,185,129,.4);color:#a7f3d0;}" +
    ".ab-card{border:1px solid rgba(255,255,255,.1);border-radius:13px;padding:12px;margin-top:10px;background:rgba(255,255,255,.03);}" +
    ".ab-card .top{display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;align-items:center;}" +
    ".ab-tag{font-size:10.5px;font-weight:800;padding:2px 8px;border-radius:999px;text-transform:uppercase;}" +
    ".ab-tag.pending{background:rgba(245,158,11,.2);color:#fcd34d;}.ab-tag.approved{background:rgba(16,185,129,.2);color:#6ee7b7;}" +
    ".ab-tag.rejected,.ab-tag.banned{background:rgba(239,68,68,.2);color:#fca5a5;}.ab-tag.rework,.ab-tag.info_requested{background:rgba(59,130,246,.2);color:#93c5fd;}" +
    ".ab-muted{color:#94a3b8;font-size:11.5px;}" +
    ".ab-table{width:100%;border-collapse:collapse;font-size:12px;margin-top:8px;}" +
    ".ab-table th,.ab-table td{border:1px solid rgba(255,255,255,.08);padding:5px 6px;text-align:center;}" +
    ".ab-table th{background:rgba(255,255,255,.05);}" +
    ".ab-table input{width:52px;background:#020617;border:1px solid rgba(255,255,255,.15);color:#e5e7eb;border-radius:7px;padding:4px;text-align:center;}" +
    ".ab-kv{display:grid;grid-template-columns:160px 1fr;gap:4px 10px;font-size:12.5px;margin-top:6px;}" +
    ".ab-kv .k{color:#94a3b8;}" +
    "@media(max-width:640px){.ab-row2{grid-template-columns:1fr;}.ab-kv{grid-template-columns:1fr;}}" +
    "";
  function injectCss() { if (!document.getElementById("ab-css")) { var s = document.createElement("style"); s.id = "ab-css"; s.textContent = CSS; document.head.appendChild(s); } }
  function openModal(title, sub, node) {
    injectCss();
    var ov = h('<div class="ab-overlay"></div>');
    var m = h('<div class="ab-modal"></div>');
    var c = h('<button class="ab-close">×</button>');
    c.onclick = function () { ov.remove(); };
    m.appendChild(c); m.appendChild(h("<h3>" + esc(title) + "</h3>"));
    if (sub) m.appendChild(h('<p class="ab-muted">' + sub + "</p>"));
    m.appendChild(node); ov.appendChild(m);
    ov.addEventListener("click", function (e) { if (e.target === ov) ov.remove(); });
    document.body.appendChild(ov);
    return ov;
  }
  function msg() { return h('<div class="ab-msg"></div>'); }
  function say(b, t, ok) { b.className = "ab-msg " + (ok ? "ok" : "err"); b.textContent = t; }

  // ------------------------------------------------- Create faction (block 5)
  function openCreateFaction() {
    var body = h("<div></div>"), box = msg(); body.appendChild(box);
    var fields = [
      ["name", "Название *", "text", true], ["commander", "Лидер / командир", "text"],
      ["base", "База / территория", "text"], ["dependency", "Зависимость", "text"],
      ["base_country", "Базовая страна", "text"], ["depends_on_country", "Зависит от страны", "text"],
      ["relation_to_country", "Отношение (ally/neutral/hostile)", "text"],
      ["budget", "Бюджет (по умолчанию 0)", "number"], ["strength", "Численность (по умолчанию 0)", "number"],
      ["description", "Описание", "textarea"]
    ];
    fields.forEach(function (f) {
      var el = h('<div class="ab-field"><label>' + esc(f[1]) + "</label>" +
        (f[2] === "textarea" ? '<textarea data-k="' + f[0] + '"></textarea>' : '<input data-k="' + f[0] + '" type="' + (f[2] || "text") + '">') + "</div>");
      body.appendChild(el);
    });
    var actions = h('<div class="ab-actions"></div>');
    var cancel = h('<button class="ab-ghost">Отмена</button>');
    var ok = h('<button class="ab-primary">Создать группировку</button>');
    cancel.onclick = function () { body.closest(".ab-overlay").remove(); };
    ok.onclick = async function () {
      var payload = {};
      body.querySelectorAll("[data-k]").forEach(function (el) { payload[el.getAttribute("data-k")] = el.value.trim(); });
      if (!payload.name) return say(box, "Укажите название", false);
      ok.disabled = true;
      try {
        var res = await api("/api/admin/factions", "POST", payload);
        say(box, "✅ " + res.message + " (id=" + res.faction_id + "). Карточка будет опубликована в теме 172865.", true);
        setTimeout(function () { body.closest(".ab-overlay").remove(); if (window.loadFactions) window.loadFactions(); else location.reload(); }, 1400);
      } catch (e) { say(box, "❌ " + e.message, false); ok.disabled = false; }
    };
    actions.appendChild(cancel); actions.appendChild(ok); body.appendChild(actions);
    openModal("🏛 Создать группировку", "Без населения, счастья и поддержки войны. Уникальное имя с учётом алиасов.", body);
  }

  // ------------------------------------------------- Weapon queue (block 9)
  var WSTATUS = { pending: "На проверке", approved: "Одобрено", rejected: "Отказано", rework: "На доработке", banned: "Запрещено", info_requested: "Сведения запрошены" };
  function openWeaponQueue() {
    var body = h("<div><div class='ab-muted'>Загрузка очереди…</div></div>");
    var ov = openModal("🔫 Заявки на технику / оружие", "Куратор войны и верховный администратор выносят вердикт; модератор только смотрит.", body);
    async function load(status) {
      body.innerHTML = "";
      var bar = h('<div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:8px;"></div>');
      [["pending", "На проверке"], ["rework", "На доработке"], ["info_requested", "Сведения"], ["approved", "Одобренные"], ["rejected", "Отказ"], ["banned", "Запрещённые"], ["all", "Все"]].forEach(function (s) {
        var b = h('<button class="ab-btn ' + (s === status ? "green" : "") + '">' + s[1] + "</button>");
        b.onclick = function () { load(s[0]); };
        bar.appendChild(b);
      });
      body.appendChild(bar);
      var box = msg(); body.appendChild(box);
      var data;
      try { data = await api("/api/admin/weapon-requests?status=" + encodeURIComponent(status), "GET"); }
      catch (e) { say(box, e.message, false); return; }
      var reqs = data.requests || [];
      if (!reqs.length) { body.appendChild(h('<p class="ab-muted">Заявок нет.</p>')); return; }
      var canReview = !!data.can_review;
      reqs.forEach(function (r) {
        var card = h('<div class="ab-card"></div>');
        var top = h('<div class="top"><strong>#' + r.id + " " + esc(r.title) + "</strong>" +
          '<span class="ab-tag ' + esc(r.status) + '">' + esc(WSTATUS[r.status] || r.status) + " · v" + (r.version || 1) + "</span></div>");
        card.appendChild(top);
        var kv = h('<div class="ab-kv"></div>');
        function kvrow(k, v) { kv.appendChild(h('<span class="k">' + esc(k) + '</span><span>' + esc(v) + "</span>")); }
        kvrow("Тип", r.request_type);
        kvrow("Страна/группа", (r.country_name || "—") + " / " + (r.faction_name || "—"));
        kvrow("Исследование", (r.research_name || r.tech_id || "—"));
        kvrow("Версия/попытка", (r.version || 1) + " / " + (r.attempt || 1));
        card.appendChild(kv);
        var fields = h('<div class="ab-muted" style="margin-top:6px;white-space:pre-wrap;">' +
          esc(Object.entries(r.fields || {}).map(function (e) { return e[0] + ": " + (typeof e[1] === "object" ? JSON.stringify(e[1]) : e[1]); }).join("\n")) + "</div>");
        card.appendChild(fields);
        if ((r.abuse_flags || []).length) card.appendChild(h('<div style="color:#fca5a5;font-size:12px;margin-top:6px;">⚠️ АБУЗ: ' + esc(r.abuse_flags.join("; ")) + "</div>"));
        if (r.decision_comment) card.appendChild(h('<div style="font-size:12px;margin-top:6px;">💬 ' + esc(r.decision_comment) + "</div>"));
        if ((r.comments || []).length) {
          var hist = h('<details class="ab-muted" style="margin-top:6px;"><summary>История версий/комментариев (' + r.comments.length + ")</summary>" +
            r.comments.map(function (c) { return "<div>• [" + esc(c.at || "") + "] " + esc(c.author || "") + ": " + esc(c.text || c.status || "") + "</div>"; }).join("") + "</details>");
          card.appendChild(hist);
        }
        if (canReview && ["pending", "rework", "info_requested"].includes(r.status)) {
          var cmt = h('<textarea placeholder="Комментарий (обязателен для доработки/отказа/запрета/запроса сведений)" style="width:100%;box-sizing:border-box;margin-top:8px;background:#020617;border:1px solid rgba(255,255,255,.15);color:#e5e7eb;border-radius:9px;padding:8px;min-height:48px;"></textarea>');
          card.appendChild(cmt);
          var acts = h('<div class="ab-actions"></div>');
          [["approve", "✅ Одобрить", "green", false], ["rework", "✏️ На доработку", "amber", true], ["info", "❓ Запросить сведения", "amber", true], ["reject", "❌ Отказать", "red", true], ["ban", "🚫 Запретить", "red", true]].forEach(function (a) {
            var b = h('<button class="ab-btn ' + a[2] + '">' + a[1] + "</button>");
            b.onclick = async function () {
              var comment = cmt.value.trim();
              if (a[3] && !comment) { alert("Для этого решения обязателен комментарий"); return; }
              b.disabled = true;
              try {
                await api("/api/admin/weapon-requests/" + r.id + "/review", "POST", { action: a[0], comment: comment });
                load(status);
              } catch (e) { alert(e.message); b.disabled = false; }
            };
            acts.appendChild(b);
          });
          card.appendChild(acts);
        }
        body.appendChild(card);
      });
    }
    load("pending");
  }

  // ------------------------------------------------- Building limits (block 10)
  function openLimits() {
    var body = h("<div><div class='ab-muted'>Загрузка лимитов…</div></div>");
    openModal("🏗 Лимиты построек по типам пунктов", "Черновые значения (draft=true). Изменения пишутся в changes_log reason=admin_building_limit.", body);
    api("/api/admin/building-limits", "GET").then(function (data) {
      body.innerHTML = "";
      var box = msg(); body.appendChild(box);
      var types = data.settlement_types || [];
      var limits = data.limits || {};
      var canEdit = can("manage_buildings");
      var table = h('<table class="ab-table"><thead><tr><th>Объект</th>' + types.map(function (t) { return "<th>" + esc(t.label) + "</th>"; }).join("") + (canEdit ? "<th></th>" : "") + "</tr></thead><tbody></tbody></table>");
      var tb = table.querySelector("tbody");
      Object.keys(limits).forEach(function (btype) {
        var tr = h("<tr><td style='text-align:left;'>" + esc((data.catalog[btype] || {}).name || btype) + "</td></tr>");
        types.forEach(function (t) {
          var td = h("<td></td>");
          var inp = h('<input type="number" min="0" value="' + limits[btype][t.id] + '" data-b="' + btype + '" data-s="' + t.id + '" ' + (canEdit ? "" : "disabled") + ">");
          td.appendChild(inp); tr.appendChild(td);
        });
        if (canEdit) {
          var td = h("<td></td>");
          var b = h('<button class="ab-btn">💾</button>');
          b.onclick = async function () {
            var inp = tr.querySelector('input[data-s="' + types[0].id + '"]');
            var val = tr.querySelectorAll("input");
            // сохраняем все типы пунктов этой строки
            try {
              for (var i = 0; i < val.length; i++) {
                await api("/api/admin/building-limits", "PUT", { building_type: btype, settlement_type: val[i].getAttribute("data-s"), limit: Number(val[i].value) });
              }
              say(box, "Лимиты «" + btype + "» сохранены", true);
            } catch (e) { say(box, e.message, false); }
          };
          td.appendChild(b); tr.appendChild(td);
        }
        tb.appendChild(tr);
      });
      body.appendChild(table);
    }).catch(function (e) { body.innerHTML = ""; var b = msg(); say(b, e.message, false); body.appendChild(b); });
  }

  // ------------------------------------------------- Manual buildings edit
  function openBuildingsAdmin() {
    var body = h("<div></div>"), box = msg(); body.appendChild(box);
    var row = h('<div class="ab-row2"></div>');
    var cF = h('<div class="ab-field"><label>Страна</label><select><option>Загрузка…</option></select></div>');
    var sF = h('<div class="ab-field"><label>Населённый пункт</label><select><option>—</option></select></div>');
    row.appendChild(cF); row.appendChild(sF); body.appendChild(row);
    var bF = h('<div class="ab-field"><label>Объект</label><select id="ab-btype"></select></div>');
    var aF = h('<div class="ab-field"><label>Действие</label><select><option value="add_built">Добавить построенный</option><option value="remove">Удалить все объекты типа в пункте</option></select></div>');
    body.appendChild(bF); body.appendChild(aF);
    var actions = h('<div class="ab-actions"></div>');
    var ok = h('<button class="ab-primary">Применить</button>');
    actions.appendChild(ok); body.appendChild(actions);
    openModal("🏗 Здания пункта (ручная правка)", "Админ может вручную поправить здания выбранного пункта.", body);

    var catalog = {};
    api("/api/admin/building-limits", "GET").then(function (d) {
      catalog = d.catalog || {};
      bF.querySelector("select").innerHTML = Object.keys(catalog).map(function (k) { return '<option value="' + k + '">' + esc(catalog[k].name) + "</option>"; }).join("");
    }).catch(function () {});
    api("/api/admin/countries", "GET").then(function (cs) {
      var sel = cF.querySelector("select");
      sel.innerHTML = (cs || []).map(function (c) { return '<option value="' + esc(c.name) + '">' + esc(c.name) + "</option>"; }).join("");
      sel.onchange = loadSettlements; loadSettlements();
    }).catch(function (e) { say(box, e.message, false); });
    async function loadSettlements() {
      var name = cF.querySelector("select").value;
      var sSel = sF.querySelector("select");
      try {
        var d = await api("/api/buildings/slots?country=" + encodeURIComponent(name), "GET");
        sSel.innerHTML = (d.settlements || []).map(function (s) { return '<option value="' + esc(s.name) + '">' + esc(s.name) + " (" + esc(s.type_label) + ")</option>"; }).join("");
      } catch (e) { sSel.innerHTML = "<option>Ошибка</option>"; }
    }
    ok.onclick = async function () {
      var name = cF.querySelector("select").value;
      var settlement = sF.querySelector("select").value;
      var building_type = bF.querySelector("select").value;
      var action = aF.querySelector("select").value;
      try {
        var res = await api("/api/admin/country/" + encodeURIComponent(name) + "/buildings", "POST", { settlement: settlement, building_type: building_type, action: action });
        say(box, "✅ " + res.message, true);
      } catch (e) { say(box, "❌ " + e.message, false); }
    };
  }

  // ------------------------------------------------- Panel injection
  async function init() {
    injectCss();
    if (!ME) { try { ME = await api("/api/me", "GET"); window.ADMIN_ME = ME; } catch (e) { ME = null; } }
    var host = document.querySelector("main") || document.querySelector(".container") || document.body;
    var panel = h('<div class="ab-panel" id="ab-panel"></div>');
    function add(label, cls, fn, perm) {
      if (perm && !can(perm)) return;
      var b = h('<button class="ab-btn ' + (cls || "") + '">' + label + "</button>");
      b.onclick = fn; panel.appendChild(b);
    }
    add("🏛 Создать группировку", "green", openCreateFaction, "create_faction");
    add("🔫 Заявки на технику/оружие", "amber", openWeaponQueue, "view_weapon_requests");
    add("🏗 Лимиты построек", "", openLimits, "view_buildings");
    add("🏗 Здания пункта (правка)", "", openBuildingsAdmin, "manage_buildings");
    if (panel.children.length) host.insertBefore(panel, host.firstChild);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", function () { setTimeout(init, 300); });
  else setTimeout(init, 300);
})();
