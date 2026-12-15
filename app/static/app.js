/* SpoolPulse — Alpine.js uygulama mantığı */
(function () {
  "use strict";

  // Chart.js örnekleri Alpine proxy'si dışında tutulur
  const charts = {};

  const STATE_LABELS = {
    IDLE: "Boşta",
    PREPARE: "Hazırlanıyor",
    SLICING: "Dilimleniyor",
    RUNNING: "Yazdırılıyor",
    PAUSE: "Duraklatıldı",
    FINISH: "Tamamlandı",
    FAILED: "İptal / Başarısız",
    UNKNOWN: "Bilinmiyor",
  };

  const PALETTE = [
    ["Siyah", "#161616"], ["Beyaz", "#F5F5F5"], ["Gri", "#8E9089"], ["Gümüş", "#A6A9AA"],
    ["Kırmızı", "#C12E1F"], ["Turuncu", "#FF6A13"], ["Sarı", "#F4EE2A"], ["Altın", "#E4BD68"],
    ["Yeşil", "#00AE42"], ["Koyu Yeşil", "#1F6B3A"], ["Mavi", "#1E5AC8"], ["Açık Mavi", "#56B7E6"],
    ["Lacivert", "#0A2240"], ["Mor", "#5E43B7"], ["Pembe", "#F55A74"], ["Kahverengi", "#7D4E2D"],
    ["Bej", "#E8D7B5"], ["Şeffaf", "#E8F4F8"],
  ];

  const MATERIALS = ["PLA", "PETG", "TPU", "ABS", "ASA", "PA", "Diğer"];

  // Sunucu tarihleri UTC ('...Z') döndürür; arayüz sunucunun saat diliminde gösterir (Ayarlar'dan gelir).
  let TIME_ZONE = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  const I18N = window.I18N || { lang: "tr", locale: "tr-TR", t: (s) => s, setLang() {} };
  const LOCALE = I18N.locale;

  // Para birimi verinin parçasıdır, arayüz dilinin değil: tutarlar sunucuda birimsiz sayı olarak tutulur.
  // Ayar henüz seçilmemişse tarayıcının BÖLGESİNE göre (TR -> TRY, DE -> EUR, US -> USD …) bir kez önerilip
  // kaydedilir. TR/EN dil düğmesi para birimini asla değiştirmez (eskiden 100 TL, dil değişince 100 $ oluyordu).
  const EURO = "AT BE CY DE EE ES FI FR GR HR IE IT LT LU LV MT NL PT SI SK".split(" ");
  const REGION_CURRENCY = {
    TR: "TRY", US: "USD", GB: "GBP", CH: "CHF", CA: "CAD", AU: "AUD", JP: "JPY", CN: "CNY", IN: "INR",
    BR: "BRL", MX: "MXN", PL: "PLN", CZ: "CZK", HU: "HUF", SE: "SEK", NO: "NOK", DK: "DKK", KR: "KRW", RU: "RUB",
  };
  function guessCurrency() {
    const langs = navigator.languages && navigator.languages.length ? navigator.languages : [navigator.language || "en-US"];
    for (const tag of langs) {
      try {
        const region = new Intl.Locale(tag).maximize().region;
        if (EURO.includes(region)) return "EUR";
        if (REGION_CURRENCY[region]) return REGION_CURRENCY[region];
      } catch (e) { /* geçersiz dil etiketi */ }
    }
    return "USD";
  }
  const t = (s) => I18N.t(s);

  // <input type="datetime-local"> için yerel saatle "YYYY-MM-DDTHH:MM"
  function toLocalInput(d) {
    return d.toLocaleString("sv-SE", { timeZone: TIME_ZONE, dateStyle: "short", timeStyle: "short" }).replace(" ", "T");
  }

  // Bir anın TIME_ZONE'daki UTC farkı (dakika); yaz saati dahil
  function tzOffsetMin(date) {
    const wall = date.toLocaleString("sv-SE", { timeZone: TIME_ZONE }).replace(" ", "T");
    return Math.round((new Date(wall + "Z") - date) / 60000);
  }

  // "YYYY-MM-DDTHH:MM" (TIME_ZONE duvar saati) -> UTC ISO
  function fromLocalInput(v) {
    if (!v) return null;
    const guess = new Date(`${v.slice(0, 16)}:00Z`);
    const first = new Date(guess.getTime() - tzOffsetMin(guess) * 60000);
    return new Date(guess.getTime() - tzOffsetMin(first) * 60000).toISOString();
  }

  function parseDate(v) {
    if (!v) return null;
    if (typeof v === "string" && !/[zZ]|[+-]\d\d:?\d\d$/.test(v)) v = v + "Z";
    const d = new Date(v);
    return isNaN(d) ? null : d;
  }

  async function api(method, url, body) {
    const opts = { method, headers: {} };
    if (body instanceof FormData) {
      opts.body = body;
    } else if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(url, opts);
    if (res.status === 204) return null;
    let data = null;
    try { data = await res.json(); } catch (e) { data = null; }
    if (!res.ok) {
      let msg = `Hata (${res.status})`;
      if (data && data.detail) {
        msg = Array.isArray(data.detail)
          ? data.detail.map((d) => (d.msg || "").replace("Value error, ", "")).join(" • ")
          : data.detail;
      }
      throw new Error(msg);
    }
    return data;
  }

  function debounce(fn, ms) {
    let t;
    return function (...args) { clearTimeout(t); t = setTimeout(() => fn.apply(this, args), ms); };
  }

  // Lucide ikonlarını DOM değiştikçe çiz. Yalnızca henüz çizilmemiş <i data-lucide> yer tutucuları:
  // Lucide çizdiği <svg>'de de data-lucide bırakır ve createIcons() onları da yeniden oluşturur. Eskiden
  // gözlemci bu yeni svg'leri görüp tekrar çizdiriyordu: ikonlar ~30 ms'de bir değişiyor, fareye basılan
  // svg bırakılırken başka bir svg olduğu için tarayıcı `click` üretmiyordu (butonlar çoğu tıkta çalışmıyordu).
  const PENDING_ICON = "i[data-lucide]";
  const refreshIcons = debounce(() => {
    if (!window.lucide || !document.querySelector(PENDING_ICON)) return;
    for (const svg of document.querySelectorAll("svg[data-lucide]")) {
      svg.setAttribute("data-icon", svg.getAttribute("data-lucide"));
      svg.removeAttribute("data-lucide");
    }
    window.lucide.createIcons();
  }, 30);
  document.addEventListener("DOMContentLoaded", () => {
    refreshIcons();
    new MutationObserver((muts) => {
      for (const m of muts) {
        for (const n of m.addedNodes) {
          if (n.nodeType === 1 && (n.matches?.(PENDING_ICON) || n.querySelector?.(PENDING_ICON))) {
            refreshIcons();
            return;
          }
        }
      }
    }).observe(document.body, { childList: true, subtree: true });
  });

  // 3D yazıcı ikonları (modelin gövde tipine göre). currentColor ile çizilir; macOS menü çubuğu
  // ikonları (macos/SpoolPulse/main.swift) aynı geometriyi NSBezierPath ile çizer.
  const PRINTER_ICONS = {
    // Açık kasa / bed slinger (A1, A1 mini, A2…): köprü (gantry), X ekseni, baskı kafası, kayan tabla
    open: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" data-printer-icon="open" aria-hidden="true">'
      + '<path d="M5 19V4.5a1 1 0 0 1 1-1h12a1 1 0 0 1 1 1V19"/>'
      + '<path d="M5 9.5h14"/>'
      + '<rect x="10" y="8" width="4" height="4.5" rx="0.8" fill="currentColor"/>'
      + '<path d="M12 12.5v1.3"/>'
      + '<path d="M7 16.5h10"/>'
      + '<rect x="2.5" y="19" width="19" height="2.5" rx="1"/>'
      + '</svg>',
    // Kapalı kasa CoreXY (X1/X2, P1/P2, H2): küp kasa, ön kapak penceresi, içeride nozul ve tabla
    enclosed: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" data-printer-icon="enclosed" aria-hidden="true">'
      + '<rect x="3" y="2.5" width="18" height="19" rx="2.2"/>'
      + '<rect x="5.75" y="5.25" width="12.5" height="11.5" rx="1"/>'
      + '<path d="M5.75 8.25h12.5"/>'
      + '<rect x="10.5" y="7" width="3" height="2.75" rx="0.5" fill="currentColor"/>'
      + '<path d="M12 9.75v1.25"/>'
      + '<path d="M8.25 14h7.5"/>'
      + '<path d="M3 19h18"/>'
      + '</svg>',
  };
  const PROJECT_COLORS = ["#3B82F6", "#00AE42", "#F59E0B", "#EF4444", "#A855F7", "#EC4899", "#14B8A6", "#64748B"];
  const COST_PERIOD_KEY = "spoolpulse-cost-period";
  const LEGACY_COST_PERIOD_KEY = "spoolvault-cost-period"; // eski ad: kayıtlı tercih kaybolmasın

  function emptySpool() {
    return {
      id: null, brand: "", material: "PLA", color_name: "Siyah", color_hex: "#161616",
      initial_weight_g: 1000, remaining_g: 1000, spool_weight_g: 200, price_per_kg: 750,
      critical_threshold_g: 150, notes: "", status: "active",
    };
  }

  window.bambuApp = function () {
    return {
      // ---------------------------------------------------------------- durum
      tab: "dashboard",
      tabs: [
        { id: "dashboard", label: "Genel Bakış", icon: "layout-dashboard" },
        { id: "spools", label: "Makaralar", icon: "disc-3" },
        { id: "history", label: "Baskı Geçmişi", icon: "history" },
        { id: "projects", label: "Projeler", icon: "folder-kanban" },
        { id: "stats", label: "İstatistikler", icon: "bar-chart-3" },
        { id: "settings", label: "Ayarlar", icon: "settings" },
      ],
      printer: { mode: "simulation", connection: "disconnected", ams: { units: [] }, gcode_state: "UNKNOWN" },
      sseConnected: false,
      summary: {},
      costPeriod: (() => { try { return localStorage.getItem(COST_PERIOD_KEY) || localStorage.getItem(LEGACY_COST_PERIOD_KEY) || "month"; } catch (e) { return "month"; } })(),
      costStats: {},
      spools: [],
      jobs: [],
      selection: [],          // Baskı Geçmişi'nde seçili baskılar (iş nesneleri)
      projects: [],
      projectJobs: {},        // proje id -> bağlı baskılar (kart açılınca yüklenir)
      openProjectId: null,
      projectColors: PROJECT_COLORS,
      projectModal: { open: false, data: null, saving: false },
      markupChips: [0, 30, 50, 100],
      projectAddJobs: { open: false, project: null, jobs: [], picked: [], q: "", loading: false, busy: false },
      slotBusy: false,
      addToProjectModal: { open: false, projectId: null, newName: "", busy: false },
      settings: {},
      settingsForm: {},
      showAccessCode: false,
      testResult: null,
      testing: false,
      // Bambu Cloud hesabı (şifre yalnızca giriş isteğinde gönderilir, sonra formdan silinir)
      cloudForm: { email: "", password: "", code: "" },
      cloudStep: "login", // login | code
      cloudKind: "",      // verify_code | tfa
      cloudBusy: false,
      cloudSyncing: false,
      cloudDevices: null,  // Bambu Cloud hesabındaki yazıcılar
      lang: I18N.lang,
      // İlk kurulum sihirbazı
      wizard: { open: false, step: "choose", busy: false },
      discovering: false,
      syncing: false,
      uploading: false,
      dragOver: false,
      toasts: [],
      simOpen: false,
      simSlot: "",
      simBusy: false,
      simCombo: "1-h",
      // [AMS slot sayısı - harici (h) / yok (x), etiket]
      simCombos: [
        ["0-h", "1 renk · yalnız Harici"],
        ["1-h", "2 renk · 1 AMS + Harici"], ["2-x", "2 renk · 2 AMS"],
        ["2-h", "3 renk · 2 AMS + Harici"], ["3-x", "3 renk · 3 AMS"],
        ["3-h", "4 renk · 3 AMS + Harici"], ["4-x", "4 renk · 4 AMS"],
        ["4-h", "5 renk · 4 AMS + Harici"],
      ],
      palette: PALETTE,
      materials: MATERIALS,
      spoolFilter: { material: "", status: "active", q: "" },
      jobFilter: { status: "", q: "" },
      adjustAmount: {},
      // modallar
      spoolModal: { open: false, data: emptySpool() },
      jobModal: { open: false, job: null, rows: [], suggestions: {}, name: "", notes: "", status: "", progress: 0, saving: false },
      slotModal: { open: false, slot: null, filter: true },
      deleteModal: { open: false, job: null, refund: true },
      manualModal: { open: false, data: null },
      confirmModal: { open: false, title: "", message: "", action: null, danger: false },

      // ---------------------------------------------------------------- başlangıç
      async init() {
        await Promise.all([this.loadSettings(), this.loadSpools(), this.loadJobs(), this.loadSummary(), this.loadCost(), this.loadProjects()]);
        try { this.printer = await api("GET", "/api/status"); } catch (e) { /* SSE gelecek */ }
        this.connectSSE();
        this.$watch("tab", (t) => { if (t === "stats") this.$nextTick(() => this.loadCharts()); refreshIcons(); });
        this.$watch("spoolFilter", debounce(() => this.loadSpools(), 200), { deep: true });
        this.$watch("jobFilter", debounce(() => this.loadJobs(), 200), { deep: true });
        const hash = location.hash.replace("#", "");
        if (this.tabs.some((t) => t.id === hash)) this.tab = hash;
        this.$watch("tab", (t) => history.replaceState(null, "", "#" + t));
      },

      connectSSE() {
        const es = new EventSource("/api/events");
        const reloadJobs = debounce(() => { this.loadJobs(); this.loadSummary(); this.loadCost(); this.loadProjects(); if (this.tab === "stats") this.loadCharts(); }, 250);
        const reloadProjects = debounce(() => this.loadProjects(), 250);
        const reloadSpools = debounce(() => { this.loadSpools(); this.loadSummary(); }, 250);
        es.onopen = () => { this.sseConnected = true; };
        es.onerror = () => { this.sseConnected = false; };
        es.onmessage = (ev) => {
          let msg;
          try { msg = JSON.parse(ev.data); } catch (e) { return; }
          switch (msg.type) {
            case "status": this.printer = msg.data; break;
            case "jobs_changed": reloadJobs(); break;
            case "projects_changed": reloadProjects(); break;
            case "spools_changed": reloadSpools(); break;
            case "settings_changed": this.loadSettings(); break;
            case "toast": this.toast(msg.data.message, msg.data.level); break;
          }
        };
      },

      // ---------------------------------------------------------------- yükleyiciler
      async loadSummary() { try { this.summary = await api("GET", "/api/stats/summary"); } catch (e) { this.toast(e.message, "error"); } },
      async loadCost() {
        try { this.costStats = await api("GET", `/api/stats/cost?period=${encodeURIComponent(this.costPeriod)}`); } catch (e) { /* özet kartı boş kalır */ }
      },
      setCostPeriod(p) {
        this.costPeriod = p;
        try { localStorage.setItem(COST_PERIOD_KEY, p); } catch (e) { /* yoksay */ }
        this.loadCost();
      },
      costPeriodLabel(p) { return { month: "Bu Ay", "30d": "Son 30 Gün", all: "Tümü" }[p] || p; },
      async loadProjects() {
        try { this.projects = await api("GET", "/api/projects"); } catch (e) { return; }
        if (this.openProjectId) this.loadProjectJobs(this.openProjectId);
      },
      async loadSpools() {
        const p = new URLSearchParams();
        if (this.spoolFilter.material) p.set("material", this.spoolFilter.material);
        if (this.spoolFilter.status) p.set("status", this.spoolFilter.status);
        if (this.spoolFilter.q) p.set("q", this.spoolFilter.q);
        try { this.spools = await api("GET", "/api/spools?" + p.toString()); } catch (e) { this.toast(e.message, "error"); }
        try { this.allSpools = await api("GET", "/api/spools?status=all"); } catch (e) { /* yoksay */ }
      },
      allSpools: [],
      async loadJobs() {
        const p = new URLSearchParams();
        if (this.jobFilter.status) p.set("status", this.jobFilter.status);
        if (this.jobFilter.q) p.set("q", this.jobFilter.q);
        try { this.jobs = await api("GET", "/api/jobs?" + p.toString()); } catch (e) { this.toast(e.message, "error"); return; }
        // seçimdeki baskıları güncel verilerle yenile (silinenler düşer; filtre dışındakiler korunur)
        if (this.selection.length) {
          const fresh = new Map(this.jobs.map((j) => [j.id, j]));
          this.selection = this.selection.map((j) => fresh.get(j.id) || j);
        }
      },
      async loadSettings() {
        try {
          this.settings = await api("GET", "/api/settings");
          if (this.settings.time_zone) TIME_ZONE = this.settings.time_zone;
          if (!this.settings.currency) {
            // İlk açılış: önerilen para birimini kalıcı yap (sihirbazda / Ayarlar'da değiştirilebilir)
            try {
              this.settings = { ...this.settings, ...(await api("PUT", "/api/settings", { currency: guessCurrency() })) };
              // örnek verilerin fiyatları yeni para birimine çevrildi
              this.loadSpools(); this.loadJobs(); this.loadSummary(); this.loadCost(); this.loadProjects();
            } catch (e) { /* sonraki yüklemede yeniden denenir */ }
          }
          if (this.settings.needs_onboarding && !this.wizard.open) this.wizard = { open: true, step: "choose", busy: false };
          this.settingsForm = {
            printer_model: this.settings.printer_model || "",
            currency: this.settings.currency || "",
            printer_ip: this.settings.printer_ip,
            printer_serial: this.settings.printer_serial,
            access_code: "",
            simulation_mode: this.settings.simulation_requested,
            electricity_price: this.settings.electricity_price,
            printer_power_w: this.settings.printer_power_w,
            reference_tariff: this.tariffFor(this.settings.currency || this.currencyCode()),
            match_tolerance: this.settings.match_tolerance,
            default_critical_g: this.settings.default_critical_g,
          };
        } catch (e) { this.toast(e.message, "error"); }
      },

      // ---------------------------------------------------------------- yardımcılar
      toast(message, level = "info") {
        const id = Date.now() + Math.random();
        this.toasts.push({ id, message, level });
        setTimeout(() => { this.toasts = this.toasts.filter((t) => t.id !== id); }, level === "error" ? 7000 : 4500);
      },
      stateLabel(s) { return STATE_LABELS[s] || s || "—"; },
      fmtG(g) {
        if (g === null || g === undefined || isNaN(g)) return "—";
        if (Math.abs(g) >= 1000) return (g / 1000).toLocaleString(LOCALE, { maximumFractionDigits: 2 }) + " kg";
        return Number(g).toLocaleString(LOCALE, { maximumFractionDigits: 1 }) + " g";
      },
      fmtNum(n, d = 1) { return Number(n || 0).toLocaleString(LOCALE, { maximumFractionDigits: d }); },
      currencyCode() { return this.settings.currency || guessCurrency(); },
      fmtTL(v) {
        try { return Number(v || 0).toLocaleString(LOCALE, { style: "currency", currency: this.currencyCode(), maximumFractionDigits: 2 }); }
        catch (e) { return Number(v || 0).toLocaleString(LOCALE, { maximumFractionDigits: 2 }) + " " + this.currencyCode(); }
      },
      currencySymbol() {
        try { return (0).toLocaleString(LOCALE, { style: "currency", currency: this.currencyCode() }).replace(/[\d\s.,]/g, "") || this.currencyCode(); }
        catch (e) { return this.currencyCode(); }
      },
      fmtDuration(s) {
        s = Math.round(s || 0);
        if (s <= 0) return "—";
        const total = Math.round(s / 60), h = Math.floor(total / 60), m = total % 60;
        if (h === 0) return `${m} dk`;
        return m ? `${h} sa ${m} dk` : `${h} sa`;
      },
      fmtMinutes(min) { return this.fmtDuration((min || 0) * 60); },
      fmtDate(v) {
        const d = parseDate(v);
        return d ? d.toLocaleString(LOCALE, { timeZone: TIME_ZONE, day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" }) : "—";
      },
      fmtTemp(v) { return v === null || v === undefined ? "—" : `${Math.round(v)}°`; },
      textColor(hex) {
        if (!hex) return "#fff";
        const c = hex.replace("#", "");
        const r = parseInt(c.substr(0, 2), 16), g = parseInt(c.substr(2, 2), 16), b = parseInt(c.substr(4, 2), 16);
        return (r * 299 + g * 587 + b * 114) / 1000 > 150 ? "#111" : "#fff";
      },
      pctColor(sp) {
        if (!sp) return "bg-zinc-600";
        if (sp.is_critical) return "bg-red-500";
        if (sp.remaining_pct < 40) return "bg-amber-400";
        return "bg-emerald-500";
      },
      jobGrams(job) {
        if (job.status === "running") return job.filaments.reduce((a, f) => a + (f.planned_g || 0), 0);
        return job.total_used_g;
      },
      spoolById(id) { return this.allSpools.find((s) => s.id === id); },
      activeSpools() { return this.allSpools.filter((s) => s.status === "active"); },
      jobStatusBadge(job) {
        if (job.status === "running") return { text: "Devam Ediyor", cls: "bg-sky-500/15 text-sky-300 ring-sky-500/30" };
        if (job.status === "failed") return { text: `İptal (%${Math.round(job.progress)})`, cls: "bg-red-500/15 text-red-300 ring-red-500/30" };
        return { text: "Tamamlandı", cls: "bg-emerald-500/15 text-emerald-300 ring-emerald-500/30" };
      },
      sourceLabel(src) {
        return { printer: "Yazıcı (MQTT)", simulation: "Simülasyon", upload: "Dosya Yükleme", manual: "Manuel", ftps: "FTPS Senkron", cloud: "Bambu Cloud", sample: "Örnek Veri" }[src] || src;
      },
      connectionInfo() {
        const c = this.printer.connection;
        if (this.printer.mode === "simulation" && c === "disconnected") return { text: "Bağlantı Yok (kesinti)", dot: "bg-red-500 animate-pulse", cls: "text-red-300 bg-red-500/10 ring-red-500/30" };
        if (this.printer.mode === "simulation") return { text: "Simülasyon", dot: "bg-violet-400", cls: "text-violet-300 bg-violet-500/10 ring-violet-500/30" };
        if (c === "connected") return { text: this.printer.link === "cloud" ? "Bağlı (Bulut)" : "Bağlı (Yerel)", dot: "bg-emerald-400", cls: "text-emerald-300 bg-emerald-500/10 ring-emerald-500/30" };
        if (c === "connecting") return { text: "Bağlanıyor…", dot: "bg-amber-400 animate-pulse", cls: "text-amber-300 bg-amber-500/10 ring-amber-500/30" };
        return { text: "Bağlantı Yok", dot: "bg-red-500", cls: "text-red-300 bg-red-500/10 ring-red-500/30" };
      },
      isPrinting() { return ["RUNNING", "PREPARE", "PAUSE"].includes(this.printer.gcode_state); },
      slotStatus(slot) {
        switch (slot.match_status) {
          case "matched": return { text: "Otomatik", cls: "bg-emerald-500/15 text-emerald-300" };
          case "manual": return { text: "Manuel", cls: "bg-sky-500/15 text-sky-300" };
          case "choose": return { text: "Seçim Gerekli", cls: "bg-amber-400/20 text-amber-300" };
          case "nomatch": return { text: "Eşleşme Yok", cls: "bg-red-500/15 text-red-300" };
          case "new_spool": return { text: "Yeni Makara (Eşleşmedi)", cls: "bg-violet-500/20 text-violet-200" };
          default: return { text: "Boş", cls: "bg-zinc-700/50 text-zinc-400" };
        }
      },

      // ---------------------------------------------------------------- simülasyon
      async simAction(kind) {
        this.simBusy = true;
        try {
          let res;
          if (kind === "start") res = await api("POST", "/api/sim/start");
          else if (kind === "multicolor") res = await api("POST", "/api/sim/start-multicolor");
          else if (kind === "combo") {
            const [ams, ext] = this.simCombo.split("-");
            res = await api("POST", `/api/sim/start-multicolor?ams=${ams}&external=${ext === "h"}&shuffle=true`);
          }
          else if (kind.startsWith("power-")) res = await api("POST", `/api/sim/power-loss?outcome=${kind.slice(6)}`);
          else if (kind === "fail") res = await api("POST", "/api/sim/fail");
          else res = await api("POST", "/api/sim/ams-change", this.simSlot === "" ? {} : { slot: Number(this.simSlot) });
          this.toast(res.message, "info");
        } catch (e) { this.toast(e.message, "error"); }
        this.simBusy = false;
      },

      // ---------------------------------------------------------------- çok renkli rozetler
      filamentUnassigned(f) { return f.is_unassigned !== undefined ? f.is_unassigned : !f.spool_id; },
      filamentChipText(f, grams) {
        const slot = f.ams_slot || (this.filamentUnassigned(f) ? "Atanmamış" : "");
        const name = [f.color_name, f.material].filter(Boolean).join(" ");
        const g = grams ? this.fmtG(grams) : "gramaj ?";
        return [slot, name, g].filter(Boolean).join(" · ");
      },
      filamentChipCls(f) {
        if (this.filamentUnassigned(f)) return "!ring-amber-400/50 !bg-amber-400/10 text-amber-100";
        if ((f.ams_slot || "").startsWith("Harici")) return "!ring-orange-400/30";
        return "";
      },
      filamentTitle(f) {
        if (this.filamentUnassigned(f)) return "Atanmamış: bu rengin gramajı henüz bir makaradan düşülmedi. Tıklayıp makara seçin.";
        const src = this.matchSourceLabel(f.match_source);
        return `${f.spool_label}${src ? " — " + src : ""}`;
      },
      refillTitle(job) {
        const ev = (job.refills || [])[0];
        if (ev) return ev.pct ? `${ev.from} → ${ev.to} (%${this.fmtNum(ev.pct, 0)})` : `${ev.from} → ${ev.to}`;
        const row = (job.filaments || []).find((f) => f.refill_from);
        return row ? `${row.refill_from} → ${row.ams_slot}` : "Auto-Refill";
      },
      refillRowText(row) {
        return row.refill_pct ? `${row.refill_from} bitti, yedek makaraya geçildi (%${this.fmtNum(row.refill_pct, 0)})` : `${row.refill_from} bitti, yedek makaraya geçildi`;
      },
      matchSourceLabel(src) {
        return { ams_mapping: "Yazıcı eşlemesi (ams_mapping)", tray: "Aktif AMS slotu", color: "Materyal + en yakın renk", manual: "Elle atandı", refill: "Auto-Refill yedek makara" }[src] || "";
      },
      externalSlots() {
        const ams = this.printer.ams || {};
        if (ams.externals && ams.externals.length) return ams.externals;
        if (ams.external) return [ams.external];
        return [{ ams_id: 255, tray_id: 0, key: "255-0", label: "Harici", tray_type: "", tray_color: "", match_status: "empty", spool: null, candidates: [], active: false, in_print: false, is_external: true }];
      },

      // ---------------------------------------------------------------- AMS slot
      openSlot(slot) { this.slotModal = { open: true, slot, filter: true }; },
      slotSpoolOptions() {
        const slot = this.slotModal.slot;
        let list = this.activeSpools();
        if (slot && this.slotModal.filter && slot.tray_type) {
          const fam = this.materialFamily(slot.tray_type);
          const f = list.filter((s) => s.material === fam);
          if (f.length) list = f;
        }
        return list;
      },
      materialFamily(t) {
        t = (t || "").toUpperCase();
        if (t.startsWith("PETG") || t.startsWith("PET")) return "PETG";
        for (const m of ["PLA", "TPU", "ABS", "ASA", "PA"]) if (t.startsWith(m)) return m;
        return "Diğer";
      },
      canCreateSpool(slot) { return !!slot.tray_type && !slot.spool && ["nomatch", "new_spool"].includes(slot.match_status); },
      async createSpoolForSlot(slot) {
        if (this.slotBusy) return;
        this.slotBusy = true;
        try {
          const r = await api("POST", `/api/ams/${slot.ams_id}/${slot.tray_id}/new-spool`);
          this.toast(r.message || "Yeni makara eklendi.", "success");
          this.slotModal.open = false;
          this.printer = await api("GET", "/api/status");
          this.loadSpools();
        } catch (e) { this.toast(e.message, "error"); }
        this.slotBusy = false;
      },
      async assignSlot(slot, spoolId) {
        try {
          await api("POST", `/api/ams/${slot.ams_id}/${slot.tray_id}/assign`, { spool_id: spoolId });
          this.toast(spoolId ? "Makara slota bağlandı." : "Slot bağlantısı kaldırıldı.", "success");
          this.slotModal.open = false;
          this.printer = await api("GET", "/api/status");
        } catch (e) { this.toast(e.message, "error"); }
      },

      // ---------------------------------------------------------------- makaralar
      openSpoolModal(sp) {
        this.spoolModal = { open: true, data: sp ? JSON.parse(JSON.stringify(sp)) : { ...emptySpool(), critical_threshold_g: this.settings.default_critical_g || 150 } };
      },
      pickColor(name, hex) { this.spoolModal.data.color_name = name; this.spoolModal.data.color_hex = hex; },
      async saveSpool() {
        const d = this.spoolModal.data;
        const body = {
          brand: d.brand || "Generic", material: d.material, color_name: d.color_name, color_hex: d.color_hex,
          initial_weight_g: Number(d.initial_weight_g), remaining_g: d.remaining_g === "" ? null : Number(d.remaining_g),
          spool_weight_g: Number(d.spool_weight_g || 0), price_per_kg: Number(d.price_per_kg || 0),
          critical_threshold_g: Number(d.critical_threshold_g || 0), notes: d.notes || "", status: d.status,
        };
        try {
          if (d.id) await api("PUT", `/api/spools/${d.id}`, body);
          else await api("POST", "/api/spools", body);
          this.toast(d.id ? "Makara güncellendi." : "Makara eklendi.", "success");
          this.spoolModal.open = false;
          this.loadSpools(); this.loadSummary();
        } catch (e) { this.toast(e.message, "error"); }
      },
      async adjustSpool(sp, sign) {
        const amount = Number(this.adjustAmount[sp.id] || 10) * sign;
        try {
          await api("POST", `/api/spools/${sp.id}/adjust`, { delta_g: amount });
          this.loadSpools(); this.loadSummary();
        } catch (e) { this.toast(e.message, "error"); }
      },
      markEmpty(sp) {
        this.confirm("Tükendi olarak işaretle", `${sp.label} makarası tükendi olarak işaretlenecek ve kalan gramaj 0 yapılacak.`, async () => {
          try { await api("POST", `/api/spools/${sp.id}/mark-empty`); this.toast("Makara tükendi olarak işaretlendi.", "success"); this.loadSpools(); this.loadSummary(); }
          catch (e) { this.toast(e.message, "error"); }
        });
      },
      deleteSpool(sp) {
        this.confirm("Makarayı sil", `${sp.label} kalıcı olarak silinecek. Baskı geçmişindeki kayıtlar korunur.`, async () => {
          try { await api("DELETE", `/api/spools/${sp.id}`); this.spoolModal.open = false; this.toast("Makara silindi.", "success"); this.loadSpools(); this.loadSummary(); }
          catch (e) { this.toast(e.message, "error"); }
        }, true);
      },

      // ---------------------------------------------------------------- baskılar
      openJob(job) {
        this.jobModal = {
          open: true, job, saving: false, suggestions: {},
          name: job.name, notes: job.notes, status: job.status, progress: job.progress,
          rows: job.filaments.map((f) => ({
            id: f.id, spool_id: f.spool_id, used_g: f.used_g, material: f.material, color_hex: f.color_hex, color_name: f.color_name,
            planned_g: f.planned_g, ams_slot: f.ams_slot, spool_label: f.spool_label, deducted_g: f.deducted_g,
            match_source: f.match_source, is_unassigned: f.is_unassigned, refill_from: f.refill_from, refill_pct: f.refill_pct,
          })),
        };
        if (job.filaments.some((f) => f.is_unassigned)) {
          api("GET", `/api/jobs/${job.id}/suggestions`).then((sg) => {
            if (this.jobModal.job && this.jobModal.job.id === job.id) this.jobModal.suggestions = sg;
          }).catch(() => {});
        }
      },
      async quickAssign(row, spoolId) {
        const m = this.jobModal;
        m.saving = true;
        try {
          const job = await api("POST", `/api/jobs/${m.job.id}/filaments/${row.id}/assign`, { spool_id: spoolId });
          const f = job.filaments.find((x) => x.id === row.id);
          this.toast(f && f.deducted_g ? `${this.fmtG(f.deducted_g)} '${f.spool_label}' makarasından düşüldü.` : "Makara atandı.", "success");
          this.openJob(job);
          this.loadJobs(); this.loadSpools(); this.loadSummary();
        } catch (e) { this.toast(e.message, "error"); }
        this.jobModal.saving = false;
      },
      openFirstUnassigned() {
        api("GET", "/api/jobs/unassigned").then((list) => {
          if (list.length) { this.tab = "history"; this.openJob(list[0]); }
        }).catch((e) => this.toast(e.message, "error"));
      },
      addJobRow() {
        this.jobModal.rows.push({ id: null, spool_id: null, used_g: 0, material: "PLA", color_hex: "#FFFFFF", planned_g: 0, ams_slot: "", spool_label: "" });
      },
      spoolOptionsFor(row) {
        const act = this.allSpools.filter((s) => s.status !== "archived" || s.id === row.spool_id);
        const same = act.filter((s) => s.material === row.material);
        const other = act.filter((s) => s.material !== row.material);
        return [...same, ...other];
      },
      async saveJob() {
        const m = this.jobModal;
        m.saving = true;
        try {
          const job = m.job;
          if (m.name !== job.name || (m.notes || "") !== (job.notes || "") ||
              (job.status !== "running" && (m.status !== job.status || Number(m.progress) !== job.progress))) {
            const body = { name: m.name, notes: m.notes || "" };
            if (job.status !== "running" && (m.status !== job.status || Number(m.progress) !== job.progress)) {
              body.status = m.status; body.progress = Number(m.progress);
            }
            await api("PUT", `/api/jobs/${job.id}`, body);
          }
          if (job.status !== "running" && m.rows.length) {
            const fresh = await api("GET", `/api/jobs/${job.id}`);
            const statusChanged = fresh.status !== job.status || fresh.progress !== job.progress;
            const items = m.rows.map((r) => {
              const orig = fresh.filaments.find((f) => f.id === r.id);
              let used = Number(r.used_g);
              // durum/ilerleme değiştiyse ve kullanıcı gramajı elle değiştirmediyse sunucu hesabını koru
              if (statusChanged && orig && Number(r.used_g) === (job.filaments.find((f) => f.id === r.id) || {}).used_g) used = orig.used_g;
              return { id: r.id, spool_id: r.spool_id ? Number(r.spool_id) : null, used_g: used, material: r.material, color_hex: r.color_hex };
            });
            await api("POST", `/api/jobs/${job.id}/assign`, { items });
          }
          this.toast("Baskı kaydı güncellendi.", "success");
          m.open = false;
          this.loadJobs(); this.loadSpools(); this.loadSummary();
        } catch (e) { this.toast(e.message, "error"); }
        m.saving = false;
      },
      canMarkCompleted(job) {
        if (!job) return false;
        if (job.status === "failed") return true;
        // Takılı kalmış 'devam ediyor' kaydı (yazıcı şu an bu baskıyı basmıyorsa)
        return job.status === "running" && !(this.printer.active_job && this.printer.active_job.id === job.id && this.isPrinting());
      },
      gramsMissing(job) {
        return job.filaments.length > 0 && job.filaments.every((f) => f.spool_id) &&
          job.filaments.some((f) => !f.planned_g && !f.used_g);
      },
      async markCompleted(job) {
        try {
          await api("POST", `/api/jobs/${job.id}/complete`);
          this.toast("Baskı %100 tamamlandı olarak işaretlendi, tam gramaj düşüldü.", "success");
          if (this.jobModal.open && this.jobModal.job && this.jobModal.job.id === job.id) this.jobModal.open = false;
          this.loadJobs(); this.loadSpools(); this.loadSummary();
        } catch (e) { this.toast(e.message, "error"); }
      },
      askDeleteJob(job) { this.deleteModal = { open: true, job, refund: job.filaments.some((f) => f.deducted_g > 0) }; },
      async deleteJob() {
        const { job, refund } = this.deleteModal;
        try {
          await api("DELETE", `/api/jobs/${job.id}?refund=${refund ? "true" : "false"}`);
          this.toast(refund ? "Baskı silindi, gramaj makaralara iade edildi." : "Baskı silindi.", "success");
          this.deleteModal.open = false; this.jobModal.open = false;
          this.loadJobs(); this.loadSpools(); this.loadSummary();
        } catch (e) { this.toast(e.message, "error"); }
      },
      openManual() {
        this.manualModal = {
          open: true,
          data: { name: "", status: "finished", progress: 100, duration_min: 60, finished_at: toLocalInput(new Date()), notes: "", filaments: [{ spool_id: null, used_g: 20 }] },
        };
      },
      async saveManual() {
        const d = this.manualModal.data;
        const body = {
          name: d.name, status: d.status, progress: Number(d.progress), duration_min: Number(d.duration_min),
          finished_at: fromLocalInput(d.finished_at), notes: d.notes,
          filaments: d.filaments.filter((f) => Number(f.used_g) > 0).map((f) => ({ spool_id: f.spool_id ? Number(f.spool_id) : null, used_g: Number(f.used_g) })),
        };
        try {
          await api("POST", "/api/jobs", body);
          this.toast("Manuel baskı eklendi.", "success");
          this.manualModal.open = false;
          this.loadJobs(); this.loadSpools(); this.loadSummary();
        } catch (e) { this.toast(e.message, "error"); }
      },
      async uploadFiles(files) {
        const list = Array.from(files || []).filter((f) => f.name.toLowerCase().endsWith(".3mf"));
        if (!list.length) { this.toast("Lütfen .3mf / .gcode.3mf dosyası seçin.", "warning"); return; }
        this.uploading = true;
        for (const f of list) {
          const fd = new FormData(); fd.append("file", f);
          try {
            const job = await api("POST", "/api/upload", fd);
            this.toast(`'${job.name}' içe aktarıldı (${this.fmtG(job.total_used_g)})${job.needs_assignment ? " — makara seçimi gerekli" : ""}.`, job.needs_assignment ? "warning" : "success");
          } catch (e) { this.toast(`${f.name}: ${e.message}`, "error"); }
        }
        this.uploading = false;
        this.loadJobs(); this.loadSpools(); this.loadSummary();
      },
      onDrop(ev) { this.dragOver = false; this.uploadFiles(ev.dataTransfer.files); },
      async syncFtps() {
        this.syncing = true;
        try {
          const r = await api("POST", "/api/sync/ftps");
          this.toast(r.message, r.error ? "error" : "success");
          this.loadJobs(); this.loadSummary();
        } catch (e) { this.toast(e.message, "error"); }
        this.syncing = false;
      },

      // ---------------------------------------------------------------- ayarlar
      async saveSettings() {
        const f = this.settingsForm;
        const body = {
          printer_ip: (f.printer_ip || "").trim(), printer_serial: (f.printer_serial || "").trim(),
          simulation_mode: !!f.simulation_mode,
          electricity_price: Number(f.electricity_price), printer_power_w: Number(f.printer_power_w),
          match_tolerance: Number(f.match_tolerance), default_critical_g: Number(f.default_critical_g),
          printer_model: f.printer_model || "", currency: (f.currency || "").trim().toUpperCase(),
        };
        if (f.access_code) body.access_code = f.access_code.trim();
        const tariffChange = this.tariffChange();
        if (tariffChange) body.reference_tariffs = tariffChange;
        try {
          const r = await api("PUT", "/api/settings", body);
          this.toast(r.notice || (r.restarted ? "Ayarlar kaydedildi, yazıcı bağlantısı yeniden başlatıldı." : "Ayarlar kaydedildi."), r.notice ? "warning" : "success");
          await this.loadSettings();
        } catch (e) { this.toast(e.message, "error"); }
      },
      async testConnection() {
        this.testing = true; this.testResult = null;
        const f = this.settingsForm;
        try {
          this.testResult = await api("POST", "/api/settings/test-connection", {
            printer_ip: f.printer_ip || null, printer_serial: f.printer_serial || null, access_code: f.access_code || null,
          });
        } catch (e) { this.toast(e.message, "error"); }
        this.testing = false;
      },
      async discoverPrinter() {
        this.discovering = true;
        const f = this.settingsForm;
        try {
          const r = await api("POST", "/api/settings/discover", {
            printer_serial: (f.printer_serial || "").trim() || null, access_code: (f.access_code || "").trim() || null,
          });
          if (r.ip) this.settingsForm.printer_ip = r.ip;
          // Adres değiştiyse bildirim sunucudan (SSE) zaten geliyor
          if (!r.changed) this.toast(r.message, r.ok ? "success" : "warning");
        } catch (e) { this.toast(e.message, "error"); }
        this.discovering = false;
      },
      // ---------------------------------------------------------------- yazıcı modeli
      // ---------------------------------------------------------------- 3D yazıcı ikonu
      printerForm() { return (this.printer.model && this.printer.model.form_factor) || "enclosed"; },
      printerIcon(cls = "w-5 h-5") {
        const svg = PRINTER_ICONS[this.printerForm()] || PRINTER_ICONS.enclosed;
        return svg.replace("<svg ", `<svg class="${cls}" `);
      },

      // ---------------------------------------------------------------- çoklu seçim
      isSelected(job) { return this.selection.some((j) => j.id === job.id); },
      toggleSelect(job) {
        this.selection = this.isSelected(job) ? this.selection.filter((j) => j.id !== job.id) : [...this.selection, job];
      },
      allVisibleSelected() { return this.jobs.length > 0 && this.jobs.every((j) => this.isSelected(j)); },
      toggleSelectAll() {
        if (this.allVisibleSelected()) {
          const visible = new Set(this.jobs.map((j) => j.id));
          this.selection = this.selection.filter((j) => !visible.has(j.id));
        } else {
          const have = new Set(this.selection.map((j) => j.id));
          this.selection = [...this.selection, ...this.jobs.filter((j) => !have.has(j.id))];
        }
      },
      clearSelection() { this.selection = []; },
      selectionTotals() {
        const sel = this.selection;
        return {
          count: sel.length,
          grams: sel.reduce((a, j) => a + this.jobGrams(j), 0),
          seconds: sel.reduce((a, j) => a + (j.duration_s || j.estimated_s || 0), 0),
          cost: sel.reduce((a, j) => a + (j.total_cost || 0), 0),
        };
      },
      jobProjects(job) {
        const ids = new Set(job.project_ids || []);
        return this.projects.filter((p) => ids.has(p.id));
      },

      // ---------------------------------------------------------------- projeler
      openAddToProject() {
        if (!this.selection.length) return;
        this.addToProjectModal = { open: true, projectId: this.projects.length ? this.projects[0].id : null, newName: "", busy: false };
      },
      async addSelectionToProject() {
        const m = this.addToProjectModal;
        const ids = this.selection.map((j) => j.id);
        m.busy = true;
        try {
          let name;
          if (m.projectId === "new" || !this.projects.length) {
            const nm = (m.newName || "").trim();
            if (!nm) { this.toast("Proje adı girin.", "error"); m.busy = false; return; }
            const p = await api("POST", "/api/projects", { name: nm, job_ids: ids, color: PROJECT_COLORS[this.projects.length % PROJECT_COLORS.length] });
            name = p.name;
          } else {
            const r = await api("POST", `/api/projects/${m.projectId}/jobs`, { job_ids: ids });
            name = r.project.name;
          }
          this.toast(`${ids.length} baskı '${name}' projesine eklendi.`, "success");
          this.addToProjectModal.open = false;
          this.clearSelection();
          this.loadProjects(); this.loadJobs();
        } catch (e) { this.toast(e.message, "error"); }
        m.busy = false;
      },
      openProjectModal(p) {
        this.projectModal = {
          open: true, saving: false,
          data: p ? {
            id: p.id, name: p.name, description: p.description, color: p.color,
            electricity_rate: p.electricity_cost_per_hour == null ? this.defaultElectricityRate() : p.electricity_cost_per_hour,
            extra_cost: p.extra_cost, markup_percent: p.markup_percent,
          } : {
            id: null, name: "", description: "", color: PROJECT_COLORS[this.projects.length % PROJECT_COLORS.length],
            electricity_rate: this.defaultElectricityRate(), extra_cost: 0, markup_percent: 0,
          },
        };
      },
      defaultElectricityRate() {
        // Ayarlar'daki güncel saatlik maliyet (güç × kWh fiyatı), input step'ine uygun 2 haneye yuvarlanır.
        const v = Number(this.settings && this.settings.electricity_hourly_cost);
        return isFinite(v) && v >= 0 ? Math.round(v * 100) / 100 : "";
      },
      async saveProject() {
        const d = this.projectModal.data;
        if (!(d.name || "").trim()) { this.toast("Proje adı girin.", "error"); return; }
        const rate = d.electricity_rate === "" || d.electricity_rate === null ? null : Number(d.electricity_rate);
        const body = {
          name: d.name.trim(), description: d.description || "", color: d.color,
          extra_cost: Number(d.extra_cost) || 0, markup_percent: Number(d.markup_percent) || 0,
        };
        this.projectModal.saving = true;
        try {
          if (d.id) {
            await api("PUT", `/api/projects/${d.id}`, rate === null ? { ...body, clear_electricity_rate: true } : { ...body, electricity_cost_per_hour: rate });
            this.toast("Proje güncellendi.", "success");
          } else {
            await api("POST", "/api/projects", { ...body, electricity_cost_per_hour: rate });
            this.toast("Proje oluşturuldu.", "success");
          }
          this.projectModal.open = false;
          this.loadProjects();
        } catch (e) { this.toast(e.message, "error"); }
        this.projectModal.saving = false;
      },
      deleteProject(p) {
        this.confirm("Projeyi sil", `'${p.name}' projesi silinecek. Baskılar ve gramaj kayıtları silinmez.`, async () => {
          try {
            await api("DELETE", `/api/projects/${p.id}`);
            if (this.openProjectId === p.id) this.openProjectId = null;
            this.toast("Proje silindi.", "success");
            this.loadProjects(); this.loadJobs();
          } catch (e) { this.toast(e.message, "error"); }
        }, true);
      },
      async loadProjectJobs(id) {
        try { const p = await api("GET", `/api/projects/${id}`); this.projectJobs = { ...this.projectJobs, [id]: p.jobs }; }
        catch (e) { /* proje silinmiş olabilir */ }
      },
      toggleProject(p) {
        this.openProjectId = this.openProjectId === p.id ? null : p.id;
        if (this.openProjectId) this.loadProjectJobs(p.id);
      },
      async removeFromProject(p, job) {
        try {
          await api("DELETE", `/api/projects/${p.id}/jobs/${job.id}`);
          this.toast("Baskı projeden çıkarıldı.", "success");
          this.loadProjects(); this.loadJobs();
        } catch (e) { this.toast(e.message, "error"); }
      },
      // ---------------------------------------------------------------- elektrik referansı
      formCurrency() { return ((this.settingsForm.currency || "").trim().toUpperCase()) || this.currencyCode(); },
      tariffFor(code) {
        const v = (this.settings.reference_tariffs || {})[(code || "").toUpperCase()];
        return v == null ? "" : v;
      },
      tariffChange() {
        // Referans tarife yalnızca değiştiyse kaydedilir; boş bırakılırsa varsayılana döner.
        const code = this.formCurrency();
        const raw = this.settingsForm.reference_tariff;
        const custom = (this.settings.reference_tariffs_custom || {})[code];
        if (raw === "" || raw === null || raw === undefined) return custom != null ? { [code]: null } : null;
        const v = Number(raw);
        if (!isFinite(v) || v < 0 || v === Number(this.tariffFor(code))) return null;
        return { [code]: v };
      },
      onCurrencyInput() { this.settingsForm.reference_tariff = this.tariffFor(this.formCurrency()); },
      hourlyCost(watts, price) { return Math.max(0, Number(watts) || 0) / 1000 * Math.max(0, Number(price) || 0); },
      formHourlyCost() { return this.hourlyCost(this.settingsForm.printer_power_w, this.settingsForm.electricity_price); },
      hourlyLabel(v) { return `~${this.fmtTL(v)} / saat`; },
      async suggestEnergy() {
        const code = this.formCurrency();
        try {
          const r = await api("GET", "/api/settings/energy-suggestion?currency=" + encodeURIComponent(code));
          this.settingsForm.printer_power_w = r.avg_watts;
          const ref = this.settingsForm.reference_tariff !== "" && this.settingsForm.reference_tariff != null
            ? Number(this.settingsForm.reference_tariff) : r.price_per_kwh;
          if (ref == null) {
            this.toast(`${code} için referans tarife yok; kWh fiyatını kendiniz girin.`, "warning");
          } else {
            this.settingsForm.electricity_price = ref;
            this.settingsForm.reference_tariff = ref;
          }
          const model = r.model_name || "Bilinmeyen model";
          this.toast(`${model}: ${r.avg_watts} W önerildi (${this.hourlyLabel(this.formHourlyCost())}). Kaydetmeyi unutmayın.`, "info");
        } catch (e) { this.toast(e.message, "error"); }
      },
      nozzleLabel(n) {
        return { right: "Sağ nozul", left: "Sol nozul", both: "İki nozul (Track Switch)" }[n] || "";
      },
      globalRateLabel() {
        return `Genel ayar (${this.fmtTL(this.settings.electricity_hourly_cost || 0)}/saat)`;
      },

      // ---------------------------------------------------------------- projeye baskı ekle (kart)
      async openProjectAddJobs(p) {
        this.projectAddJobs = { open: true, project: p, jobs: [], picked: [], q: "", loading: true, busy: false };
        try {
          const jobs = await api("GET", "/api/jobs?limit=5000");
          this.projectAddJobs.jobs = jobs.filter((j) => j.status !== "running");
        } catch (e) { this.toast(e.message, "error"); }
        this.projectAddJobs.loading = false;
      },
      pickerJobs() {
        const m = this.projectAddJobs;
        const q = (m.q || "").trim().toLocaleLowerCase(LOCALE);
        if (!q) return m.jobs;
        return m.jobs.filter((j) => [j.name, j.file_name, j.notes].some((v) => (v || "").toLocaleLowerCase(LOCALE).includes(q)));
      },
      inProject(job, p) { return (job.project_ids || []).includes(p.id); },
      otherProjects(job) {
        const pid = this.projectAddJobs.project ? this.projectAddJobs.project.id : null;
        return this.jobProjects(job).filter((p) => p.id !== pid);
      },
      isPicked(job) { return this.projectAddJobs.picked.includes(job.id); },
      togglePick(job) {
        if (this.inProject(job, this.projectAddJobs.project)) return;
        const m = this.projectAddJobs;
        m.picked = this.isPicked(job) ? m.picked.filter((id) => id !== job.id) : [...m.picked, job.id];
      },
      pickedTotals() {
        const m = this.projectAddJobs;
        const sel = m.jobs.filter((j) => m.picked.includes(j.id));
        return { count: sel.length, grams: sel.reduce((a, j) => a + this.jobGrams(j), 0), cost: sel.reduce((a, j) => a + (j.total_cost || 0), 0) };
      },
      async addPickedToProject() {
        const m = this.projectAddJobs;
        if (!m.picked.length || m.busy) return;
        m.busy = true;
        try {
          const r = await api("POST", `/api/projects/${m.project.id}/jobs`, { job_ids: m.picked });
          // kartı anında güncelle (SSE beklemeden)
          this.projects = this.projects.map((p) => (p.id === r.project.id ? { ...p, ...r.project } : p));
          if (this.openProjectId === r.project.id) this.projectJobs = { ...this.projectJobs, [r.project.id]: r.project.jobs };
          this.toast(`${r.added.length} baskı '${r.project.name}' projesine eklendi.`, "success");
          m.open = false;
          this.loadProjects(); this.loadJobs();
        } catch (e) { this.toast(e.message, "error"); }
        m.busy = false;
      },

      electricityNote(p) {
        return p.electricity_cost_per_hour == null
          ? "genel ayar"
          : `${this.fmtTL(p.electricity_cost_per_hour)}/sa`;
      },

      printerTitle() {
        const m = this.printer.model || {};
        return m.display_name || "Yazıcı";
      },
      modelSourceText(src) {
        return { manual: "elle seçildi", printer: "yazıcıdan tespit edildi", cloud: "Bambu Cloud'dan", serial: "seri numarasından tahmin", simulation: "simülasyon" }[src] || "";
      },
      nozzleList() {
        const n = this.printer.nozzles || [];
        if (n.length) return n;
        return [{ id: 0, label: "main", temp: this.printer.nozzle, target: this.printer.nozzle_target, active: true }];
      },
      nozzleLabel(n) { return { right: "Sağ Nozul", left: "Sol Nozul" }[n.label] || "Nozul"; },
      setLang(l) { I18N.setLang(l); },

      // ---------------------------------------------------------------- ilk kurulum sihirbazı
      async wizardCurrency(value) {
        const code = (value || "").trim().toUpperCase();
        if (!/^[A-Z]{3}$/.test(code)) { this.toast("3 harfli ISO para birimi kodu girin (ör. TRY, USD, EUR).", "warning"); return; }
        try {
          this.settings = { ...this.settings, ...(await api("PUT", "/api/settings", { currency: code })) };
          this.loadSpools(); this.loadJobs(); this.loadSummary(); this.loadCost(); this.loadProjects();
        } catch (e) { this.toast(e.message, "error"); }
      },
      wizardGo(step) {
        this.wizard.step = step;
        if (step === "cloud" && this.settings.cloud_logged_in) this.loadCloudDevices();
      },
      async wizardFinish(simulation) {
        this.wizard.busy = true;
        try {
          const body = { onboarding_done: true };
          if (simulation) body.simulation_mode = true;
          await api("PUT", "/api/settings", body);
          this.wizard.open = false;
          await this.loadSettings();
          if (simulation) this.toast("Simülasyon modu açık. Gerçek yazıcıyı istediğiniz zaman Ayarlar'dan bağlayabilirsiniz.", "info");
        } catch (e) { this.toast(e.message, "error"); }
        this.wizard.busy = false;
      },
      async wizardSaveLan() {
        const f = this.settingsForm;
        if (!(f.printer_ip || "").trim() || !(f.printer_serial || "").trim() || !(f.access_code || "").trim()) {
          this.toast("IP, Seri Numarası ve Access Code alanlarının hepsi gerekli.", "warning"); return;
        }
        this.wizard.busy = true;
        try {
          await api("PUT", "/api/settings", {
            printer_ip: f.printer_ip.trim(), printer_serial: f.printer_serial.trim(), access_code: f.access_code.trim(),
            simulation_mode: false, onboarding_done: true,
          });
          this.wizard.open = false;
          await this.loadSettings();
          this.toast("Yazıcı kaydedildi, bağlanılıyor…", "success");
        } catch (e) { this.toast(e.message, "error"); }
        this.wizard.busy = false;
      },
      async loadCloudDevices() {
        try { this.cloudDevices = (await api("GET", "/api/cloud/devices")).devices; }
        catch (e) { this.cloudDevices = []; this.toast(e.message, "error"); }
      },
      async selectCloudDevice(serial) {
        this.wizard.busy = true;
        try {
          const r = await api("POST", "/api/cloud/select-device", { serial });
          if (r.settings) this.settings = { ...this.settings, ...r.settings };
          this.toast(r.message, "success");
          this.wizard.open = false;
          await this.loadSettings();
        } catch (e) { this.toast(e.message, "error"); }
        this.wizard.busy = false;
      },

      // ---------------------------------------------------------------- Bambu Cloud
      async cloudLogin() {
        const f = this.cloudForm;
        if (!f.email.trim() || !f.password) { this.toast("E-posta ve şifre gerekli.", "warning"); return; }
        this.cloudBusy = true;
        try {
          const r = await api("POST", "/api/cloud/login", { email: f.email.trim(), password: f.password });
          f.password = "";
          if (r.status === "ok") { this.cloudDone(r); }
          else { this.cloudStep = "code"; this.cloudKind = r.status; f.code = ""; this.toast(r.message, "info"); }
        } catch (e) { this.toast(e.message, "error"); }
        this.cloudBusy = false;
      },
      async cloudVerify() {
        const code = (this.cloudForm.code || "").trim();
        if (!code) { this.toast("Doğrulama kodunu girin.", "warning"); return; }
        this.cloudBusy = true;
        try { this.cloudDone(await api("POST", "/api/cloud/verify", { code })); }
        catch (e) { this.toast(e.message, "error"); }
        this.cloudBusy = false;
      },
      async cloudResend() {
        this.cloudBusy = true;
        try { const r = await api("POST", "/api/cloud/resend-code"); this.toast(r.message, "info"); }
        catch (e) { this.toast(e.message, "error"); }
        this.cloudBusy = false;
      },
      cloudCancel() { this.cloudStep = "login"; this.cloudKind = ""; this.cloudForm.code = ""; this.cloudForm.password = ""; },
      cloudDone(r) {
        this.cloudCancel();
        this.cloudForm.email = "";
        if (r.settings) this.settings = { ...this.settings, ...r.settings };
        this.toast(r.message, "success");
        this.loadCloudDevices();
      },
      cloudLogout() {
        this.confirm("Bambu Cloud'dan çıkış", "Kayıtlı oturum token'ı silinecek. Ev ağı dışındayken yazıcı takibi duracak; makaralarınız ve geçmişiniz korunur.", async () => {
          try { const r = await api("POST", "/api/cloud/logout"); if (r.settings) this.settings = { ...this.settings, ...r.settings }; this.toast(r.message, "success"); }
          catch (e) { this.toast(e.message, "error"); }
        }, true);
      },
      async syncCloud() {
        this.cloudSyncing = true;
        try {
          const r = await api("POST", "/api/sync/cloud");
          this.toast(r.message, r.error ? "error" : "success");
          this.loadJobs(); this.loadSummary();
        } catch (e) { this.toast(e.message, "error"); }
        this.cloudSyncing = false;
      },
      clearSamples() {
        this.confirm("Örnek verileri temizle", "Örnek makaralar, örnek baskı geçmişi ve simülasyonda oluşan baskılar silinecek. Kendi eklediğiniz veriler korunur.", async () => {
          try { const r = await api("POST", "/api/sample-data/clear"); this.toast(r.message, "success"); this.loadSpools(); this.loadJobs(); this.loadSummary(); }
          catch (e) { this.toast(e.message, "error"); }
        }, true);
      },
      confirm(title, message, action, danger = false) { this.confirmModal = { open: true, title, message, action, danger }; },
      async runConfirm() { const a = this.confirmModal.action; this.confirmModal.open = false; if (a) await a(); },

      // ---------------------------------------------------------------- grafikler
      async loadCharts() {
        if (!window.Chart) return;
        let d;
        try { d = await api("GET", "/api/stats/charts"); } catch (e) { this.toast(e.message, "error"); return; }
        if (d.month_keys) {
          // Ay adları arayüz dilinde: "Ara 26" / "Dec 26"
          d.labels = d.month_keys.map((k) => new Date(`${k}-15T12:00:00Z`).toLocaleDateString(LOCALE, { month: "short", year: "2-digit", timeZone: "UTC" }));
        }
        d.material_labels = (d.material_labels || []).map((m) => t(m));
        Chart.defaults.color = "#9ca3af";
        Chart.defaults.borderColor = "rgba(255,255,255,0.06)";
        Chart.defaults.font.family = "Inter, ui-sans-serif, system-ui";
        const make = (id, cfg) => {
          const el = document.getElementById(id);
          if (!el) return;
          if (charts[id]) charts[id].destroy();
          charts[id] = new Chart(el, cfg);
        };
        const matColors = { PLA: "#00AE42", PETG: "#3B82F6", TPU: "#F59E0B", ABS: "#EF4444", ASA: "#A855F7", PA: "#14B8A6", "Diğer": "#71717A" };
        const commonOpts = { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } } };
        make("chartGrams", {
          type: "bar",
          data: { labels: d.labels, datasets: [{ label: t("Filament (g)"), data: d.monthly_grams, backgroundColor: "rgba(0,174,66,0.75)", borderRadius: 6, maxBarThickness: 36 }] },
          options: { ...commonOpts, scales: { y: { beginAtZero: true, ticks: { callback: (v) => v + " g" } }, x: { grid: { display: false } } } },
        });
        make("chartMaterial", {
          type: "doughnut",
          data: { labels: d.material_labels, datasets: [{ data: d.material_grams, backgroundColor: d.material_labels.map((m) => matColors[m] || "#71717A"), borderWidth: 0 }] },
          options: { responsive: true, maintainAspectRatio: false, cutout: "65%", plugins: { legend: { position: "bottom" }, tooltip: { callbacks: { label: (c) => ` ${c.label}: ${c.parsed.toLocaleString(LOCALE)} g` } } } },
        });
        make("chartSuccess", {
          type: "bar",
          data: {
            labels: d.labels,
            datasets: [
              { label: t("Tamamlandı"), data: d.monthly_success, backgroundColor: "rgba(16,185,129,0.8)", borderRadius: 4, stack: "s" },
              { label: t("İptal"), data: d.monthly_failed, backgroundColor: "rgba(239,68,68,0.8)", borderRadius: 4, stack: "s" },
            ],
          },
          options: { ...commonOpts, plugins: { legend: { display: true, position: "bottom" } }, scales: { y: { beginAtZero: true, stacked: true, ticks: { precision: 0 } }, x: { stacked: true, grid: { display: false } } } },
        });
        make("chartCost", {
          type: "line",
          data: { labels: d.labels, datasets: [{ label: `${t("Harcama")} (${this.currencyCode()})`, data: d.monthly_cost, borderColor: "#F59E0B", backgroundColor: "rgba(245,158,11,0.15)", fill: true, tension: 0.35, pointRadius: 3 }] },
          options: { ...commonOpts, scales: { y: { beginAtZero: true, ticks: { callback: (v) => this.fmtTL(v) } }, x: { grid: { display: false } } } },
        });
        this.chartTotals = { success: d.success, failed: d.failed };
      },
      chartTotals: { success: 0, failed: 0 },
      successRate() {
        const t = this.chartTotals.success + this.chartTotals.failed;
        return t ? Math.round((this.chartTotals.success / t) * 100) : 0;
      },
    };
  };
})();
