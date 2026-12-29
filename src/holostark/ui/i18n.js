// Only the interface is localized. Model output, messages and user input stay literal.
import {englishMessage} from "./system-messages.js";

const key = "holostark.language";
const listeners = new Set();
const bindings = new WeakMap();
let current = "ru";
try {
  if (typeof document !== "undefined" && localStorage.getItem(key) === "en") current = "en";
} catch {} // Private browsing can disable storage.

export const language = () => current;
export const locale = () => current === "en" ? "en-US" : "ru-RU";
export const t = (ru, en) => current === "en" ? en : ru;
export const serverMessage = text => current === "en" ? englishMessage(text) : text;

export function onLanguageChange(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

function show(node, attribute, value) {
  if (attribute) node.setAttribute(attribute, value);
  else node.textContent = value;
}

// A node owns its bindings. Rebinding a live status replaces the previous
// formatter, and removing a row lets the browser collect its formatters.
export function bind(node, render, attribute = "") {
  if (!bindings.has(node)) {
    bindings.set(node, new Map());
    node.setAttribute?.("data-i18n", "");
  }
  bindings.get(node).set(attribute, render);
  show(node, attribute, render());
  return node;
}

export function label(node, ru, en, attribute) {
  return bind(node, () => t(ru, en), attribute);
}

const attributes = ["aria-label", "aria-description", "title", "placeholder", "alt", "value"];
const selector = ["[data-en]", "[data-i18n]", ...attributes.map(name => "[data-en-" + name + "]")].join(",");
const originals = new WeakMap();

export function localize(root) {
  for (const node of root.querySelectorAll(selector)) {
    const dynamic = bindings.get(node);
    if (!originals.has(node)) {
      const fields = [];
      // Keep icons, counters and form controls intact. Mark one text node per label.
      if (node.hasAttribute("data-en")) {
        const part = [...node.childNodes].find(n => n.nodeType === 3 && n.data.trim());
        if (part) {
          const ru = part.data;
          const en = ru.replace(ru.trim(), () => node.getAttribute("data-en"));
          fields.push(() => { part.data = t(ru, en); });
        }
      }
      for (const name of attributes) {
        const en = node.getAttribute("data-en-" + name);
        if (en === null) continue;
        const ru = node.getAttribute(name);
        fields.push(() => node.setAttribute(name, t(ru, en)));
      }
      originals.set(node, fields);
    }
    for (const update of originals.get(node)) update();
    if (dynamic) for (const [attribute, render] of dynamic) show(node, attribute, render());
  }
}

function refresh() {
  if (typeof document === "undefined" || !document.documentElement) return;
  document.documentElement.lang = current;
  localize(document);
  for (const button of document.querySelectorAll("[data-language]")) {
    button.setAttribute("aria-pressed", String(button.dataset.language === current));
  }
}

export function setLanguage(next, persist = true) {
  if (!["ru", "en"].includes(next) || next === current) return;
  current = next;
  if (persist) {
    try { localStorage.setItem(key, next); } catch {}
  }
  refresh();
  for (const listener of listeners) listener(next);
}

if (typeof document !== "undefined" && document.documentElement) {
  refresh();
  for (const button of document.querySelectorAll("[data-language]")) {
    button.addEventListener("click", () => setLanguage(button.dataset.language));
  }
  window.addEventListener("storage", event => {
    if (event.key === key || event.key === null) setLanguage(event.newValue ?? "ru", false);
  });
}
