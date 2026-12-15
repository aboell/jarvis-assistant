// Checks i18n.js's translate() against a language's ui file. Run: node tests/i18n_check.js es
// (tests/test_ui_text.py runs it when node is installed.)
const fs = require("fs");
const path = require("path");
const code = process.argv[2] || "es";
const ui = JSON.parse(fs.readFileSync(path.join(__dirname, "..", "src", "jarvis", "languages", "ui", `${code}.json`), "utf8"));
global.window = { JARVIS: { name: "Friday", wake: "Hey Friday", ui: { lang: code, text: ui.text, templates: ui.templates } },
  alert() {}, confirm() {}, prompt() {} };
global.document = { documentElement: {}, addEventListener() {}, createTreeWalker() {} };
global.MutationObserver = class { observe() {} };
global.NodeFilter = { SHOW_TEXT: 4, SHOW_ELEMENT: 1 };
eval(fs.readFileSync(path.join(__dirname, "..", "src", "jarvis", "web", "static", "i18n.js"), "utf8"));
const t = window.JARVIS.t;
const cases = JSON.parse(process.argv[3] || "[]");
let bad = 0;
for (const [en, want] of cases) {
  const got = t(en);
  if (got !== want) { bad++; console.log(`FAIL ${JSON.stringify(en)} -> ${JSON.stringify(got)} (want ${JSON.stringify(want)})`); }
}
// every template compiles and gives back as many parts as it has
for (const en of Object.keys(ui.templates)) {
  const sample = en.split("{}").join("7");
  if (t(sample) === sample && en.split("{}").join("") !== "") { bad++; console.log(`FAIL template doesn't match itself: ${en}`); }
}
console.log(bad ? `${bad} failed` : "ok");
process.exit(bad ? 1 : 0);
