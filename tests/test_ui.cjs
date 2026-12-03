"use strict";

// Dependency-free behavior tests. This small DOM adapter runs the production
// script unchanged and dispatches its registered public UI event handlers.
// It checks data flow and safety, not browser layout or a reimplementation of
// application logic. Run from any working directory: node tests/test_ui.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const staticDirectory = path.join(__dirname, "..", "static");
const html = fs.readFileSync(path.join(staticDirectory, "index.html"), "utf8");
const application = fs.readFileSync(path.join(staticDirectory, "app.js"), "utf8");
const clone = (value) => JSON.parse(JSON.stringify(value));
const SECRET = "ui-test-secret-must-never-be-exported";
const MODEL_KEY = "independent-model-key-must-never-be-exported";
function settingsConfig(overrides = {}) {
  return {
    has_secret: false, secret_source: "none", saved_secret: false,
    models: [
      { id: "zhida-thinking-1p5", label: "深度分析", provider: "zhihu", model: "zhida-thinking-1p5", base_url: "", has_api_key: false, builtin: true },
      { id: "zhida-fast-1p5", label: "快速分析", provider: "zhihu", model: "zhida-fast-1p5", base_url: "", has_api_key: false, builtin: true },
    ], default_model: "zhida-thinking-1p5", ...overrides,
  };
}

class Element {
  constructor(tagName = "div", attributes = {}, owner) {
    this.tagName = tagName.toUpperCase();
    this.owner = owner;
    this.attributes = { ...attributes };
    this.id = attributes.id || "";
    this.value = attributes.value || "";
    this.type = attributes.type || "";
    this.className = attributes.class || "";
    this.hidden = Object.hasOwn(attributes, "hidden");
    this.disabled = Object.hasOwn(attributes, "disabled");
    this.checked = Object.hasOwn(attributes, "checked");
    this.dataset = {};
    for (const [key, value] of Object.entries(attributes)) {
      if (key.startsWith("data-")) this.dataset[key.slice(5).replace(/-([a-z])/g, (_, character) => character.toUpperCase())] = value;
    }
    this.children = [];
    this.listeners = new Map();
    this.textContent = "";
    this._innerHTML = "";
    this.classList = { toggle: (name, force) => {
      const classes = new Set(this.className.split(/\s+/).filter(Boolean));
      const enabled = force === undefined ? !classes.has(name) : force;
      if (enabled) classes.add(name); else classes.delete(name);
      this.className = [...classes].join(" ");
      return enabled;
    } };
  }
  set innerHTML(value) {
    this._innerHTML = value;
    this.children = [];
    // Inputs are the only nodes constructed through HTML that the app later
    // interacts with. Other rendered markup remains available for assertions.
    for (const match of value.matchAll(/<input\b([^>]*)>/g)) this.append(new Element("input", parseAttributes(match[1]), this.owner));
  }
  get innerHTML() { return this._innerHTML; }
  append(...elements) { elements.forEach((element) => { element.parentNode = this; this.children.push(element); }); }
  remove() { if (this.parentNode) this.parentNode.children = this.parentNode.children.filter((element) => element !== this); }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  removeAttribute(name) { delete this.attributes[name]; }
  showModal() { this.open = true; }
  close() { this.open = false; }
  focus() { this.owner.focused = this; }
  scrollIntoView() { this.owner.scrolled = this; }
  addEventListener(type, handler) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(handler);
  }
  matches(selector) {
    if (selector.startsWith(".")) return this.className.split(/\s+/).includes(selector.slice(1));
    if (selector.startsWith("#")) return this.id === selector.slice(1);
    return this.tagName === selector.toUpperCase();
  }
  querySelectorAll(selector) {
    const result = [];
    const visit = (element) => element.children.forEach((child) => { if (child.matches(selector)) result.push(child); visit(child); });
    visit(this);
    return result;
  }
  async dispatch(type, event = {}) {
    const handlers = this.listeners.get(type) || [];
    assert(handlers.length, `No production ${type} handler registered on ${this.id || this.tagName}`);
    const dispatched = { target: this, preventDefault() { this.defaultPrevented = true; }, ...event };
    await Promise.all(handlers.map((handler) => handler(dispatched)));
  }
  click() {
    if (this.tagName === "A") {
      this.owner.downloads.push({ filename: this.download, blob: this.owner.blobs.get(this.href), url: this.href });
      return;
    }
    if (this.tagName === "INPUT" && this.type === "file") { this.owner.fileDialogOpened = true; return; }
    return this.dispatch("click");
  }
}

