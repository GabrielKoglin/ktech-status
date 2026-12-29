(function () {
  "use strict";

  var DAYS = 90;
  var STALE_MIN = 30;

  var T = {
    pt: {
      brand: "Status da KTech AI",
      language: "Idioma",
      loading: "Carregando…",
      allOk: "Tudo funcionando",
      issue: "Instabilidade em {list}",
      and: " e ",
      up: "No ar",
      down: "Fora do ar",
      lastCheck: "Última checagem: {time}",
      uptime: "{pct}% de disponibilidade em 90 dias",
      noHistory: "Ainda sem histórico",
      ago90: "90 dias atrás",
      today: "Hoje",
      noData: "{date}: sem dados",
      dayUp: "{date}: {pct}% no ar",
      dayDown: "{date}: {pct}% no ar, fora por {dur}",
      stale: "A última checagem foi há mais de {min} minutos. O monitor pode estar atrasado; os dados abaixo podem estar desatualizados.",
      error: "Não foi possível carregar a situação agora. Tente de novo em instantes.",
      footer: "Checado a cada 5 minutos, de fora dos nossos servidores.",
      title: "Status da KTech AI"
    },
    en: {
      brand: "KTech AI Status",
      language: "Language",
      loading: "Loading…",
      allOk: "All systems operational",
      issue: "Issues with {list}",
      and: " and ",
      up: "Operational",
      down: "Down",
      lastCheck: "Last check: {time}",
      uptime: "{pct}% uptime over 90 days",
      noHistory: "No history yet",
      ago90: "90 days ago",
      today: "Today",
      noData: "{date}: no data",
      dayUp: "{date}: {pct}% up",
      dayDown: "{date}: {pct}% up, down for {dur}",
      stale: "The last check was more than {min} minutes ago. The monitor may be delayed; the data below may be out of date.",
      error: "Could not load the current status. Please try again shortly.",
      footer: "Checked every 5 minutes, from outside our servers.",
      title: "KTech AI Status"
    },
    es: {
      brand: "Estado de KTech AI",
      language: "Idioma",
      loading: "Cargando…",
      allOk: "Todo funciona",
      issue: "Inestabilidad en {list}",
      and: " y ",
      up: "En línea",
      down: "Fuera de línea",
      lastCheck: "Última verificación: {time}",
      uptime: "{pct}% de disponibilidad en 90 días",
      noHistory: "Todavía sin historial",
      ago90: "Hace 90 días",
      today: "Hoy",
      noData: "{date}: sin datos",
      dayUp: "{date}: {pct}% en línea",
      dayDown: "{date}: {pct}% en línea, fuera por {dur}",
      stale: "La última verificación fue hace más de {min} minutos. El monitor puede estar retrasado; los datos de abajo pueden estar desactualizados.",
      error: "No fue posible cargar el estado ahora. Inténtelo de nuevo en unos instantes.",
      footer: "Verificado cada 5 minutos, desde fuera de nuestros servidores.",
      title: "Estado de KTech AI"
    }
  };
  var HTML_LANG = { pt: "pt-BR", en: "en", es: "es" };

  var lang = pickLang();
  var status = null;
  var history = null;
  var failed = false;

  function pickLang() {
    try {
      var saved = localStorage.getItem("lang");
      if (saved && T[saved]) return saved;
    } catch (e) { /* sem localStorage */ }
    var list = navigator.languages && navigator.languages.length ? navigator.languages : [navigator.language || ""];
    for (var i = 0; i < list.length; i++) {
      var code = String(list[i]).toLowerCase().slice(0, 2);
      if (T[code]) return code;
    }
    return "en";
  }

  function t(key, vars) {
    var s = T[lang][key] || T.pt[key] || key;
    if (vars) {
      Object.keys(vars).forEach(function (k) { s = s.split("{" + k + "}").join(vars[k]); });
    }
    return s;
  }

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  function nameOf(svc) {
    var n = svc.name;
    if (typeof n === "string") return n;
    return n[lang] || n.pt || svc.id;
  }

  function fmtPct(x) {
    var digits = x >= 99.995 ? 0 : 2;
    if (x >= 99.995) x = 100;
    return x.toLocaleString(HTML_LANG[lang], { minimumFractionDigits: digits, maximumFractionDigits: digits });
  }

  function fmtDur(secs) {
    var m = Math.max(1, Math.round(secs / 60));
    var h = Math.floor(m / 60);
    m = m % 60;
    return h ? h + " h " + (m ? m + " min" : "") : m + " min";
  }

  function fmtDay(key) {
    var d = new Date(key + "T12:00:00Z");
    return d.toLocaleDateString(HTML_LANG[lang], { day: "2-digit", month: "short", year: "numeric", timeZone: "UTC" });
  }

  function dayKeys() {
    var keys = [];
    var now = new Date();
    var base = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate());
    for (var i = DAYS - 1; i >= 0; i--) {
      keys.push(new Date(base - i * 86400000).toISOString().slice(0, 10));
    }
    return keys;
  }

  function applyStatic() {
    document.documentElement.lang = HTML_LANG[lang];
    document.title = t("title");
    document.getElementById("lang").value = lang;
    var nodes = document.querySelectorAll("[data-i18n]");
    for (var i = 0; i < nodes.length; i++) {
      var key = nodes[i].getAttribute("data-i18n");
      if (nodes[i].id === "overall-title" && (status || failed)) continue;
      nodes[i].textContent = t(key);
    }
  }

  function render() {
    applyStatic();
    var overall = document.getElementById("overall");
    var title = document.getElementById("overall-title");
    var last = document.getElementById("last-check");
    var stale = document.getElementById("stale");
    var list = document.getElementById("services");

    if (failed && !status) {
      overall.className = "overall bad";
      title.textContent = t("error");
      return;
    }
    if (!status) return;

    var bad = status.services.filter(function (s) { return !s.ok; });
    overall.className = "overall " + (bad.length ? "bad" : "ok");
    if (bad.length) {
      var names = bad.map(nameOf);
      var joined = names.length > 1 ? names.slice(0, -1).join(", ") + t("and") + names[names.length - 1] : names[0];
      title.textContent = t("issue", { list: joined });
    } else {
      title.textContent = t("allOk");
    }

    var checked = new Date(status.checked_at);
    last.textContent = t("lastCheck", {
      time: checked.toLocaleString(HTML_LANG[lang], { dateStyle: "short", timeStyle: "short" })
    });
    var ageMin = (Date.now() - checked.getTime()) / 60000;
    stale.hidden = ageMin <= STALE_MIN;
    stale.textContent = t("stale", { min: STALE_MIN });

    var keys = dayKeys();
    list.textContent = "";
    status.services.forEach(function (svc) {
      var days = (history && history.services && history.services[svc.id]) || {};
      var li = el("li", "svc " + (svc.ok ? "ok" : "bad"));

      var head = el("div", "svc-head");
      head.appendChild(el("span", "dot"));
      head.appendChild(el("span", "svc-name", nameOf(svc)));
      head.appendChild(el("span", "svc-state", svc.ok ? t("up") : t("down")));
      li.appendChild(head);

      var bars = el("div", "bars");
      var foot = el("div", "svc-foot muted");
      var upTotal = 0;
      var allTotal = 0;
      var caption = el("span", "svc-day");

      keys.forEach(function (key) {
        var v = days[key];
        var bar = el("span", "bar");
        var text;
        if (v && v[0] + v[1] > 0) {
          var pct = (100 * v[0]) / (v[0] + v[1]);
          upTotal += v[0];
          allTotal += v[0] + v[1];
          bar.className += pct >= 99.9 ? " up" : pct >= 95 ? " warn" : " down";
          text = v[1] > 0
            ? t("dayDown", { date: fmtDay(key), pct: fmtPct(pct), dur: fmtDur(v[1]) })
            : t("dayUp", { date: fmtDay(key), pct: fmtPct(pct) });
        } else {
          text = t("noData", { date: fmtDay(key) });
        }
        bar.title = text;
        bar.tabIndex = 0;
        bar.setAttribute("aria-label", text);
        var show = function () {
          var prev = bars.querySelector(".sel");
          if (prev) prev.classList.remove("sel");
          bar.classList.add("sel");
          caption.textContent = text;
        };
        bar.addEventListener("mouseenter", show);
        bar.addEventListener("focus", show);
        bar.addEventListener("click", show);
        bars.appendChild(bar);
      });
      li.appendChild(bars);

      foot.appendChild(el("span", null, allTotal ? t("uptime", { pct: fmtPct((100 * upTotal) / allTotal) }) : t("noHistory")));
      foot.appendChild(caption);
      li.appendChild(foot);
      list.appendChild(li);
    });
  }

  function getJSON(url) {
    return fetch(url + "?t=" + Date.now(), { cache: "no-store" }).then(function (r) {
      if (!r.ok) throw new Error(r.status);
      return r.json();
    });
  }

  function load() {
    Promise.all([getJSON("data/status.json"), getJSON("data/history.json").catch(function () { return null; })])
      .then(function (res) {
        status = res[0];
        history = res[1];
        failed = false;
        render();
      })
      .catch(function () {
        failed = true;
        render();
      });
  }

  document.getElementById("lang").addEventListener("change", function (e) {
    lang = e.target.value;
    try { localStorage.setItem("lang", lang); } catch (err) { /* sem localStorage */ }
    render();
  });

  applyStatic();
  load();
  setInterval(load, 60000);
})();
