// The HUD in the user's language. The page is written in English; Jarvis puts the translations for the
// chosen language in window.JARVIS.ui when it serves the page (src/jarvis/languages/ui/<code>.json, read at
// startup). This translates the page as it's drawn and everything added later (lists, toasts, tiles):
//   text:      an exact piece of on-screen text -> its translation ("Microphone": "Micrófono")
//   templates: text with parts that change, {} for each part ("{} MIN AGO": "HACE {} MIN"); {1} {2} reorder them
// Text nodes and the title / placeholder / aria-label attributes are matched whole (spaces around them kept).
// What the user or Jarvis wrote (replies, text messages, file names, names in lists) is never translated.
(() => {
  "use strict";
  const ui = (window.JARVIS && window.JARVIS.ui) || {};
  const text = new Map(Object.entries(ui.text || {}));
  const esc = (s) => s.replace(/[.*+?^$()|[\]\\]/g, "\\$&");
  const templates = Object.entries(ui.templates || {}).map(([en, tr]) => ({
    re: new RegExp("^" + en.split("{}").map(esc).join("(.*?)") + "$"),      // a part may be empty ("column{}")
    tr,
  }));

  function translate(s) {
    const t = text.get(s);
    if (t !== undefined) return t;
    const q = /^([“"«])([^“”"«»]+)([”"»])$/.exec(s);        // a quoted phrase: “Wrap up my day”
    if (q) { const inner = translate(q[2]); return inner === null ? null : q[1] + inner + q[3]; }
    if (!templates.length || !/[A-Za-z]{2}/.test(s)) return null;
    for (const { re, tr } of templates) {
      const m = re.exec(s);
      if (!m) continue;
      const parts = m.slice(1).map((p) => translate(p) ?? p);      // "MIN AGO" inside a part, etc.
      let n = 0;
      return tr.replace(/\{(\d*)\}/g, (_, i) => (i ? parts[+i - 1] : parts[n++]) ?? "");
    }
    return null;
  }

  // The page has the assistant's name and wake word filled in ("Start Friday"); the file keeps them as
  // placeholders ("Start __JARVIS_NAME__"). Try the text as it is, then with the placeholders back.
  const J0 = window.JARVIS || {};
  const names = [[J0.wake, "__JARVIS_WAKE__"], [J0.name, "__JARVIS_NAME__"]]
    .filter(([v]) => v && typeof v === "string" && !v.startsWith("__"))
    .flatMap(([v, ph]) => [[v.toUpperCase(), ph.replace(/__$/, "_UP__")], [v, ph]]);
  function tr(s) {
    const t = translate(s);
    if (t !== null || !names.length) return t;
    let k = s, hit = false;
    for (const [v, ph] of names) if (k.includes(v)) { k = k.split(v).join(ph); hit = true; }
    if (!hit) return null;
    const out = translate(k);
    if (out === null) return null;
    let r = out;
    for (const [v, ph] of names) r = r.split(ph).join(v);
    return r;
  }

  // a node to leave alone: what someone wrote, code, and editable text
  // (device names on HOME, file and folder names on FILESYSTEM: a folder called "Tools" stays "Tools")
  const KEEP = '.msg .body, .txt-body, .who b, .who small, .hc-name, td.nm, .ff-dir, #view-fs svg text, '
    + 'code, pre, textarea, script, style, [translate="no"], [contenteditable]';
  const done = new WeakMap();                // node -> the translation it was given (don't translate it twice)
  const ATTRS = ["title", "placeholder", "aria-label"];

  function doText(node) {
    const v = node.nodeValue;
    if (!v || done.get(node) === v) return;
    const s = v.trim();
    if (!s || s.length > 400) return;
    const p = node.parentElement;
    if (p && p.closest(KEEP)) return;
    const t = tr(s);
    if (t === null || t === s) return;
    const out = v.replace(s, t);
    done.set(node, out);
    node.nodeValue = out;
  }
  function doAttrs(el) {
    if (el.closest(KEEP)) return;
    for (const a of ATTRS) {
      const v = el.getAttribute(a);
      if (!v) continue;
      const key = "@" + a;
      if (done.get(el) && done.get(el)[key] === v) continue;
      const t = tr(v.trim());
      if (t === null || t === v) continue;
      const seen = done.get(el) || {};
      seen[key] = t;
      done.set(el, seen);
      el.setAttribute(a, t);
    }
  }
  function walk(root) {
    if (root.nodeType === 3) { doText(root); return; }
    if (root.nodeType !== 1) return;
    doAttrs(root);
    const tw = document.createTreeWalker(root, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
    for (let n = tw.nextNode(); n; n = tw.nextNode()) (n.nodeType === 3 ? doText : doAttrs)(n);
  }

  const J = window.JARVIS || (window.JARVIS = {});
  J.uiLang = ui.lang || "en";
  J.t = (s) => tr(s) ?? s;          // for scripts that build text themselves (confirm boxes, alerts)
  if (!text.size && !templates.length) return;          // English: nothing to do
  document.documentElement.lang = J.uiLang;
  // the browser's own boxes say what the page asks
  for (const f of ["alert", "confirm", "prompt"]) {
    const orig = window[f].bind(window);
    window[f] = (msg, ...rest) => orig(typeof msg === "string" ? J.t(msg) : msg, ...rest);
  }
  new MutationObserver((muts) => {
    for (const m of muts) {
      if (m.type === "characterData") doText(m.target);
      else if (m.type === "attributes") doAttrs(m.target);
      else m.addedNodes.forEach(walk);
    }
  }).observe(document.documentElement, { subtree: true, childList: true, characterData: true,
    attributes: true, attributeFilter: ATTRS });
  document.addEventListener("DOMContentLoaded", () => walk(document.body));
})();