function parseAttributes(text) {
  const attributes = {};
  for (const match of text.matchAll(/([\w-]+)(?:="([^"]*)")?/g)) attributes[match[1]] = match[2] ?? "";
  return attributes;
}

function createHarness({ hasSecret = false, config, configStatus = 200, pathname = "/", hash = "" } = {}) {
  const elements = new Map();
  const owner = { downloads: [], blobs: new Map(), revoked: [], focused: null, scrolled: null };
  for (const match of html.matchAll(/<([a-z][a-z0-9]*)\b([^>]*\bid="[^"]+"[^>]*)>/g)) {
    const attributes = parseAttributes(match[2]);
    assert(!elements.has(attributes.id), `Duplicate HTML id: ${attributes.id}`);
    elements.set(attributes.id, new Element(match[1], attributes, owner));
  }
  // Fail if the production script references a nonexistent real HTML element.
  for (const match of application.matchAll(/\$\("([^"]+)"\)/g)) assert(elements.has(match[1]), `Missing DOM id: ${match[1]}`);
  const get = (id) => { assert(elements.has(id), `Unknown DOM id: ${id}`); return elements.get(id); };
  const formIds = new Set([...html.match(/<form id="search-form">([\s\S]*?)<\/form>/)[1].matchAll(/id="([^"]+)"/g)].map((match) => match[1]));
  get("model-select").value = "zhida-thinking-1p5";
  const document = {
    body: new Element("body", {}, owner),
    getElementById: get,
    createElement: (tag) => new Element(tag, {}, owner),
    querySelectorAll(selector) {
      const all = [...elements.values(), ...get("extra-queries").querySelectorAll("input"), ...get("extra-queries").querySelectorAll("button"), ...get("sources-list").querySelectorAll("input")];
      return [...new Set(selector.split(",").flatMap((part) => {
        const single = part.trim();
        if (single.startsWith("#search-form ")) {
          const tag = single.split(" ")[1];
          return all.filter((element) => element.matches(tag) && (formIds.has(element.id) || get("extra-queries").querySelectorAll(tag).includes(element)));
        }
        return all.filter((element) => element.matches(single));
      }))];
    },
  };
  const requests = [];
  const queue = [];
  class TestURL extends URL {
    static createObjectURL(blob) { const url = `blob:test-${owner.blobs.size + 1}`; owner.blobs.set(url, blob); return url; }
    static revokeObjectURL(url) { owner.revoked.push(url); }
  }
  const location = { pathname, hash };
  const window = new Element("window", {}, owner);
  window.scrollTo = ({ top }) => { owner.scrollTop = top; };
  const context = {
    console, URL: TestURL, Blob, AbortController, document, location, window,
    history: { pushState(_state, _unused, path) { location.pathname = path; location.hash = ""; } },
    fetch: async (url, options) => {
      const captured = { url, method: options.method, headers: options.headers, body: options.body === undefined ? undefined : JSON.parse(options.body) };
      requests.push(captured);
      if (url === "/api/config") return { ok: configStatus < 400, status: configStatus, json: async () => typeof config === "function" ? await config() : clone(config || settingsConfig({ has_secret: hasSecret, secret_source: hasSecret ? "environment" : "none" })) };
      const next = queue.shift();
      assert(next, `Unexpected request: ${url}`);
      assert.equal(url, next.url);
      const data = typeof next.data === "function" ? await next.data(captured) : next.data;
      return { ok: next.status < 400, status: next.status, json: async () => clone(data) };
    },
  };
  // No timers, web storage, browser, or privileged globals are available. The
  // production script is evaluated unmodified and no private state is exposed.
  vm.runInNewContext(application, context, { filename: "static/app.js" });
  return { get, owner, requests, queue, document, location, window, reply(url, data, status = 200) { queue.push({ url, data, status }); } };
}

const sources = [
  { id: "s1", title: "真实材料一", url: "https://example.org/source/1", author: "作者一", kind: "answer", text: "一项需要独立证据支持的事实主张。", content_scope: "full", votes: 135, comment_count: 8, created_at: "2026-11-01", collected_at: "2026-11-28", comments_scope: "sample", comments: [{ id: "c1", text: "评论中对样本数量提出疑问。", parent_id: "missing-parent", votes: 7, author: "评论者" }] },
  { id: "s2", title: '<img src=x onerror="bad()">', url: "javascript:bad()", author: "<script>bad()</script>", kind: "article", text: "</div><script>bad()</script>", content_scope: "excerpt", votes: null, comment_count: null, comments_scope: "none", comments: [] },
];
const evidence = [{ id: "e1", title: "核验资料", url: "https://example.org/evidence", text: "独立资料的完整事实描述。", scope: "full", published_at: "2026-11-02" }];
function dataset(event = "设备讨论") { return { event, sources: clone(sources), evidence: clone(evidence), warnings: ["仅获取部分评论。"] }; }
function report(event = "设备讨论", demo = false) {
  return {
    event, generated_at: "2026-11-28T03:00:00Z", demo, summary: "<script>bad()</script>讨论涉及不同的样本边界。", consensus: ["需要更完整的数据。"], disagreements: ["适用范围尚有分歧。"], open_questions: ["如何补足独立证据？"], warnings: ["采样不能代表总体。"], sources: clone(sources), evidence: clone(evidence),
    claims: [{ id: "claim1", statement: '<img src=x onerror="bad()">该主张仍需核验', kind: "fact", source_refs: [{ source_id: "s1", comment_id: "c1", quote: "评论中对样本数量提出疑问。" }], support: "作者的观察。", opposition: "缺少代表性样本。", verification: "unverified", evidence_refs: [{ evidence_id: "e1", quote: "独立资料的完整事实描述。", relation: "context" }], scores: { accuracy: { level: null, reason: "缺少关键证据。" }, evidence: { level: 1, reason: "仅有背景材料。" }, reasoning: { level: 2, reason: "因果论证有限。" }, depth: { level: 2, reason: "考虑部分条件。" }, uncertainty: { level: 3, reason: "说明了局限。" } }, total_score: null, score_status: "unverified", score_status_detail: "关键证据不足：保留未评分状态。", confidence: "low", warnings: ["不要将未知视为错误。"] }],
    coverage: { source_count: 2, full_text_count: 1, comment_count: 1, claim_count: 1, scored_count: 0 },
  };
}

async function lastDownload(harness) {
  const download = harness.owner.downloads.at(-1);
  assert(download && download.blob, "A browser download must have been created");
  const text = await download.blob.text();
  assert(!text.includes(SECRET), "Access Secret must not appear in any export");
  assert(!text.includes(MODEL_KEY), "Custom API Key must not appear in any export");
  assert(harness.owner.revoked.includes(download.url), "Download object URLs must be released");
  return { ...download, text };
}

async function testConnection() {
  const missing = createHarness();
  await new Promise((resolve) => setImmediate(resolve));
  await missing.get("connect-button").dispatch("click");
  assert.deepEqual(missing.requests.map((request) => request.url), ["/api/config"], "A known missing key must not cause an upstream validation request");
  assert.match(missing.get("connection-status").textContent, /尚未填写/);
  assert.equal(missing.owner.focused, missing.get("access-secret"));
  assert(!missing.get("connection-dot").className.includes("connected"));

  const ui = createHarness({ hasSecret: true });
  const { get } = ui;
  await new Promise((resolve) => setImmediate(resolve));
  assert.match(get("secret-hint").textContent, /配置存在不代表鉴权成功/);
  assert(!get("connection-dot").className.includes("connected"), "A configured server key is not a verified connection");
  const demo = dataset("保留原有材料");
  demo.report = report("保留原有材料", true);
  ui.reply("/api/demo", demo);
  await get("demo-button").dispatch("click");
  const previousMaterials = get("sources-list").innerHTML;
  const previousReport = get("report-content").innerHTML;
  assert(!get("connection-dot").className.includes("connected"), "A local demo cannot validate Zhihu");

  const verified = { connected: true, checked_at: "2026-11-30T10:00:00Z", quotas: [
    { api_id: "zhihu_search", api_name: "知乎搜索", total: 100, used: 0, remaining: 100 },
    { api_id: "unknown", api_name: "<img src=x onerror=bad()>", total: null, used: null, remaining: null },
  ], capabilities: { authentication: "verified", search: "not_checked", analysis: "not_checked", research: "not_checked" } };
  let finishConnect;
  ui.reply("/api/connect", () => new Promise((resolve) => { finishConnect = resolve; }));
  const pending = get("connect-button").dispatch("click");
  assert.equal(get("connect-button").disabled, true);
  assert.equal(get("search-button").disabled, true);
  assert.equal(get("connect-button").textContent, "正在验证…");
  await get("connect-button").dispatch("click");
  assert.equal(ui.requests.filter((request) => request.url === "/api/connect").length, 1);
  assert.deepEqual(ui.requests.at(-1).body, { secret: "" }, "Server-configured validation needs neither event nor model");
  finishConnect(verified);
  await pending;
  assert.match(get("connection-status").textContent, /知乎鉴权已验证/);
  assert.match(get("connection-status").textContent, /本次未执行搜索、分析或全网核查/);
  assert(get("connection-dot").className.includes("connected"));
  assert.equal(get("connect-button").disabled, false);
  assert.equal(get("search-button").disabled, false);
  assert.equal(get("connection-quotas").hidden, false);
  assert.match(get("connection-quotas").innerHTML, /剩余 100 · 已用 0 · 总额 100/);
  assert.match(get("connection-quotas").innerHTML, /剩余 未知 · 已用 未知 · 总额 未知/);
  assert(!get("connection-quotas").innerHTML.includes("<img"));
  assert.equal(get("sources-list").innerHTML, previousMaterials);
  assert.equal(get("report-content").innerHTML, previousReport);
  assert.equal(get("demo-notice").hidden, false, "Authenticating must not relabel synthetic materials as real");

  get("access-secret").value = SECRET;
  await get("access-secret").dispatch("input");
  assert(!get("connection-dot").className.includes("connected"));
  assert.equal(get("connection-quotas").hidden, true);
  assert.equal(get("connection-quotas").innerHTML, "");
  assert.match(get("connection-status").textContent, /需重新验证/);
  assert.equal(get("global-status").hidden, true, "A prior success banner must not describe newly changed credentials");
  assert.equal(get("connect-button").textContent, "验证并保存密钥");
  ui.reply("/api/connect", { ...verified, quotas: [], save_error: "无法写入本机配置" });
  await get("connect-button").dispatch("click");
  assert.match(get("global-status").textContent, /鉴权已验证，但密钥未确认保存/);
  assert.equal(get("access-secret").value, SECRET);
  const saved = settingsConfig({ has_secret: true, secret_source: "saved", saved_secret: true });
  ui.reply("/api/connect", { ...verified, quotas: [], saved_config: saved });
  await get("connect-button").dispatch("click");
  assert.deepEqual(ui.requests.at(-1).body, { secret: SECRET, save_secret: true });
  assert.equal(get("access-secret").value, "");
  assert.equal(get("connect-button").textContent, "验证密钥与额度");
  assert.match(get("secret-hint").textContent, /刷新后自动使用/);
  assert.match(get("connection-quotas").innerHTML, /不能据此判断搜索或模型权限/);
  await get("export-materials").dispatch("click");
  await lastDownload(ui);

  ui.reply("/api/connect", { error: "知乎鉴权失败，请检查 Access Secret。" }, 502);
  await get("connect-button").dispatch("click");
  assert.match(get("global-status").textContent, /知乎鉴权失败/);
  assert(!get("connection-dot").className.includes("connected"));
  assert.equal(get("connection-quotas").hidden, true);
  assert.equal(get("connect-button").disabled, false);
  assert.equal(get("search-button").disabled, false);
  assert.equal(get("sources-list").innerHTML, previousMaterials);
  assert.equal(get("report-content").innerHTML, previousReport);

  ui.reply("/api/connect", { ...verified, connected: false });
  await get("connect-button").dispatch("click");
  assert(!get("connection-dot").className.includes("connected"), "HTTP 200 alone cannot validate the connection");
  assert.match(get("global-status").textContent, /未返回有效确认/);

  let finishStale;
  ui.reply("/api/connect", () => new Promise((resolve) => { finishStale = resolve; }));
  const stale = get("connect-button").dispatch("click");
  get("access-secret").value = "changed-key";
  await get("access-secret").dispatch("input");
  finishStale(verified);
  await stale;
  assert(!get("connection-dot").className.includes("connected"), "A response for old credentials cannot validate the new key");
  assert.match(get("connection-status").textContent, /需重新验证/);
  assert.equal(get("connect-button").disabled, false);
  assert.equal(ui.queue.length, 0);
}

async function testPersistentSettings() {
  const tick = () => new Promise((resolve) => setImmediate(resolve));
  const saved = settingsConfig({ has_secret: true, secret_source: "saved", saved_secret: true, default_model: "zhida-fast-1p5" });
  const ui = createHarness();
  const { get } = ui;
  await tick();
  get("access-secret").value = SECRET;
  await get("access-secret").dispatch("input");
  await get("toggle-secret").dispatch("click");
  assert.equal(get("access-secret").type, "text");
  assert.equal(get("toggle-secret").attributes["aria-pressed"], "true");
  assert.equal(ui.requests.length, 1, "Showing a typed key never needs a network request");
  ui.reply("/api/settings", { error: "本机配置写入失败" }, 500);
  await get("save-secret").dispatch("click");
  assert.equal(get("access-secret").value, SECRET, "Failed saves must retain the user's edit");
  assert.match(get("global-status").textContent, /未确认保存/);
  assert.equal(get("clear-secret").disabled, true);
  let finishSave;
  ui.reply("/api/settings", () => new Promise((resolve) => { finishSave = resolve; }));
  const pending = get("save-secret").dispatch("click");
  ["save-secret", "toggle-secret", "clear-secret", "save-model", "model-label", "model-provider", "model-select", "analysis-model-select", "research-toggle", "toggle-model-key"].forEach((id) => assert.equal(get(id).disabled, true, `${id} must be locked during a request`));
  finishSave(saved);
  await pending;
  assert.deepEqual(ui.requests.at(-1).body, { zhihu_secret: SECRET });
  assert.equal(get("access-secret").value, "");
  assert.equal(get("access-secret").type, "password");
  assert.match(get("access-secret").placeholder, /已保存/);
  assert(!get("connection-dot").className.includes("connected"), "Saving configuration does not authenticate it");
  assert.equal(ui.requests.filter((request) => request.url === "/api/secret/reveal").length, 0);
  ui.reply("/api/secret/reveal", { secret: SECRET });
  await get("toggle-secret").dispatch("click");
  assert.deepEqual(ui.requests.at(-1).body, { target: "zhihu" });
  assert.equal(get("access-secret").value, SECRET);
  assert.equal(get("access-secret").type, "text");
  assert.equal(get("connect-button").textContent, "验证密钥与额度");
  const beforeHide = ui.requests.length;
  await get("toggle-secret").dispatch("click");
  assert.equal(ui.requests.length, beforeHide);
  assert.equal(get("access-secret").type, "password");
  assert.equal(get("access-secret").value, "");
  assert.equal(get("toggle-secret").attributes["aria-pressed"], "false");
  await get("export-materials").dispatch("click");
  await lastDownload(ui);

  const refreshed = createHarness({ config: saved });
  await tick();
  assert.equal(refreshed.get("access-secret").value, "", "Reload reads key presence, never the key");
  assert.equal(refreshed.get("model-select").value, "zhida-fast-1p5");
  assert.match(refreshed.get("secret-hint").textContent, /刷新后自动使用/);
  assert(!refreshed.get("connection-dot").className.includes("connected"));
  refreshed.get("event-input").value = "刷新后的检索";
  refreshed.reply("/api/search", dataset());
  await refreshed.get("search-form").dispatch("submit");
  assert.equal(refreshed.requests.at(-1).body.secret, "", "The server resolves the saved key after reload");

  const environment = settingsConfig({ has_secret: true, secret_source: "environment" });
  ui.reply("/api/settings", environment);
  await get("clear-secret").dispatch("click");
  assert.deepEqual(ui.requests.at(-1).body, { clear_zhihu_secret: true });
  assert.equal(get("access-secret").value, "");
  assert.equal(get("clear-secret").disabled, true);
  assert.match(get("global-status").textContent, /环境变量仍提供密钥/);
  ui.reply("/api/secret/reveal", { secret: SECRET });
  await get("toggle-secret").dispatch("click");
  assert.equal(get("access-secret").type, "text", "Environment secrets may only be revealed by explicit action");

  get("model-select").value = "zhida-fast-1p5";
  ui.reply("/api/settings", settingsConfig({ ...environment, default_model: "zhida-fast-1p5" }));
  await get("model-select").dispatch("change");
  assert.deepEqual(ui.requests.at(-1).body, { default_model: "zhida-fast-1p5" });
  assert.match(get("model-status").textContent, /默认分析模型已保存/);
  get("model-select").value = "zhida-thinking-1p5";
  ui.reply("/api/settings", { error: "无法保存默认模型" }, 500);
  await get("model-select").dispatch("change");
  assert.equal(get("model-select").value, "zhida-fast-1p5");
  assert.match(get("model-status").textContent, /未保存/);
  assert.equal(ui.queue.length, 0);

  let finishInitial;
  const delayed = createHarness({ config: () => new Promise((resolve) => { finishInitial = resolve; }) });
  delayed.get("access-secret").value = "unsaved-local-edit";
  delayed.get("model-label").value = "尚未保存的配置名称";
  delayed.get("model-api-key").value = MODEL_KEY;
  await tick();
  finishInitial(saved);
  await tick();
  assert.equal(delayed.get("access-secret").value, "unsaved-local-edit");
  assert.equal(delayed.get("model-label").value, "尚未保存的配置名称");
  assert.equal(delayed.get("model-api-key").value, MODEL_KEY, "Initial metadata must not overwrite an editor draft");
  const failed = createHarness({ config: { error: "无法解密本机配置" }, configStatus: 500 });
  await tick();
  assert.match(failed.get("secret-hint").textContent, /读取失败/);
  assert.equal(failed.get("save-model").disabled, true);
  assert.equal(failed.get("analysis-model-select").disabled, true);
  assert.equal(failed.get("save-secret").disabled, true);
  assert.match(failed.get("global-status").textContent, /无法解密/);
}

async function testCustomModels() {
  const ui = createHarness({ hasSecret: true });
  const { get } = ui;
  await new Promise((resolve) => setImmediate(resolve));
  await get("manage-models").dispatch("click");
  assert.equal(get("connection-settings").open, true);
  assert.equal(get("model-settings").open, true);
  assert.equal(ui.owner.focused, get("model-profile-select"));
  get("access-secret").value = SECRET;
  assert.equal(get("model-api-key").value, "", "Zhihu's secret must never be prefilled into a custom provider");
  get("model-label").value = "自定义推理模型";
  get("model-name").value = "my-reasoning-model";
  get("model-base-url").value = "https://models.example.org/v1";
  get("model-api-key").value = MODEL_KEY;
  let custom;
  const builtinModels = settingsConfig().models;
  const makeConfig = (models = [custom], defaultModel = "zhida-thinking-1p5") => settingsConfig({ has_secret: true, secret_source: "environment", models: [...builtinModels, ...models], default_model: defaultModel });
  ui.reply("/api/settings", (request) => {
    const profile = request.body.models[0];
    assert.equal(profile.api_key, MODEL_KEY);
    assert.equal(profile.provider, "openai_compatible");
    assert(!JSON.stringify(request.body).includes(SECRET));
    custom = { ...profile, has_api_key: true, builtin: false };
    delete custom.api_key;
    return makeConfig();
  });
  await get("save-model").dispatch("click");
  assert.equal(get("model-api-key").value, "");
  assert.equal(get("model-api-key").type, "password");
  assert.match(get("model-api-key").placeholder, /已保存/);
  assert(get("model-select").innerHTML.includes(custom.id));
  assert(get("analysis-model-select").innerHTML.includes(custom.id));
  assert.equal(get("model-profile-select").value, custom.id);

  get("model-select").value = custom.id;
  ui.reply("/api/settings", makeConfig([custom], custom.id));
  await get("model-select").dispatch("change");
  assert.match(get("model-hint").textContent, /models\.example\.org/);
  const reloaded = createHarness({ config: { ...makeConfig([custom], custom.id), has_secret: false, secret_source: "none" } });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(reloaded.get("model-select").value, custom.id);
  assert.equal(reloaded.get("analysis-model-select").value, "");
  assert.equal(reloaded.requests.length, 1, "Reading metadata cannot test or invoke a paid model");
  const imported = dataset("仅使用导入材料和证据");
  reloaded.get("import-file").files = [{ size: 100, text: async () => JSON.stringify(imported) }];
  reloaded.reply("/api/import", imported);
  await reloaded.get("import-file").dispatch("change");
  reloaded.get("research-toggle").checked = false;
  await reloaded.get("research-toggle").dispatch("change");
  assert.match(reloaded.get("model-hint").textContent, /仅使用已有核验证据/);
  reloaded.reply("/api/analyze", { report: report(imported.event) });
  await reloaded.get("analyze-button").dispatch("click");
  assert.equal(reloaded.requests.at(-1).body.research, false);
  assert.equal(reloaded.requests.at(-1).body.secret, "");
  assert.equal(reloaded.requests.at(-1).body.model, custom.id);

  get("model-label").value = "改过名称";
  custom = { ...custom, label: "改过名称" };
  ui.reply("/api/settings", makeConfig([custom], custom.id));
  await get("save-model").dispatch("click");
  assert(!Object.hasOwn(ui.requests.at(-1).body.models[0], "api_key"), "Editing metadata retains the server key by omission");

  ui.reply("/api/secret/reveal", { secret: MODEL_KEY });
  await get("toggle-model-key").dispatch("click");
  assert.deepEqual(ui.requests.at(-1).body, { target: custom.id });
  assert.equal(get("model-api-key").value, MODEL_KEY);
  await get("toggle-model-key").dispatch("click");
  assert.equal(get("model-api-key").type, "password");
  get("model-base-url").value = "https://other.example.org/v1";
  await get("model-base-url").dispatch("input");
  assert.equal(get("model-api-key").value, "", "A revealed old key must not follow a new service endpoint");
  const beforeBlockedSave = ui.requests.length;
  await get("save-model").dispatch("click");
  assert.equal(ui.requests.length, beforeBlockedSave);
  assert.match(get("global-status").textContent, /服务地址已变更/);
  get("clear-model-key").checked = true;
  await get("clear-model-key").dispatch("change");
  custom = { ...custom, base_url: "https://other.example.org/v1", has_api_key: false };
  ui.reply("/api/settings", makeConfig([custom], custom.id));
  await get("save-model").dispatch("click");
  assert.equal(ui.requests.at(-1).body.models[0].clear_api_key, true);
  assert(!Object.hasOwn(ui.requests.at(-1).body.models[0], "api_key"));

  get("event-input").value = "自定义模型分析";
  ui.reply("/api/search", dataset("自定义模型分析"));
  await get("search-form").dispatch("submit");
  ui.reply("/api/analyze", { report: report("自定义模型分析") });
  await get("analyze-button").dispatch("click");
  assert.equal(ui.requests.at(-1).body.model, custom.id);
  assert(!Object.hasOwn(ui.requests.at(-1).body, "api_key"));
  assert(!JSON.stringify(ui.requests.at(-1).body).includes(MODEL_KEY));
  await get("export-json").dispatch("click");
  await lastDownload(ui);
  await get("export-markdown").dispatch("click");
  await lastDownload(ui);

  get("model-profile-select").value = "";
  await get("model-profile-select").dispatch("change");
  get("model-provider").value = "zhihu";
  await get("model-provider").dispatch("change");
  assert.equal(get("custom-api-fields").hidden, true);
  assert.equal(get("model-api-key").disabled, true);
  get("model-label").value = "知乎自定义模型";
  get("model-name").value = "zhida-future-model";
  let customZhihu;
  ui.reply("/api/settings", (request) => {
    assert.equal(request.body.models.length, 2, "Adding a profile preserves all prior custom configurations");
    const profile = request.body.models[1];
    assert.equal(profile.provider, "zhihu");
    assert.equal(profile.base_url, "");
    assert(!Object.hasOwn(profile, "api_key"));
    customZhihu = { ...profile, builtin: false, has_api_key: false };
    return makeConfig([custom, customZhihu], custom.id);
  });
  await get("save-model").dispatch("click");
  assert(get("analysis-model-select").innerHTML.includes(custom.id));
  assert(get("analysis-model-select").innerHTML.includes(customZhihu.id));
  get("analysis-model-select").value = customZhihu.id;
  const settingsCount = ui.requests.length;
  await get("analysis-model-select").dispatch("change");
  assert.equal(ui.requests.length, settingsCount, "Choosing a model for analysis does not save or call it");
  assert.equal(get("model-select").value, custom.id, "An analysis override preserves the default profile");
  assert.match(get("model-hint").textContent, /zhida-future-model/);
  get("import-file").files = [{ size: 100, text: async () => JSON.stringify(imported) }];
  ui.reply("/api/import", imported);
  await get("import-file").dispatch("change");
  ui.reply("/api/analyze", { report: { ...report(imported.event), analysis_model: customZhihu } });
  await get("analyze-button").dispatch("click");
  assert.equal(ui.requests.at(-1).body.model, customZhihu.id);
  assert.match(get("report-model").textContent, /知乎自定义模型 · zhida-future-model/);
  get("analysis-model-select").value = custom.id;
  await get("analysis-model-select").dispatch("change");
  assert.match(get("report-model").textContent, /zhida-future-model/, "Report keeps the model that produced it");
  ui.reply("/api/analyze", { report: { ...report(imported.event), analysis_model: { id: custom.id, label: custom.label, model: custom.model } } });
  await get("analyze-button").dispatch("click");
  assert.equal(ui.requests.at(-1).body.model, custom.id);
  assert.match(get("report-model").textContent, /改过名称 · my-reasoning-model/);
  get("model-profile-select").value = custom.id;
  await get("model-profile-select").dispatch("change");
  ui.reply("/api/settings", makeConfig([customZhihu]));
  await get("delete-model").dispatch("click");
  assert.equal(ui.requests.at(-1).body.default_model, "zhida-thinking-1p5", "Deleting the selected model restores a built-in default atomically");
  assert.equal(ui.requests.at(-1).body.models.length, 1);
  assert.equal(get("model-select").value, "zhida-thinking-1p5");
  assert.equal(get("analysis-model-select").value, "", "Deleting the analysis choice falls back to the default");
  assert.equal(get("model-profile-select").value, "");
  assert.equal(get("delete-model").disabled, true);
  assert.equal(ui.queue.length, 0);
  assert.equal(ui.requests.filter((request) => JSON.stringify(request.body || {}).includes(MODEL_KEY)).length, 1, "Custom API Key is sent only on the explicit settings save");
}

async function main() {
  await testConnection();
  await testPersistentSettings();
  await testCustomModels();
  const ui = createHarness();
  const { get } = ui;
  await new Promise((resolve) => setImmediate(resolve));
  assert.match(get("secret-hint").textContent, /本机尚未保存密钥/);
  get("access-secret").value = SECRET;
  get("event-input").value = "设备讨论";
  get("min-votes").value = "12";
  get("min-comments").value = "3";
  get("start-date").value = "2026-11-01";
  get("end-date").value = "2026-11-28";

  for (let index = 0; index < 4; index++) await get("add-query").dispatch("click");
  assert.equal(get("extra-queries").children.length, 3, "Only three supplementary keyword rows may be created");
  assert.equal(get("add-query").disabled, true);
  const queryInputs = get("extra-queries").querySelectorAll("input");
  ["关键词一", "关键词二", "关键词三"].forEach((query, index) => { queryInputs[index].value = query; });
  ui.reply("/api/search", dataset());
  await get("search-form").dispatch("submit");
  assert.deepEqual(ui.requests.at(-1).body, { event: "设备讨论", queries: ["关键词一", "关键词二", "关键词三"], min_votes: 12, min_comments: 3, start_date: "2026-11-01", end_date: "2026-11-28", secret: SECRET });
  assert.equal(ui.requests.at(-1).headers["Content-Type"], "application/json");
  assert.equal(ui.requests.at(-1).method, "POST");
  assert.match(get("connection-status").textContent, /知乎搜索已验证/);

  [" 设备讨论 ", " 相关人物 ", "相关人物"].forEach((query, index) => { queryInputs[index].value = query; });
  ui.reply("/api/search", dataset());
  await get("search-form").dispatch("submit");
  assert.deepEqual(ui.requests.at(-1).body.queries, ["相关人物"], "Queries must exclude the event and duplicate supplementary terms");
  assert.equal(get("source-count").textContent, "2 篇");
  const materialMarkup = get("sources-list").innerHTML;
  assert(!materialMarkup.includes("<script>"));
  assert(!materialMarkup.includes("<img"));
  assert(!materialMarkup.includes('href="javascript:'));
  assert(materialMarkup.includes("&lt;script&gt;"));
  assert(materialMarkup.includes("未获取父评论"));

  await get("select-none").dispatch("click");
  assert.equal(get("analyze-button").disabled, true);
  await get("select-all").dispatch("click");
  assert.equal(get("analyze-button").disabled, false);
  const selections = get("sources-list").querySelectorAll(".source-select");
  assert.equal(selections.length, 2);
  selections[1].checked = false;
  await get("sources-list").dispatch("change", { target: selections[1] });
  assert.equal(get("selection-count").textContent, "已选 1 篇");

  await get("export-materials").dispatch("click");
  const materialsDownload = await lastDownload(ui);
  assert.match(materialsDownload.filename, /分析材料\.json$/);
  assert.deepEqual(JSON.parse(materialsDownload.text), { event: "设备讨论", sources, evidence }, "Materials export includes all collected material, independently of current analysis selection");

  await get("import-button").dispatch("click");
  assert.equal(ui.owner.fileDialogOpened, true);
  const requestCount = ui.requests.length;
  get("import-file").files = [{ size: 10, text: async () => "invalid-json" }];
  await get("import-file").dispatch("change");
  assert.equal(ui.requests.length, requestCount);
  assert.match(get("global-status").textContent, /不是有效的 JSON/);
  assert.equal(get("import-file").value, "");

  const imported = dataset("导入事件");
  get("import-file").files = [{ size: 100, text: async () => JSON.stringify(imported) }];
  ui.reply("/api/import", imported);
  await get("import-file").dispatch("change");
  assert.deepEqual(ui.requests.at(-1).body, { dataset: imported });
  assert.equal(get("event-input").value, "导入事件");
  assert.equal(get("demo-notice").hidden, true);

  const demoDataset = dataset("虚构演示事件");
  demoDataset.sources.forEach((source) => { source.provenance = "synthetic"; });
  demoDataset.report = report("虚构演示事件", true);
  ui.reply("/api/demo", demoDataset);
  await get("demo-button").dispatch("click");
  assert.equal(ui.requests.at(-1).method, "GET");
  assert.equal(get("demo-notice").hidden, false);
  assert.match(get("report-content").innerHTML, /虚构离线演示/);
  assert.match(get("report-content").innerHTML, /关键证据不足：保留未评分状态/);
  assert.match(get("report-content").innerHTML, /暂不评分/);
  assert.match(get("analyze-hint").textContent, /虚构材料/);
  assert(!get("report-content").innerHTML.includes("<script>"));
  assert(!get("report-content").innerHTML.includes("<img"));
  await get("export-json").dispatch("click");
  assert.equal(JSON.parse((await lastDownload(ui)).text).demo, true);

  // Hold the actual fetch open so request-time clearing and busy state are
  // observed before either success or error settles the handler.
  let rejectAnalysis;
  const delayedError = new Promise((resolve) => { rejectAnalysis = resolve; });
  ui.reply("/api/analyze", () => delayedError, 400);
  get("event-input").value = "改名不能让演示变成真实数据";
  const pendingAnalysis = get("analyze-button").dispatch("click");
  assert.equal(get("analysis-progress").hidden, false);
  assert.equal(get("search-button").disabled, true);
  assert.equal(get("report-actions").hidden, true);
  assert(!get("report-content").innerHTML.includes("虚构演示事件"), "Old demo results must be cleared before a real analyze request");
  assert.equal(ui.requests.at(-1).url, "/api/analyze");
  assert.equal(ui.requests.at(-1).body.event, "改名不能让演示变成真实数据");
  assert.equal(ui.requests.at(-1).body.secret, SECRET);
  assert.equal(ui.requests.at(-1).body.model, "zhida-thinking-1p5");
  assert.equal(ui.requests.at(-1).body.research, true);
  rejectAnalysis({ error: "虚构材料不能用于真实分析。请搜索或导入真实材料。" });
  await pendingAnalysis;
  assert.match(get("global-status").textContent, /虚构材料不能用于真实分析/);
  assert.match(get("global-status").className, /error/);
  assert.equal(get("analysis-progress").hidden, true);
  assert.equal(get("search-button").disabled, false);
  assert.equal(get("report-actions").hidden, true);

  // A fresh real-data import removes the demo designation and selects sources.
  get("import-file").files = [{ size: 100, text: async () => JSON.stringify(imported) }];
  ui.reply("/api/import", imported);
  await get("import-file").dispatch("change");
  const selected = get("sources-list").querySelectorAll(".source-select");
  selected[1].checked = false;
  await get("sources-list").dispatch("change", { target: selected[1] });
  get("analysis-model-select").value = "zhida-fast-1p5";
  const realReport = report("导入事件");
  realReport.analysis_model = { id: "zhida-fast-1p5", label: "快速分析", provider: "zhihu", model: "zhida-fast-1p5" };
  realReport.sources = [clone(sources[0])];
  realReport.evidence.push({ id: "bad-evidence", title: "不可打开的证据", url: "data:text/html,<script>bad()</script>", text: "<img src=x>", scope: "excerpt" });
  ui.reply("/api/analyze", { report: realReport });
  await get("analyze-button").dispatch("click");
  assert.deepEqual(ui.requests.at(-1).body, { event: "导入事件", sources: [sources[0]], evidence, secret: SECRET, model: "zhida-fast-1p5", research: true });
  assert.equal(get("demo-notice").hidden, true);
  assert.equal(get("report-actions").hidden, false);
  assert(!get("report-content").innerHTML.includes("虚构离线演示"));
  assert(!get("report-content").innerHTML.includes('href="data:'));
  assert.match(get("global-status").textContent, /分析完成/);

  await get("export-json").dispatch("click");
  assert.deepEqual(JSON.parse((await lastDownload(ui)).text), realReport);
  await get("export-markdown").dispatch("click");
  const markdown = (await lastDownload(ui)).text;
  assert(markdown.includes("分析模型：快速分析 · zhida-fast-1p5"));
  assert(markdown.includes("评论 ID：c1"));
  assert(markdown.includes("回复评论：missing-parent"));
  assert(markdown.includes("关键证据不足：保留未评分状态"));
  assert(markdown.includes("附录：外部证据"));
  assert(markdown.includes("精选评论不代表完整讨论"));
  assert(markdown.includes("](<https://example.org/source/1>)"));
  assert(!markdown.includes("](<data:"));
  assert(!markdown.includes("<script>"));
  assert(!markdown.includes("<img"));
  assert.equal(ui.queue.length, 0, "Every expected request must have been made");
  assert.deepEqual(ui.requests.map((request) => request.url), ["/api/config", "/api/search", "/api/search", "/api/import", "/api/demo", "/api/analyze", "/api/import", "/api/analyze"], "Each action uses one request; analysis never polls or silently reuses a demo result");
  console.log("PASS: saved-secret reveal/hide/clear and reload, custom-model create/edit/delete/default persistence, independent-key routing and endpoint-change safety, config failures and pending edits, credential/quotas validation and stale-result handling, search contract, keyword limits/deduplication, material selection, import, offline demo, real analysis error/success, JSON/Markdown downloads, secret exclusion, XSS/URL defense, and single-request behavior.");
}

async function testArticleWorkflow() {
  const original = "https://zhuanlan.zhihu.com/p/123";
  const alternate = "https://example.org/article";
  const config = settingsConfig();
  config.models.push({ id: "custom", label: "自定义模型", provider: "openai_compatible", model: "fixture", base_url: "https://api.example.org/v1" });
  const ui = createHarness({ config, pathname: "/article" });
  const { get } = ui;
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(get("article-section").hidden, false);
  assert.equal(get("workspace").hidden, true);
  assert.equal(get("nav-article").attributes["aria-current"], "page");
  await get("article-manage-models").dispatch("click");
  assert.equal(get("settings-dialog").open, true);
  await get("settings-close").dispatch("click");
  assert.equal(get("settings-dialog").open, false);
  assert.equal(get("article-analyze").disabled, false);
  get("link-input").value = `${original}\ninvalid\n${alternate}`;
  ui.reply("/api/links", { links: [original, alternate], duplicates: 0, invalid_lines: [2] });
  await get("link-form").dispatch("submit");
  assert.match(get("link-status").textContent, /第 2 行/);
  await get("link-download").dispatch("click");
  assert.equal((await lastDownload(ui)).text, `${original}\n${alternate}\n`);
  await get("link-list").dispatch("click", { target: { dataset: { linkIndex: "0" } } });
  assert.equal(get("article-url").value, original);
  const snippet = "正文里包含可以追溯的明确论点。";
  const comment = "作者还需要解释样本是如何选择的。";
  get("article-comments").value = comment;
  await get("article-comments").dispatch("input");
  ui.reply("/api/article/read", { url: original, title: "文章题目", text: snippet, comments: ["不应覆盖现有草稿"], warnings: ["公开页预填。"] });
  await get("article-read").dispatch("click");
  assert.equal(get("article-text").value, snippet);
  assert.equal(get("article-comments").value, comment);
  assert.equal(get("article-scope").value, "excerpt");
  get("article-model").value = "custom";
  get("access-secret").value = SECRET;
  const result = { report_type: "article", event: "文章题目", source: { url: original, content_scope: "excerpt", comments: [{ id: "c1", text: comment }] }, summary: "<script>bad()</script>正文介绍了试点。", points: [{ text: "正文论点", quote: snippet }], themes: [{ stance: "question", text: "样本选择待解释", refs: [{ comment_id: "c1", quote: comment }] }], warnings: ["只代表样本"], analysis_model: config.models.at(-1) };
  ui.reply("/api/article/analyze", ({ body }) => {
    assert.deepEqual(body, { url: original, title: "文章题目", text: snippet, comments: comment, content_scope: "excerpt", model: "custom" });
    return { report: result };
  });
  await get("article-form").dispatch("submit");
  assert.match(get("report-title").textContent, /单篇/);
  assert.match(get("report-content").innerHTML, /样本选择待解释/);
  assert(!get("report-content").innerHTML.includes("<script>"));
  await get("export-markdown").dispatch("click");
  const markdown = (await lastDownload(ui)).text;
  assert(markdown.includes(`评论 c1：${comment}`));
  assert(!markdown.includes("<script>"));
  await get("nav-topics").dispatch("click");
  assert.equal(ui.location.pathname, "/topics");
  assert.equal(get("article-section").hidden, true);
  assert.equal(get("workspace").hidden, false);
  assert.equal(get("report-actions").hidden, true);
  const demo = dataset("独立主题报告");
  ui.reply("/api/demo", { ...demo, report: report(demo.event, true) });
  await get("demo-button").dispatch("click");
  assert.match(get("report-content").innerHTML, /独立主题报告/);
  await get("nav-article").dispatch("click");
  assert.equal(ui.location.pathname, "/article");
  assert.equal(get("demo-notice").hidden, true);
  assert.equal(get("article-text").value, snippet);
  assert.match(get("report-content").innerHTML, /样本选择待解释/);
  ui.location.pathname = "/topics";
  await ui.window.dispatch("popstate");
  assert.match(get("report-content").innerHTML, /独立主题报告/);
  await get("nav-article").dispatch("click");
  get("article-url").value = alternate;
  await get("article-url").dispatch("input");
  await get("article-form").dispatch("submit");
  assert.match(get("article-status").textContent, /链接已更换/);
  assert.equal(ui.requests.filter(({ url }) => url === "/api/article/analyze").length, 1);
  await get("article-reset").dispatch("click");
  assert.equal(get("article-text").value, "");
  assert.equal(get("article-comments").value, "");
  assert.equal(ui.queue.length, 0);
}

main().then(testArticleWorkflow).then(() => console.log("PASS: single-article workflow and pending links.")).catch((error) => { console.error(error); process.exitCode = 1; });
