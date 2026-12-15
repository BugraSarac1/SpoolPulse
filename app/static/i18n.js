/* SpoolPulse — lightweight i18n (TR source text, EN translation).
 *
 * The UI is written in Turkish. When English is selected, every text node and the
 * placeholder / title / alt / aria-label attributes are translated through a dictionary
 * (/static/i18n/en.json): exact strings first, then regex patterns for dynamic text
 * ("3 atanmamış baskı var" -> "3 unassigned prints"). A MutationObserver keeps
 * translating whatever Alpine.js renders later, including toasts coming from the server.
 *
 * Default language: saved choice (localStorage) or the browser language (tr* -> TR, else EN).
 */
(function () {
  "use strict";

  const STORAGE_KEY = "bambu-tracker-lang"; // kept from the original (Bambu Tracker) name so saved choices survive
  const SUPPORTED = ["tr", "en"];
  const ATTRS = ["placeholder", "title", "alt", "aria-label"];

  function detectLang() {
    try {
      const saved = localStorage.getItem(STORAGE_KEY);
      if (SUPPORTED.includes(saved)) return saved;
    } catch (e) { /* private mode */ }
    const langs = navigator.languages && navigator.languages.length ? navigator.languages : [navigator.language || "en"];
    return String(langs[0] || "en").toLowerCase().startsWith("tr") ? "tr" : "en";
  }

  const lang = detectLang();
  let exact = {};
  let patterns = []; // [RegExp, replacement]
  let ready = lang === "tr";

  const norm = (s) => s.replace(/\s+/g, " ").trim();

  function translate(text) {
    if (lang === "tr" || text == null) return text;
    const s = String(text);
    const key = norm(s);
    if (!key || !/[A-Za-zÇĞİÖŞÜçğıöşü]/.test(key)) return s;
    let out = exact[key];
    if (out === undefined) {
      for (const [re, rep] of patterns) {
        if (re.test(key)) {
          out = key.replace(re, (...m) => rep.replace(/\$(\d)/g, (_, i) => translate(m[Number(i)] || "")));
          break;
        }
      }
    }
    if (out === undefined) return s;
    // keep the surrounding whitespace of the original text node
    const lead = s.match(/^\s*/)[0];
    const trail = s.match(/\s*$/)[0];
    return lead + out + trail;
  }

  function translateNode(node) {
    if (lang === "tr" || !ready) return;
    if (node.nodeType === 3) {
      const p = node.parentNode;
      if (p && (p.nodeName === "SCRIPT" || p.nodeName === "STYLE")) return;
      const t = translate(node.nodeValue);
      if (t !== node.nodeValue) node.nodeValue = t;
      return;
    }
    if (node.nodeType !== 1) return;
    if (node.nodeName === "SCRIPT" || node.nodeName === "STYLE" || node.hasAttribute("data-no-i18n")) return;
    for (const a of ATTRS) {
      if (node.hasAttribute(a)) {
        const v = node.getAttribute(a);
        const t = translate(v);
        if (t !== v) node.setAttribute(a, t);
      }
    }
    for (const child of node.childNodes) translateNode(child);
  }

  function observe() {
    translateNode(document.body);
    document.title = translate(document.title);
    new MutationObserver((muts) => {
      for (const m of muts) {
        if (m.type === "characterData") translateNode(m.target);
        else if (m.type === "attributes") translateNode(m.target);
        else for (const n of m.addedNodes) translateNode(n);
      }
    }).observe(document.body, {
      subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ATTRS,
    });
  }

  async function load() {
    if (lang === "tr") return;
    try {
      const res = await fetch("/static/i18n/en.json", { cache: "no-cache" });
      const data = await res.json();
      exact = {};
      for (const [k, v] of Object.entries(data.strings || {})) exact[norm(k)] = v;
      patterns = (data.patterns || []).map(([re, rep]) => [new RegExp(`^${re}$`, "u"), rep]);
    } catch (e) {
      console.warn("i18n: English dictionary could not be loaded", e);
    }
    ready = true;
    if (document.body) observe();
    else document.addEventListener("DOMContentLoaded", observe);
  }

  document.documentElement.lang = lang;
  window.I18N = {
    lang,
    locale: lang === "tr" ? "tr-TR" : "en-US",
    loaded: load(),
    t: translate,
    setLang(next) {
      if (!SUPPORTED.includes(next) || next === lang) return;
      try { localStorage.setItem(STORAGE_KEY, next); } catch (e) { /* ignore */ }
      location.reload();
    },
  };
  window.t = translate;
})();
