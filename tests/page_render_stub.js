/* 页面渲染桩：在没有浏览器/jsdom 的环境里把 pages/manage/app.js 真跑一遍。
 *
 * 目的（对应「桩契约」门禁）：证明 app.js 在真实 DOM 形状下能跑通、能渲染出
 * 缩略图（img.src 是 thumb 返回的 data URI）、能按 textContent 转义菜品名，
 * 而不是只做「文件里有这个字符串」的静态检查。
 *
 * 用法： node tests/page_render_stub.js <plugin_dir>
 * 输出： 一行 JSON（python 侧解析断言）。任何异常都以 exit 1 + 错误信息返回。
 */
"use strict";

const fs = require("fs");
const path = require("path");

const pluginDir = process.argv[2] || path.resolve(__dirname, "..");
const pageDir = path.join(pluginDir, "pages", "manage");
const htmlText = fs.readFileSync(path.join(pageDir, "index.html"), "utf8");
const appPath = path.join(pageDir, "app.js");

// ----------------------------------------------------------------- 极简 DOM

class ClassList {
  constructor(el) {
    this.el = el;
    this.set = new Set();
  }
  _sync() {
    this.el._className = Array.from(this.set).join(" ");
  }
  add(name) {
    this.set.add(name);
    this._sync();
  }
  remove(name) {
    this.set.delete(name);
    this._sync();
  }
  contains(name) {
    return this.set.has(name);
  }
  toggle(name, force) {
    const on = force === undefined ? !this.set.has(name) : Boolean(force);
    if (on) {
      this.add(name);
    } else {
      this.remove(name);
    }
    return on;
  }
}

class Element {
  constructor(tag) {
    this.tagName = String(tag || "div").toUpperCase();
    this.children = [];
    this.parentNode = null;
    this._text = "";
    this._className = "";
    this.attributes = Object.create(null);
    this.listeners = Object.create(null);
    this.hidden = false;
    this.value = "";
    this.checked = false;
    this.disabled = false;
    this.title = "";
    this.alt = "";
    this.src = "";
    this.loading = "";
    this.type = "";
    this.colSpan = 0;
    this.id = "";
    this.classList = new ClassList(this);
    this.isConnected = true;
  }
  set innerHTML(value) {
    throw new Error("页面禁止使用 innerHTML（会用未转义菜品名拼进 DOM）");
  }
  get innerHTML() {
    return this.textContent;
  }
  get className() {
    return this._className;
  }
  set className(value) {
    this._className = String(value || "");
    this.classList.set = new Set(this._className.split(/\s+/).filter(Boolean));
  }
  get textContent() {
    let out = this._text;
    for (const child of this.children) {
      out += child.textContent;
    }
    return out;
  }
  set textContent(value) {
    this.children = [];
    this._text = String(value == null ? "" : value);
  }
  appendChild(child) {
    if (child && child.tagName === "#FRAGMENT") {
      for (const grand of child.children.slice()) {
        this.appendChild(grand);
      }
      child.children = [];
      return child;
    }
    child.parentNode = this;
    child.isConnected = true;
    this.children.push(child);
    return child;
  }
  replaceChild(next, old) {
    const index = this.children.indexOf(old);
    if (index >= 0) {
      this.children[index] = next;
      next.parentNode = this;
      next.isConnected = true;
      old.parentNode = null;
      old.isConnected = false;
    }
    return old;
  }
  removeChild(child) {
    const index = this.children.indexOf(child);
    if (index >= 0) {
      this.children.splice(index, 1);
      child.parentNode = null;
      child.isConnected = false;
    }
    return child;
  }
  insertBefore() {
    return null;
  }
  setAttribute(name, value) {
    this.attributes[name] = String(value);
    if (name === "class") {
      this.className = value;
    }
    if (name === "id") {
      this.id = String(value);
    }
  }
  getAttribute(name) {
    if (name === "class") {
      return this.className;
    }
    if (name === "id") {
      return this.id;
    }
    return Object.prototype.hasOwnProperty.call(this.attributes, name)
      ? this.attributes[name]
      : null;
  }
  hasAttribute(name) {
    return this.getAttribute(name) != null;
  }
  addEventListener(type, handler) {
    if (!this.listeners[type]) {
      this.listeners[type] = [];
    }
    this.listeners[type].push(handler);
  }
  removeEventListener(type, handler) {
    const list = this.listeners[type] || [];
    const index = list.indexOf(handler);
    if (index >= 0) {
      list.splice(index, 1);
    }
  }
  click() {
    for (const handler of (this.listeners.click || []).slice()) {
      handler.call(this, { target: this, preventDefault() {} });
    }
  }
  change() {
    for (const handler of (this.listeners.change || []).slice()) {
      handler.call(this, { target: this, preventDefault() {} });
    }
  }
  /** 派发任意事件类型（click / change / input …），用于验证事件绑定真的生效。 */
  dispatch(type) {
    const list = (this.listeners[type] || []).slice();
    for (const handler of list) {
      handler.call(this, { target: this, preventDefault() {} });
    }
    return list.length;
  }
  /** 该元素上绑了几条某类监听器（0 表示绑定根本没跑）。 */
  listenerCount(type) {
    return (this.listeners[type] || []).length;
  }
  querySelectorAll() {
    return [];
  }
}

