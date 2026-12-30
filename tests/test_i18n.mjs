import {test} from "node:test";
import assert from "node:assert/strict";
import {language, locale, t, setLanguage, serverMessage, label, bind, localize, onLanguageChange} from "../src/holostark/ui/i18n.js";

function element(attributes = {}, ...childNodes) {
  return {
    childNodes,
    getAttribute: name => attributes[name] ?? null,
    setAttribute: (name, value) => { attributes[name] = value; },
    hasAttribute: name => name in attributes
  };
}

test("only explicit interface labels change, preserving icons, counters and the draft", () => {
  const icon = {nodeType:1}, name = {nodeType:3, data:" Экран "}, badge = {nodeType:1, textContent:"4"};
  const nav = element({"data-en":"Screen"}, icon, name, badge);
  const input = element({placeholder:"Ответ", "data-en-placeholder":"Reply",
    "aria-label":"Ваш ответ", "data-en-aria-label":"Your reply"});
  input.value = "Экран";
  const root = {querySelectorAll:() => [nav, input]};
  const off = onLanguageChange(() => localize(root));
  try {
    localize(root);
    for (const next of ["en", "ru", "en"]) {
      setLanguage(next);
      assert.equal(name.data, next === "en" ? " Screen " : " Экран ");
      assert.equal(nav.childNodes[0], icon);
      assert.equal(nav.childNodes[2], badge);
      assert.equal(badge.textContent, "4");
      assert.equal(input.value, "Экран");
      assert.equal(input.getAttribute("placeholder"), next === "en" ? "Reply" : "Ответ");
      assert.equal(input.getAttribute("aria-label"), next === "en" ? "Your reply" : "Ваш ответ");
    }
  } finally { off(); setLanguage("ru"); }
});

test("rebinding a live label replaces its formatter and keeps the tooltip independent", () => {
  const node = element();
  label(node, "Первый", "First");
  const count = 9;
  bind(node, () => t("Шаг ", "Step ") + count);
  label(node, "История", "History", "title");
  const root = {querySelectorAll:() => [node]};
  const off = onLanguageChange(() => localize(root));
  try {
    setLanguage("en");
    assert.equal(node.textContent, "Step 9");
    assert.equal(node.getAttribute("title"), "History");
    assert.equal(locale(), "en-US");
    assert.equal(serverMessage("Профиль заполнен."), "Your voice profile is full.");
    assert.equal(serverMessage("Проекты не загрузились. Обновите страницу."), "Couldn’t load projects. Reload the page.");
    assert.equal(serverMessage("Слишком коротко. Говорите хотя бы 2.5 с."), "Too short. Speak for at least 2.5 s.");
    assert.equal(serverMessage("literal <b>Текст</b>"), "literal <b>Текст</b>");
    off();
    setLanguage("ru");
    assert.equal(locale(), "ru-RU");
    assert.equal(node.textContent, "Step 9");
  } finally { off(); setLanguage("ru"); }
});

test("the header shares a validated preference between tabs and stays usable without storage", async t => {
  const events = {}, saved = new Map([["holostark.language","en"]]);
  const buttons = ["en","ru"].map(code => ({
    ...element(), dataset:{language:code}, addEventListener(name, fn) { this[name] = fn; }
  }));
  const restore = new Map();
  const stub = (name, value) => {
    restore.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
    Object.defineProperty(globalThis, name, {value, configurable:true});
  };
  t.after(() => {
    for (const [name, descriptor] of restore) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete globalThis[name];
    }
  });
  const doc = {documentElement:{}, querySelectorAll: key => key === "[data-language]" ? buttons : []};
  stub("document", doc);
  stub("window", {addEventListener:(name, fn) => { events[name] = fn; }});
  const storage = {getItem:k => saved.get(k), setItem:(k,v) => saved.set(k,v)};
  stub("localStorage", storage);
  await import("../src/holostark/ui/i18n.js?header");
  assert.equal(doc.documentElement.lang, "en");
  assert.equal(buttons[0].getAttribute("aria-pressed"), "true");
  buttons[1].click();
  assert.equal(saved.get("holostark.language"), "ru");
  assert.equal(buttons[1].getAttribute("aria-pressed"), "true");
  events.storage({key:"holostark.language", newValue:"xx"});
  assert.equal(doc.documentElement.lang, "ru");
  events.storage({key:"holostark.language", newValue:"en"});
  assert.equal(doc.documentElement.lang, "en");
  assert.equal(saved.get("holostark.language"), "ru");
  storage.getItem = storage.setItem = () => { throw Error("blocked"); };
  const isolated = await import("../src/holostark/ui/i18n.js?blocked");
  assert.equal(isolated.language(), "ru");
  buttons[0].click();
  assert.equal(doc.documentElement.lang, "en");
  assert.equal(language(), "ru");
});