// 解析 index.html：抽出所有开标签的 tag/id/class/data-*
function parseHtml(text) {
  const nodes = [];
  const tagRe = /<([a-zA-Z][\w-]*)((?:[^<>"']|"[^"]*"|'[^']*')*)>/g;
  let match;
  while ((match = tagRe.exec(text)) !== null) {
    const tag = match[1];
    if (/^(br|meta|link|input|img|hr)$/i.test(tag)) {
      if (!/^(input)$/i.test(tag)) {
        continue;
      }
    }
    const attrs = {};
    const attrRe = /([\w:-]+)\s*=\s*"([^"]*)"/g;
    let attrMatch;
    while ((attrMatch = attrRe.exec(match[2])) !== null) {
      attrs[attrMatch[1]] = attrMatch[2];
    }
    const el = new Element(tag);
    if (attrs.id) {
      el.id = attrs.id;
    }
    if (attrs.class) {
      el.className = attrs.class;
    }
    for (const key of Object.keys(attrs)) {
      if (key.startsWith("data-")) {
        el.attributes[key] = attrs[key];
      }
      if (key === "value") {
        el.value = attrs[key];
      }
      if (key === "type") {
        el.type = attrs[key];
      }
    }
    if (/\shidden(\s|>)/.test(match[0])) {
      el.hidden = true;
    }
    nodes.push(el);
  }
  return nodes;
}

const htmlNodes = parseHtml(htmlText);
const byId = new Map();
for (const node of htmlNodes) {
  if (node.id && !byId.has(node.id)) {
    byId.set(node.id, node);
  }
}

const document = {
  readyState: "complete",
  documentElement: new Element("html"),
  body: new Element("body"),
  listeners: Object.create(null),
  getElementById(id) {
    return byId.get(id) || null;
  },
  querySelectorAll(selector) {
    const cls = String(selector).replace(/^\./, "");
    if (!/^\.[\w-]+$/.test(selector)) {
      return [];
    }
    return htmlNodes.filter((node) => node.classList.contains(cls));
  },
  querySelector(selector) {
    const found = this.querySelectorAll(selector);
    return found.length ? found[0] : null;
  },
  createElement(tag) {
    return new Element(tag);
  },
  createDocumentFragment() {
    const frag = new Element("div");
    frag.tagName = "#FRAGMENT";
    return frag;
  },
  addEventListener(type, handler) {
    if (!this.listeners[type]) {
      this.listeners[type] = [];
    }
    this.listeners[type].push(handler);
  },
  removeEventListener() {}
};

// ----------------------------------------------------------------- 桩桥接

const calls = [];
const ESCAPING_NAME = '<b>红烧&肉</b> "引号"';
const DISH_ITEMS = [];
for (let i = 0; i < 12; i += 1) {
  DISH_ITEMS.push({
    id: "dish" + i,
    name: i === 0 ? ESCAPING_NAME : "菜品" + i,
    meals: i % 2 === 0 ? ["lunch", "dinner"] : ["breakfast"],
    image: i === 1 ? "" : "food" + i + ".jpg",
    hidden: i === 2,
    source: i === 3 ? "user" : "builtin",
    has_image: i !== 1
  });
}

const SUMMARY = {
  // 版本号由后端 summary 提供；页面左下角的标记必须原样显示它。
  version: "9.9.9",
  total: 96,
  visible: 93,
  by_meal: { breakfast: 20, lunch: 31, dinner: 33, latenight: 12 },
  gallery: { total: 80, available: 78, missing: ["a.jpg", "b.jpg"] }
};

const SETTINGS = {
  enable_images: true,
  cooldown_seconds: 3,
  avoid_repeat: true,
  recent_window: 5,
  default_meal: "smart",
  show_blurb: true,
  menu_command: true
};

const DATA_URL = "data:image/jpeg;base64," + Buffer.from("fake-jpeg-bytes").toString("base64");

const FAIL_MODE = process.argv.indexOf("--fail") >= 0;

function respond(endpoint, params) {
  if (FAIL_MODE && (endpoint === "summary" || endpoint === "dishes")) {
    throw new Error("插件未加载或后端异常");
  }
  if (endpoint === "summary") {
    return SUMMARY;
  }
  if (endpoint === "dishes") {
    return { items: DISH_ITEMS, total: 96, page: 1, size: 12 };
  }
  if (endpoint === "settings") {
    return SETTINGS;
  }
  if (endpoint === "thumb") {
    return { data_url: DATA_URL, width: 120, height: 120 };
  }
  if (endpoint === "roll") {
    return { id: "dish5", name: "菜品5", meal: "lunch" };
  }
  if (endpoint === "dishes/add") {
    return { id: "new1", name: "新菜", meals: ["lunch"], source: "user", hidden: false };
  }
  if (endpoint === "dishes/remove") {
    return { status: "success" };
  }
  throw new Error("桩桥接没实现的 endpoint: " + endpoint);
}

const bridge = {
  ready() {
    return Promise.resolve({ locale: "zh-CN", isDark: false });
  },
  getContext() {
    return { locale: "zh-CN", isDark: false };
  },
  apiGet(endpoint, params) {
    calls.push({ method: "GET", endpoint: endpoint, params: params || {} });
    try {
      return Promise.resolve(respond(endpoint, params));
    } catch (error) {
      return Promise.reject(error);
    }
  },
  apiPost(endpoint, body) {
    calls.push({ method: "POST", endpoint: endpoint, params: body || {} });
    try {
      return Promise.resolve(respond(endpoint, body));
    } catch (error) {
      return Promise.reject(error);
    }
  }
};

const window = {
  document: document,
  location: { hash: "", origin: "http://127.0.0.1:6185" },
  AstrBotPluginPage: bridge,
  listeners: Object.create(null),
  setTimeout: setTimeout,
  clearTimeout: clearTimeout,
  setInterval: setInterval,
  clearInterval: clearInterval,
  Promise: Promise,
  console: console,
  addEventListener(type, handler) {
    if (!this.listeners[type]) {
      this.listeners[type] = [];
    }
    this.listeners[type].push(handler);
  },
  removeEventListener() {}
};

// ----------------------------------------------------------------- 跑 app.js

const errors = [];
const originalError = console.error;
console.error = function () {
  errors.push(Array.from(arguments).map(String).join(" "));
  originalError.apply(console, arguments);
};

const sandbox = {
  window: window,
  document: document,
  console: console,
  location: window.location,
  setTimeout: setTimeout,
  clearTimeout: clearTimeout,
  setInterval: setInterval,
  clearInterval: clearInterval,
  Promise: Promise,
  Object: Object,
  Array: Array,
  Math: Math,
  Number: Number,
  String: String,
  Boolean: Boolean,
  JSON: JSON,
  Error: Error,
  isFinite: isFinite,
  parseInt: parseInt,
  encodeURIComponent: encodeURIComponent,
  decodeURIComponent: decodeURIComponent
};

const vm = require("vm");
const appSource = fs.readFileSync(appPath, "utf8");
const context = vm.createContext(sandbox);
let thrown = null;
try {
  vm.runInContext(appSource, context, { filename: "app.js" });
} catch (error) {
  thrown = String((error && error.stack) || error);
}

function collect(node, out) {
  for (const child of node.children || []) {
    out.push(child);
    collect(child, out);
  }
  return out;
}

//: 必须绑上监听器的交互控件（id, 事件类型）。少绑一个 = 那个按钮点了没反应。
const BINDING_PROBES = [
  { id: "btnReload", event: "click" },
  { id: "btnRoll", event: "click" },
  { id: "filterMeal", event: "change" },
  { id: "btnDishPrev", event: "click" },
  { id: "btnDishNext", event: "click" },
  { id: "btnAddDish", event: "click" },
  { id: "btnSaveSettings", event: "click" },
  { id: "btnReloadSettings", event: "click" },
  { id: "btnBootRetry", event: "click" },
  { id: "navToggle", event: "click" },
];

//: 真派发一次，验证「点了以后确实发起了后端请求」。
const INTERACTION_PROBES = [
  { id: "btnRoll", event: "click" },      // 必须产生 GET roll
  { id: "btnReload", event: "click" },    // 必须产生 GET summary
];

function finish() {
  const dishBody = byId.get("dishBody");
  const rows = dishBody ? dishBody.children.slice() : [];
  const rowDump = rows.map((row) => {
    const cells = row.children || [];
    const thumbCell = cells[0] || { children: [] };
    const nameCell = cells[1] || { children: [] };
    const thumbKids = (thumbCell.children || []).map((el) => ({
      tag: el.tagName,
      className: el.className,
      src: el.src || "",
      text: el.textContent
    }));
    return {
      cellCount: cells.length,
      thumbCellTag: thumbCell.tagName || "",
      thumbs: thumbKids,
      nameCellTag: nameCell.tagName || "",
      nameChildCount: (nameCell.children || []).length,
      nameText: nameCell.textContent,
      rowText: row.textContent
    };
  });
  const ovStats = byId.get("ovStats");
  const stats = (ovStats ? ovStats.children : []).map((stat) => ({
    num: (stat.children[0] || {}).textContent || "",
    lbl: (stat.children[1] || {}).textContent || ""
  }));
  const result = {
    thrown: thrown,
    consoleErrors: errors,
    calls: calls,
    failMode: FAIL_MODE,
    bootBarHidden: (byId.get("bootBar") || {}).hidden,
    bootErrorHidden: (byId.get("bootError") || {}).hidden,
    bootErrorText: (byId.get("bootErrorText") || {}).textContent,
    // 页面左下角的版本标记：必须是 summary.version 渲染出来的，不是 HTML 里写死的
    navVersion: (byId.get("navVersion") || {}).textContent,
    summaryVersion: SUMMARY.version,
    rowCount: rows.length,
    rows: rowDump,
    stats: stats,
    dataUrl: DATA_URL,
    escapingName: ESCAPING_NAME,
    dishBodyTextHasLiteralTags: (dishBody ? dishBody.textContent : "").indexOf("<b>") >= 0,
    // ---- 事件绑定证据 ----
    // 上一版桩只收集 addEventListener 却从不派发，于是「bind() 整个被跳过」
    // 仍然 thrown=null / rows=12 全绿（audit-webui2 实测 18 处绑定全跳过 → 39 passed）。
    // 这里记录每个交互控件实际绑了几条监听器，并真的派发一次，看有没有反应。
    bindings: BINDING_PROBES.map((probe) => {
      const el = byId.get(probe.id);
      return {
        id: probe.id,
        event: probe.event,
        listeners: el ? el.listenerCount(probe.event) : -1,
      };
    }),
    interactions: INTERACTION_PROBES.map((probe) => {
      const el = byId.get(probe.id);
      if (!el) {
        return { id: probe.id, dispatched: 0, callsBefore: 0, callsAfter: 0 };
      }
      const before = calls.length;
      const dispatched = el.dispatch(probe.event);
      return {
        id: probe.id,
        dispatched: dispatched,
        callsBefore: before,
        callsAfter: calls.length,
      };
    }),
  };
  process.stdout.write(JSON.stringify(result));
}

setTimeout(finish, 120);
