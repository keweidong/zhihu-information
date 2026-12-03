"use strict";

(() => {
  const $ = (id) => document.getElementById(id);
  const state = { sources: [], evidence: [], warnings: [], selected: new Set(), reports: { topics: null, article: null }, page: "topics", demo: false, busy: false, busyAction: "", activeRequest: null, hasServerSecret: null, credentialRevision: 0, authVerified: false, searchVerified: false, quotas: [], configLoaded: false, configRevision: 0, savedSecret: false, secretSource: "none", models: [], defaultModel: "zhida-thinking-1p5", editingModelId: "", zhihuSecretRevealed: false, modelKeyRevealed: false };
  const pages = {
    topics: { id: "/topics", title: "主题搜索", channel: "01", code: "TOPIC SEARCH", description: "从知乎讨论中追踪观点、筛选材料，再查看证据与分歧。" },
    article: { id: "/article", title: "单篇分析", channel: "02", code: "ARTICLE ANALYSIS", description: "输入一篇文章的链接，梳理论证与评论，把每个结论追溯到原话。" },
  };
  const currentReport = () => state.reports[state.page];
  function pageFromLocation() {
    return location.pathname === "/article" || (location.pathname === "/" && location.hash === "#article-section") ? "article" : "topics";
  }
  function renderPage(focus = false) {
    const page = pages[state.page];
    $("workspace").hidden = state.page !== "topics";
    $("topic-method").hidden = state.page !== "topics";
    $("article-section").hidden = state.page !== "article";
    $("demo-notice").hidden = !(state.page === "topics" && state.demo);
    for (const key of Object.keys(pages)) {
      const nav = $(key === "topics" ? "nav-topics" : "nav-article");
      if (state.page === key) nav.setAttribute("aria-current", "page");
      else nav.removeAttribute("aria-current");
    }
    $("page-kicker").textContent = `${page.channel} / ${page.code}`;
    $("page-title").textContent = page.title;
    $("page-description").textContent = page.description;
    $("hero-channel").textContent = `CH ${page.channel}`;
    document.title = `知见 · ${page.title}`;
    if (focus) {
      $("page-title").focus({ preventScroll: true });
      window.scrollTo({ top: 0 });
    }
    renderReport();
    renderProgress();
  }
  function changePage(key, event) {
    if (event.button > 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    if (state.page === key) return;
    history.pushState(null, "", pages[key].id);
    state.page = key;
    showStatus("");
    renderPage(true);
  }
  const dimensions = [
    { key: "accuracy", name: "事实准确性", weight: 30 },
    { key: "evidence", name: "证据质量", weight: 25 },
    { key: "reasoning", name: "推理质量", weight: 20 },
    { key: "depth", name: "认知深度", weight: 15 },
    { key: "uncertainty", name: "边界与不确定性", weight: 10 },
  ];
  const verificationLabels = { supported: "证据支持", refuted: "证据反驳", mixed: "证据混合", unverified: "待核验", not_applicable: "不适用事实判定", pending: "待验证" };
  const kindLabels = { fact: "事实判断", value: "价值判断", prediction: "未来预测" };
  const confidenceLabels = { low: "低", medium: "中", high: "高" };
  const statusLabels = { scored: "已按五个维度评分", missing_source: "缺少可追溯的原文来源", excerpt_source: "仅有摘要，无法完整评价观点", unverified: "关键事实尚未核验", excerpt_evidence: "核验依据仅有摘要", invalid_scores: "评分数据不完整", not_applicable: "价值判断不生成事实质量总分", prediction_pending: "预测结果尚未发生", invalid_claim_kind: "观点类型尚未确认" };
  const relationLabels = { supports: "支持此观点", refutes: "反驳此观点", context: "提供背景" };
  const asArray = (value) => Array.isArray(value) ? value : [];
  const string = (value) => value == null ? "" : String(value);
  const escapeHtml = (value) => string(value).replace(/[&<>"']/g, (character) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[character]));
  function safeUrl(value) {
    try {
      const url = new URL(string(value));
      return ["http:", "https:"].includes(url.protocol) && !url.username && !url.password ? url.href : "";
    } catch { return ""; }
  }
  function link(value, title) {
    const url = safeUrl(value);
    return url ? `<a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(title || url)} <span aria-hidden="true">↗</span></a>` : escapeHtml(title || "未提供有效链接");
  }
  function count(value, fallback = "未知") {
    return typeof value === "number" && Number.isFinite(value) && value >= 0 ? value.toLocaleString("zh-CN") : fallback;
  }
  function readableDate(value) {
    if (!value) return "";
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? string(value) : date.toLocaleDateString("zh-CN", { year: "numeric", month: "2-digit", day: "2-digit" });
  }
  function showStatus(message, type = "info") {
    const status = $("global-status");
    status.textContent = message;
    status.className = `notice ${type}`;
    status.hidden = !message;
    const dialogStatus = $("settings-feedback");
    dialogStatus.textContent = message;
    dialogStatus.className = status.className;
    dialogStatus.hidden = !message;
  }
  function scrollToStatus() { $("global-status").scrollIntoView({ behavior: "smooth", block: "center" }); }

  function renderConnection(message = "") {
    $("connection-dot").classList.toggle("connected", state.authVerified || state.searchVerified);
    $("connection-status").textContent = message || (state.searchVerified
      ? "知乎搜索已验证；本次搜索未验证分析或全网核查。"
      : state.authVerified ? "知乎鉴权已验证；本次未执行搜索、分析或全网核查。" : "知乎连接尚未验证。");
    $("connection-quotas").hidden = !state.authVerified;
    $("connection-quotas").innerHTML = !state.authVerified ? "" : state.quotas.length
      ? `<ul>${state.quotas.map((quota) => `<li><strong>${escapeHtml(quota.api_name || quota.api_id || "未命名接口")}</strong><span>剩余 ${count(quota.remaining)} · 已用 ${count(quota.used)} · 总额 ${count(quota.total)}</span></li>`).join("")}</ul><p class="field-hint">额度为验证时的快照；接口权限与实际可用性以调用结果为准。</p>`
      : '<p class="field-hint">未返回额度项目，不能据此判断搜索或模型权限。</p>';
  }

  function clearConnection(message = "") {
    state.authVerified = false;
    state.searchVerified = false;
    state.quotas = [];
    renderConnection(message);
  }

  async function request(path, body, tracked = true) {
    const controller = new AbortController();
    if (tracked) state.activeRequest = controller;
    try {
      const response = await fetch(path, {
        method: body === undefined ? "GET" : "POST",
        headers: body === undefined ? { Accept: "application/json" } : { "Content-Type": "application/json", Accept: "application/json" },
        body: body === undefined ? undefined : JSON.stringify(body),
        signal: controller.signal,
        credentials: "same-origin",
        cache: "no-store",
      });
      let data;
      try { data = await response.json(); }
      catch { throw new Error(`服务返回了无法读取的响应（HTTP ${response.status}）。请查看本地服务日志。`); }
      if (!response.ok) throw new Error(string(data.error) || `请求失败（HTTP ${response.status}）`);
      return data;
    } catch (error) {
      if (error.name === "AbortError") throw new Error("请求已取消。");
      if (error instanceof TypeError) throw new Error("无法连接本地服务。请确认服务正在运行，然后重试。");
      throw error;
    } finally {
      if (state.activeRequest === controller) state.activeRequest = null;
    }
  }

  function maskSecret(inputId, toggleId) {
    $(inputId).type = "password";
    $(toggleId).textContent = "显示";
    $(toggleId).setAttribute("aria-pressed", "false");
  }

  function zhihuSecretDraft() { return state.zhihuSecretRevealed ? "" : $("access-secret").value.trim(); }
  function clearZhihuSecretInput() {
    $("access-secret").value = "";
    state.zhihuSecretRevealed = false;
    maskSecret("access-secret", "toggle-secret");
  }

  function editingModel() { return state.models.find((model) => model.id === state.editingModelId && !model.builtin); }
  function modelName(profile) {
    const label = string(profile?.label);
    const name = string(profile?.model);
    return label && name && label !== name ? `${label} · ${name}` : label || name;
  }
  function selectedAnalysisModel() {
    const id = $("analysis-model-select").value || state.defaultModel;
    return state.models.find((model) => model.id === id);
  }
  function changedEndpoint(model = editingModel()) {
    return Boolean(model && (model.provider !== $("model-provider").value || string(model.base_url).replace(/\/+$/, "") !== $("model-base-url").value.trim().replace(/\/+$/, "")));
  }
  function updateSettingsControls() {
    const locked = state.busy || !state.configLoaded;
    ["save-secret", "save-model", "model-select", "analysis-model-select", "model-profile-select"].forEach((id) => { $(id).disabled = locked; });
    $("manage-models").disabled = state.busy;
    $("article-manage-models").disabled = state.busy;
    $("settings-open").disabled = state.busy;
    ["access-secret", "model-label", "model-provider", "model-name"].forEach((id) => { $(id).disabled = state.busy; });
    $("connect-button").disabled = state.busy;
    $("research-toggle").disabled = state.busy;
    $("clear-secret").disabled = locked || !state.savedSecret;
    $("delete-model").disabled = locked || !editingModel();
    $("toggle-secret").disabled = state.busy || (!$("access-secret").value && !state.hasServerSecret);
    $("connect-button").textContent = state.busyAction === "connect" ? "正在验证…" :
      zhihuSecretDraft() ? "验证并保存密钥" : "验证密钥与额度";
    const external = $("model-provider").value === "openai_compatible";
    $("custom-api-fields").hidden = !external;
    ["model-base-url", "model-api-key", "clear-model-key"].forEach((id) => { $(id).disabled = state.busy || !external; });
    $("toggle-model-key").disabled = state.busy || !external || $("clear-model-key").checked || (!$("model-api-key").value && (!editingModel()?.has_api_key || changedEndpoint()));
  }
  function applyConfig(config) {
    if (!config || typeof config.has_secret !== "boolean" || !Array.isArray(config.models) || !config.models.length || !config.models.some((model) => model.id === config.default_model)) throw new Error("本地服务返回了无效配置，未确认保存结果。请刷新后重试。");
    state.hasServerSecret = config.has_secret;
    state.savedSecret = config.saved_secret === true;
    state.secretSource = string(config.secret_source);
    // Keep only public metadata: no returned object can accidentally retain a key.
    state.models = config.models.map((model) => ({ id: string(model.id), label: string(model.label), provider: string(model.provider), model: string(model.model), base_url: string(model.base_url), has_api_key: model.has_api_key === true, builtin: model.builtin === true }));
    state.defaultModel = config.default_model;
    state.configLoaded = true;
    $("secret-hint").textContent = state.hasServerSecret
      ? `${state.secretSource === "saved" ? "密钥已加密保存在本机，刷新后自动使用" : "服务端已配置环境密钥，此处可留空"}；配置存在不代表鉴权成功。临时输入可覆盖当前请求，密钥不进入浏览器存储或导出。`
      : "本机尚未保存密钥。输入后点击“验证并保存密钥”，成功后刷新即可继续使用。";
    $("access-secret").placeholder = state.hasServerSecret ? (state.savedSecret ? "已保存，留空即可使用" : "已配置环境密钥，留空即可使用") : "输入知乎 Access Secret";
    const defaultProfile = state.models.find((model) => model.id === state.defaultModel);
    const options = state.models.map((model) => `<option value="${escapeHtml(model.id)}">${escapeHtml(modelName(model))}</option>`).join("");
    $("model-select").innerHTML = options;
    $("model-select").value = state.defaultModel;
    const analysisSelect = $("analysis-model-select");
    const previousChoice = analysisSelect.value;
    analysisSelect.innerHTML = `<option value="">使用默认 · ${escapeHtml(defaultProfile.label || defaultProfile.model)}</option>${options}`;
    analysisSelect.value = state.models.some((model) => model.id === previousChoice) ? previousChoice : "";
    const articleChoice = $("article-model").value;
    $("article-model").innerHTML = analysisSelect.innerHTML;
    $("article-model").value = state.models.some((model) => model.id === articleChoice) ? articleChoice : "";
    renderArticleModelHint();
    $("model-profile-select").innerHTML = '<option value="">新增配置</option>' + state.models.filter((model) => !model.builtin).map((model) => `<option value="${escapeHtml(model.id)}">${escapeHtml(model.label || model.model)}</option>`).join("");
    $("model-profile-select").value = editingModel() ? state.editingModelId : "";
    renderModelHint();
    updateSelection();
    updateSettingsControls();
    updateArticleControls();
  }
  function renderModelHint() {
    const model = selectedAnalysisModel();
    if (!model) return;
    const destination = model.provider === "openai_compatible" ? model.base_url : "知乎直答";
    const evidence = $("research-toggle").checked ? "外部核验线索由知乎检索，需要 Access Secret。" : "本次分析仅使用已有核验证据。";
    $("model-hint").textContent = `正文、评论和证据将发送到 ${destination}，由 ${model.model} 分析。${evidence}`;
  }
  function loadModelEditor(id) {
    state.editingModelId = id;
    const model = editingModel();
    state.modelKeyRevealed = false;
    $("model-profile-select").value = model ? model.id : "";
    $("model-label").value = model?.label || "";
    $("model-provider").value = model?.provider || "openai_compatible";
    $("model-name").value = model?.model || "";
    $("model-base-url").value = model?.base_url || "";
    $("model-api-key").value = "";
    $("model-api-key").placeholder = model?.has_api_key ? "已保存；留空保留现有 API Key" : "可选：输入此服务的 API Key";
    $("clear-model-key").checked = false;
    $("model-key-hint").textContent = model?.has_api_key ? "已有独立 API Key。更换服务地址时需重新输入密钥，或勾选清除；不会沿用旧服务密钥。" : "单独配置此服务的密钥；不会使用知乎 Access Secret。免密的本地接口可留空。";
    maskSecret("model-api-key", "toggle-model-key");
    updateSettingsControls();
  }
  function customModelsPayload() {
    return state.models.filter((model) => !model.builtin).map(({ id, label, provider, model, base_url }) => ({ id, label, provider, model, base_url }));
  }
  async function persistSettings(payload) {
    const config = await request("/api/settings", payload);
    applyConfig(config);
    state.configRevision += 1;
  }
  async function toggleSecret(inputId, toggleId, target, hasStoredKey) {
    if (state.busy) return;
    const input = $(inputId);
    if (input.type === "text") {
      if (inputId === "access-secret" && state.zhihuSecretRevealed) clearZhihuSecretInput();
      else maskSecret(inputId, toggleId);
      updateSettingsControls();
      return;
    }
    if (!input.value && hasStoredKey) {
      setBusy(true, "settings");
      try {
        const data = await request("/api/secret/reveal", { target });
        if (typeof data.secret !== "string" || !data.secret) throw new Error("未读取到可显示的密钥，请检查本机配置。");
        input.value = data.secret;
        if (inputId === "access-secret") state.zhihuSecretRevealed = true;
        else state.modelKeyRevealed = true;
      } catch (error) { showStatus(error.message, "error"); return; }
      finally { setBusy(false); }
    }
    if (!input.value) return;
    input.type = "text";
    $(toggleId).textContent = "隐藏";
    $(toggleId).setAttribute("aria-pressed", "true");
  }

  function articleModel() {
    return state.models.find((model) => model.id === ($("article-model").value || state.defaultModel));
  }

  function renderArticleModelHint() {
    const model = articleModel();
    $("article-model-hint").textContent = !model ? "模型配置未就绪。" : model.provider === "zhihu"
      ? `正文和评论将发送到知乎直答（${model.model}），不调用知乎搜索。`
      : `正文和评论将发送到 ${model.base_url}（${model.model}），不使用知乎 Secret。`;
  }

  let pendingLinks = [];
  let articleOwnerUrl = "";
  const articleControls = ["article-url", "article-read", "article-reset", "article-title-input", "article-scope", "article-text", "article-comments", "link-input", "link-build", "link-download"];

  function updateArticleControls() {
    articleControls.forEach((id) => { $(id).disabled = state.busy; });
    $("article-model").disabled = state.busy || !state.configLoaded;
    $("article-analyze").disabled = state.busy || !articleModel();
    $("article-read").textContent = state.busyAction === "article-read" ? "正在读取…" : "读取知乎公开页";
    $("article-analyze").textContent = state.busyAction === "article-analyze" ? "正在分析…" : "分析本篇文章 ↗";
    $("article-section").setAttribute("aria-busy", String(state.busy));
  }

  function renderProgress() {
    const article = state.page === "article";
    $("analysis-progress").hidden = !state.busy || state.busyAction !== (article ? "article-analyze" : "analyze");
    $("analysis-progress-title").textContent = article ? "正在总结正文与评论样本" : "正在提炼观点并核验证据";
  }

  function setBusy(busy, action = "") {
    state.busy = busy;
    state.busyAction = busy ? action : "";
    document.querySelectorAll("#search-form input, #search-form select, #search-form button, #import-button, #demo-button, #select-all, #select-none, .source-select").forEach((element) => { element.disabled = busy; });
    $("search-button").innerHTML = busy && action === "search" ? "正在检索讨论…" : '<span aria-hidden="true">⌕</span> 搜索相关讨论';
    $("demo-button").textContent = busy && action === "demo" ? "正在加载…" : "查看虚构演示";
    $("import-button").textContent = busy && action === "import" ? "正在导入…" : "导入 JSON";
    renderProgress();
    $("workspace").setAttribute("aria-busy", String(busy));
    updateSelection();
    updateQueryButton();
    updateSettingsControls();
    updateArticleControls();
    renderPendingLinks();
  }

  function addQuery(value = "") {
    if ($("extra-queries").children.length >= 3) return;
    const row = document.createElement("div");
    row.className = "query-row";
    const input = document.createElement("input");
    input.type = "text";
    input.maxLength = 200;
    input.placeholder = "补充相关关键词";
    input.setAttribute("aria-label", "补充检索关键词");
    input.value = value;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "remove-query";
    button.textContent = "×";
    button.setAttribute("aria-label", "移除此关键词");
    button.addEventListener("click", () => { row.remove(); updateQueryButton(); });
    row.append(input, button);
    $("extra-queries").append(row);
    updateQueryButton();
    if (!state.busy) input.focus();
  }
  function updateQueryButton() {
    $("add-query").disabled = state.busy || $("extra-queries").children.length >= 3;
  }

  function installDataset(data, demo = false) {
    state.sources = asArray(data.sources);
    state.evidence = asArray(data.evidence);
    state.warnings = asArray(data.warnings);
    state.selected = new Set(state.sources.map((_, index) => index));
    state.demo = demo || state.sources.some((source) => source.provenance === "synthetic");
    $("event-input").value = string(data.event) || $("event-input").value;
    $("demo-notice").hidden = !(state.page === "topics" && state.demo);
    state.reports.topics = null;
    renderSources();
    renderReport();
  }

  function sourceScope(source) { return source.content_scope === "full" ? "全文" : "摘要"; }
  function commentsScope(source) { return source.comments_scope === "full" ? "完整评论" : source.comments_scope === "sample" ? "精选评论" : "未获取评论"; }
  function renderSources() {
    const sources = state.sources;
    $("source-count").textContent = `${sources.length} 篇`;
    $("materials-toolbar").hidden = sources.length === 0;
    $("materials-description").textContent = sources.length ? `已获取 ${sources.length} 篇材料 · ${state.evidence.length} 项补充证据` : "保留不同立场，让观点有上下文";
    $("material-warnings").hidden = state.warnings.length === 0;
    $("material-warnings").innerHTML = state.warnings.length ? `<div class="inline-warnings"><ul>${state.warnings.map((warning) => `<li>${escapeHtml(warning)}</li>`).join("")}</ul></div>` : "";
    $("sources-list").innerHTML = sources.length ? sources.map((source, index) => {
      const comments = asArray(source.comments);
      const date = readableDate(source.created_at);
      return `<article class="source-card"><div class="source-top"><input class="source-select" type="checkbox" data-source-index="${index}" aria-label="选择材料：${escapeHtml(source.title || `材料 ${index + 1}`)}" ${state.selected.has(index) ? "checked" : ""}><div class="source-body"><h3 class="source-title">${link(source.url, source.title || `材料 ${index + 1}`)}</h3><div class="source-meta"><span>${escapeHtml(source.author || "作者未提供")}</span><span>·</span><span>${source.kind === "article" ? "专栏文章" : "回答"}</span>${date ? `<span>·</span><span>${escapeHtml(date)}</span>` : ""}<span class="scope-badge ${source.content_scope === "full" ? "full" : ""}">${sourceScope(source)}</span><span class="scope-badge ${source.comments_scope === "sample" ? "sample" : ""}">${commentsScope(source)}${comments.length ? ` ${comments.length} 条` : ""}</span></div><p class="source-excerpt">${escapeHtml(source.text || "未获取正文内容")}</p><div class="source-bottom"><div class="engagement"><span>赞同 <b>${count(source.votes)}</b></span><span>评论 <b>${count(source.comment_count)}</b></span></div></div><details class="source-content"><summary>查看${sourceScope(source)}与评论</summary><div class="source-full-text">${escapeHtml(source.text || "此材料没有可用正文。")}</div>${source.content_scope !== "full" ? '<p class="field-hint">当前仅有摘要，可能缺失论证背景，无法替代完整原文。</p>' : ""}<h4 class="comments-heading">${commentsScope(source)} · 已获取 ${comments.length} 条</h4>${comments.map((comment) => `<div class="comment"><div class="comment-meta">${escapeHtml(comment.author || "评论者未提供")} · 赞同 ${count(comment.votes)} · ID ${escapeHtml(comment.id)}</div><p>${escapeHtml(comment.text)}</p>${comment.parent_id ? `<span class="parent-context">回复评论 ${escapeHtml(comment.parent_id)}${comments.some((item) => string(item.id) === string(comment.parent_id)) ? "（父评论在本材料中）" : "（未获取父评论，需注意上下文缺失）"}</span>` : ""}</div>`).join("") || '<p class="field-hint">尚无可分析的评论内容。</p>'}${source.comments_scope === "sample" ? '<p class="field-hint">精选评论并不代表完整讨论或公众意见分布。</p>' : ""}</details></div></div></article>`;
    }).join("") : '<div class="no-results"><strong>没有找到符合条件的材料</strong><p>尝试放宽赞同数或评论数、调整时间范围，或导入已有材料。</p></div>';
    updateSelection();
  }

  function updateSelection() {
    const selected = [...state.selected].map((index) => state.sources[index]).filter(Boolean);
    const commentCount = selected.reduce((sum, source) => sum + asArray(source.comments).length, 0);
    $("selection-count").textContent = `已选 ${selected.length} 篇`;
    $("analyze-summary").textContent = selected.length ? `${selected.length} 篇材料 · ${commentCount} 条已获取评论` : "尚未选择材料";
    const busyHints = {
      connect: "正在验证密钥与额度，请等待完成。验证不会自动搜索文章。",
      search: "正在搜索知乎讨论，请等待返回。获得的材料会自动勾选，再点击开始分析。",
      analyze: "正在提炼观点并核验证据，请保持页面打开，完成后会恢复按钮。",
      import: "正在导入材料，请等待完成。",
      demo: "正在加载虚构演示，请等待完成。",
    };
    const blockedReason = state.busy ? (busyHints[state.busyAction] || "当前请求正在处理，请等待完成。")
      : !selected.length ? (state.sources.length ? "请勾选至少一篇材料，或点击材料列表上方的“全选”。"
        : "先在左侧输入事件并点击“搜索相关讨论”，或导入材料。验证密钥不会自动加载文章；没有搜索结果时请放宽筛选。")
      : !state.configLoaded ? "模型配置未就绪，请查看模型选择下方的提示。" : "";
    $("analyze-hint").textContent = blockedReason || (selected.length > 20 || commentCount > 100 ? "单次最多分析 20 篇材料、100 条评论，请取消部分选择或精简导入材料。" : state.demo ? "当前为虚构材料，请先搜索或导入真实材料。" : selected.some((source) => source.content_scope !== "full") ? "包含摘要材料，相关观点可能无法得到完整评分。" : "分析会核验事实，并逐项说明评分依据。");
    const button = $("analyze-button");
    button.disabled = Boolean(blockedReason);
    button.textContent = state.busy ? (state.busyAction === "analyze" ? "正在分析…" : "等待当前操作…")
      : !selected.length ? (state.sources.length ? "先勾选材料" : "先搜索或导入材料")
      : !state.configLoaded ? "模型配置未就绪" : "开始分析";
    button.setAttribute("title", blockedReason || "使用本次选择的模型分析已勾选的材料。");
  }

  function reportList(title, items, className) {
    return `<section class="insight-box panel ${className || ""}"><h4>${title}</h4>${items.length ? `<ul>${items.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul>` : '<p class="muted small-text">当前材料尚不足以归纳。</p>'}</section>`;
  }

  function renderClaim(claim, index, report) {
    const reportSources = asArray(report.sources);
    const reportEvidence = asArray(report.evidence);
    const isScored = typeof claim.total_score === "number" && Number.isFinite(claim.total_score);
    const verdict = Object.hasOwn(verificationLabels, claim.verification) ? claim.verification : "unverified";
    const scoreStatus = claim.score_status_detail || statusLabels[claim.score_status] || claim.score_status || (isScored ? "已评分" : "证据不足，暂不评分");
    return `<article class="claim-card panel"><div class="claim-head"><div><div class="claim-labels"><span class="claim-number">观点 ${String(index + 1).padStart(2, "0")}</span><span class="type-badge">${escapeHtml(kindLabels[claim.kind] || "未分类")}</span><span class="verdict ${verdict}">${verificationLabels[verdict]}</span></div><h4>${escapeHtml(claim.statement)}</h4></div><div class="claim-score"><strong class="${isScored ? "" : "unscored"}">${isScored ? escapeHtml(Math.max(0, Math.min(100, claim.total_score))) : "暂不评分"}</strong>${isScored ? "<span>/ 100</span>" : ""}<small>证据置信度：${escapeHtml(confidenceLabels[claim.confidence] || "未提供")}</small></div></div><p class="score-explanation">${escapeHtml(scoreStatus)}</p><div class="position-columns"><div><h5>支持理由</h5><p>${escapeHtml(claim.support || "当前材料未提供明确支持理由。")}</p></div><div><h5>反对与限制</h5><p>${escapeHtml(claim.opposition || "当前材料未提供明确反对意见，不能据此判断没有反例。")}</p></div></div><div class="score-dimensions" aria-label="分项评分">${dimensions.map((dimension) => {
      const score = claim.scores && claim.scores[dimension.key];
      const level = score && Number.isInteger(score.level) && score.level >= 0 && score.level <= 4 ? score.level : null;
      return `<div class="dimension-row"><span class="dimension-name">${dimension.name} <small>(${dimension.weight})</small></span><span class="dimension-track" aria-hidden="true"><i style="width:${level === null ? 0 : level * 25}%"></i></span><span class="dimension-value">${level === null ? "—" : `${level} / 4`}</span><span class="dimension-reason">${escapeHtml(score && score.reason || "未提供评价依据")}</span></div>`;
    }).join("")}</div><details class="citations"><summary>查看原文引用与核验证据 · ${asArray(claim.source_refs).length} 处材料 / ${asArray(claim.evidence_refs).length} 项证据</summary><div class="citation-grid"><div class="citation-group"><h5>讨论中的原文引用</h5>${asArray(claim.source_refs).map((reference) => {
      const source = reportSources.find((item) => string(item.id) === string(reference.source_id));
      return `<div class="citation">${source ? link(source.url, source.title) : `未匹配材料 ${escapeHtml(reference.source_id)}`}<span class="relation">${reference.comment_id ? `评论 ID ${escapeHtml(reference.comment_id)}` : "正文"}${source ? ` · ${sourceScope(source)}` : ""}</span><blockquote>${escapeHtml(reference.quote || "未提供直接引用")}</blockquote></div>`;
    }).join("") || '<p class="muted small-text">尚无可追溯的原文引用。</p>'}</div><div class="citation-group"><h5>外部核验依据</h5>${asArray(claim.evidence_refs).map((reference) => {
      const evidence = reportEvidence.find((item) => string(item.id) === string(reference.evidence_id));
      return `<div class="citation">${evidence ? link(evidence.url, evidence.title) : `未匹配证据 ${escapeHtml(reference.evidence_id)}`}<span class="relation">${escapeHtml(relationLabels[reference.relation] || "关系未标明")}${evidence ? ` · ${evidence.scope === "full" ? "全文" : "摘要"}` : ""}</span><blockquote>${escapeHtml(reference.quote || "未提供直接引用")}</blockquote></div>`;
    }).join("") || '<p class="muted small-text">尚无独立外部证据，不应把讨论本身视为事实验证。</p>'}</div></div></details>${asArray(claim.warnings).length ? `<div class="claim-warnings">${claim.warnings.map((warning) => `<p>注意：${escapeHtml(warning)}</p>`).join("")}</div>` : ""}</article>`;
  }

  const articleStances = { support: "支持", oppose: "反对", context: "补充", question: "疑问", mixed: "分歧" };
  const articleGroups = [["正文要点", "points"], ["评论样本归纳", "themes"]];
  const articleScope = (report) => report.source.content_scope === "full" ? "已核对全文" : "摘录 / 未核对";

  function articleReportHtml(report) {
    const comments = asArray(report.source.comments);
    return `<section class="report-overview panel">
      <div class="report-kicker"><span class="ai-badge">单篇文章 · AI 归纳</span><span>${articleScope(report)} · ${comments.length} 条评论样本</span></div>
      <h3>${escapeHtml(report.event)}</h3><p class="article-source-link">${link(report.source.url, "查看原文")}</p>
      <div class="article-report-section"><h4>正文摘要</h4><p class="report-summary">${escapeHtml(report.summary)}</p></div>
      ${articleGroups.map(([title, key]) => `<div class="article-report-section"><h4>${title}</h4>${asArray(report[key]).length ? `<ol>${report[key].map((row) => `<li>${row.stance ? `<strong>${escapeHtml(articleStances[row.stance] || "评论主题")} · </strong>` : ""}${escapeHtml(row.text)}${row.quote ? `<blockquote>${escapeHtml(row.quote)}</blockquote>` : asArray(row.refs).map((ref) => `<blockquote>评论 ${escapeHtml(ref.comment_id)}：${escapeHtml(ref.quote)}</blockquote>`).join("")}</li>`).join("")}</ol>` : `<p class="field-hint">${key === "themes" && !comments.length ? "未提供评论，暂无评论分析。" : "未生成带原文引文的条目。"}</p>`}</div>`).join("")}
      <section class="report-limits"><h4>材料覆盖与局限</h4><ul>${asArray(report.warnings).map((row) => `<li>${escapeHtml(row)}</li>`).join("")}</ul></section>
    </section>`;
  }

  function renderReport() {
    const report = currentReport();
    const isArticle = state.page === "article";
    const model = modelName(report?.analysis_model);
    $("report-model").hidden = !model;
    $("report-model").textContent = model ? `分析模型：${model}` : "";
    $("report-actions").hidden = !report;
    $("report-title").textContent = isArticle ? "单篇文章分析报告" : "观点分析报告";
    $("report-step").textContent = isArticle ? "02" : "03";
    $("report-description").textContent = isArticle ? "正文主旨、评论主题与原话" : "观点、证据与评分";
    if (report?.report_type === "article") {
      $("report-content").innerHTML = articleReportHtml(report);
      return;
    }
    if (!report) {
      const heading = isArticle ? "等待单篇分析" : "等待主题报告";
      const description = isArticle ? "提交正文后，这里会显示文章主旨、正文要点和评论样本归纳。" : "选择讨论材料并分析后，这里会显示共识、分歧、核验状态与观点评分。";
      $("report-content").innerHTML = `<div class="report-placeholder panel"><span aria-hidden="true">◎</span><div><h3>${heading}</h3><p>${description}</p></div></div>`;
      return;
    }
    const claims = asArray(report.claims);
    const sources = asArray(report.sources);
    const evidence = asArray(report.evidence);
    const coverage = report.coverage || {};
    const warnings = [...new Set([
      ...asArray(report.warnings),
      ...(sources.some((source) => source.content_scope !== "full") ? ["部分材料仅为摘要，观点或论证上下文可能不完整。"] : []),
      ...(sources.some((source) => source.comments_scope !== "full") ? ["评论并非完整采样，不能据此推断知乎整体或公众意见比例。"] : []),
      "这是 AI 辅助评价。分数反映当前材料与证据下的观点质量，不代表作者能力或客观真理的概率。",
    ])];
    const coverageItems = [[coverage.source_count ?? sources.length, "分析材料"], [coverage.full_text_count ?? sources.filter((source) => source.content_scope === "full").length, "全文材料"], [coverage.comment_count ?? sources.reduce((sum, source) => sum + asArray(source.comments).length, 0), "已获取评论"], [coverage.claim_count ?? claims.length, "提炼观点"], [coverage.scored_count ?? claims.filter((claim) => typeof claim.total_score === "number").length, "已评分观点"]];
    $("report-content").innerHTML = `<section class="report-overview panel"><div class="report-kicker"><span class="ai-badge">AI 辅助评价</span>${report.demo ? '<span class="demo-badge">虚构离线演示 · 预制结果</span>' : ""}<span>${escapeHtml(readableDate(report.generated_at))}</span></div><h3>${escapeHtml(report.event || "事件观点报告")}</h3><p class="report-summary">${escapeHtml(report.summary || "尚无事件摘要。")}</p><div class="coverage-grid">${coverageItems.map(([value, label]) => `<div class="coverage-item"><strong>${count(value, "0")}</strong><span>${label}</span></div>`).join("")}</div></section><div class="overview-columns">${reportList("讨论中的共识", asArray(report.consensus), "consensus")}${reportList("值得关注的分歧", asArray(report.disagreements), "disagreement")}</div>${asArray(report.open_questions).length ? `<section class="open-questions panel"><h4>仍需回答的问题</h4><ul>${report.open_questions.map((question) => `<li>${escapeHtml(question)}</li>`).join("")}</ul></section>` : ""}<h3 class="claims-title">逐项观点与评分 <span>不对不同观点取平均分；缺乏依据时保留未知。</span></h3>${claims.length ? claims.map((claim, index) => renderClaim(claim, index, report)).join("") : '<div class="panel no-results">未提炼出可独立评价的观点。</div>'}<section class="report-limits"><h4>材料覆盖与判断局限</h4><ul>${warnings.map((warning) => `<li>${escapeHtml(warning)}</li>`).join("")}</ul></section><details class="report-appendix panel"><summary>来源清单 · ${sources.length} 篇材料 / ${evidence.length} 项外部证据</summary><ul class="appendix-list">${sources.map((source) => `<li>${link(source.url, source.title)}<div class="source-meta"><span>材料 ID ${escapeHtml(source.id)}</span><span>${sourceScope(source)} · ${commentsScope(source)}</span><span>赞同 ${count(source.votes)} · 评论 ${count(source.comment_count)}</span></div></li>`).join("")}${evidence.map((item) => `<li>${link(item.url, item.title)}<div class="source-meta"><span>证据 ID ${escapeHtml(item.id)}</span><span>${item.scope === "full" ? "全文" : "摘要"}</span>${item.published_at ? `<span>${escapeHtml(readableDate(item.published_at))}</span>` : ""}</div></li>`).join("")}</ul></details>`;
  }

  function mdText(value) {
    return string(value).replace(/\r\n?/g, "\n").replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/g, "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/[\\`*_{}\[\]#|~]/g, "\\$&").replace(/^(\s*)([-+] |\d+\. )/gm, "$1\\$2");
  }
  function mdLink(url, title) {
    const safe = safeUrl(url);
    return safe ? `[${mdText(title || safe).replace(/\n/g, " ")}](<${safe.replace(/[<>\s\\]/g, (character) => encodeURIComponent(character))}>)` : mdText(title || "未提供有效链接");
  }
  function markdownArticle(report) {
    const lines = [`# ${mdText(report.event)}`, "", `来源：${mdLink(report.source.url, "查看原文")}`, "",
      `正文范围：${articleScope(report)}；评论样本：${asArray(report.source.comments).length} 条`, "",
      `分析模型：${mdText(modelName(report.analysis_model))}`, "", `生成时间：${mdText(report.generated_at)}`, "",
      "## 正文摘要", "", mdText(report.summary), ""];
    for (const [title, key] of articleGroups) {
      lines.push(`## ${title}`, "");
      const rows = asArray(report[key]);
      if (!rows.length) lines.push(key === "themes" && !asArray(report.source.comments).length ? "未提供评论。" : "未生成带原文引文的条目。", "");
      for (const row of rows) {
        lines.push(`- ${row.stance ? `${mdText(articleStances[row.stance] || "评论主题")}：` : ""}${mdText(row.text).replace(/\n/g, "\n  ")}`, "");
        const quotes = row.quote ? [row.quote] : asArray(row.refs).map((ref) => `评论 ${ref.comment_id}：${ref.quote}`);
        for (const quote of quotes) lines.push(...mdText(quote).split("\n").map((line) => `  > ${line}`), "");
      }
    }
    lines.push("## 材料覆盖与局限", "", ...asArray(report.warnings).map((row) => `- ${mdText(row)}`), "");
    return lines.join("\n");
  }

  function markdownReport(report) {
    if (report.report_type === "article") return markdownArticle(report);
    const lines = [`# ${mdText(report.event || "事件观点报告")}`, "", "> AI 辅助评价：评分反映当前材料与证据下的观点质量，不代表客观真理的概率。", ""];
    if (report.demo) lines.push("> **虚构离线演示：内容、证据和评分均为预制，不代表真实知乎讨论。**", "");
    const model = modelName(report.analysis_model);
    if (model) lines.push(`分析模型：${mdText(model)}`, "");
    lines.push(`生成时间：${mdText(report.generated_at || "未提供")}`, "", mdText(report.summary), "");
    for (const [title, key] of [["讨论中的共识", "consensus"], ["主要分歧", "disagreements"], ["仍需回答的问题", "open_questions"]]) {
      lines.push(`## ${title}`, "", ...(asArray(report[key]).length ? asArray(report[key]).map((item) => `- ${mdText(item).replace(/\n/g, "\n  ")}`) : ["当前材料未提供。"]), "");
    }
    lines.push("## 逐项观点与评分", "", "不对不同观点取平均分。赞同数和评论数只用于筛选，不进入正确性评分。", "");
    asArray(report.claims).forEach((claim, index) => {
      lines.push(`### ${index + 1}. ${mdText(claim.statement)}`, "", `类型：${mdText(kindLabels[claim.kind] || claim.kind)}；核验：${mdText(verificationLabels[claim.verification] || claim.verification)}；证据置信度：${mdText(confidenceLabels[claim.confidence] || "未提供")}`, "", `观点质量分：${typeof claim.total_score === "number" ? `${claim.total_score} / 100` : "暂不评分"}`, "", `评分状态：${mdText(claim.score_status_detail || statusLabels[claim.score_status] || claim.score_status)}`, "", `支持理由：${mdText(claim.support)}`, "", `反对与限制：${mdText(claim.opposition)}`, "", "| 维度 | 权重 | 等级（0–4） | 理由 |", "| --- | ---: | ---: | --- |");
      dimensions.forEach((dimension) => {
        const score = claim.scores && claim.scores[dimension.key];
        lines.push(`| ${dimension.name} | ${dimension.weight} | ${score && score.level != null ? mdText(score.level) : "—"} | ${mdText(score && score.reason || "未提供").replace(/\n/g, " / ")} |`);
      });
      lines.push("", "**原文引用**", "");
      if (!asArray(claim.source_refs).length) lines.push("未提供可追溯的引用。", "");
      asArray(claim.source_refs).forEach((reference) => {
        const source = asArray(report.sources).find((item) => string(item.id) === string(reference.source_id));
        lines.push(`- ${source ? mdLink(source.url, source.title) : `材料 ${mdText(reference.source_id)}`}；${reference.comment_id ? `评论 ID ${mdText(reference.comment_id)}` : "正文"}`, "", ...mdText(reference.quote || "未提供引用文字").split("\n").map((line) => `  > ${line}`), "");
      });
      lines.push("**核验证据**", "");
      if (!asArray(claim.evidence_refs).length) lines.push("未提供独立外部证据。", "");
      asArray(claim.evidence_refs).forEach((reference) => {
        const evidence = asArray(report.evidence).find((item) => string(item.id) === string(reference.evidence_id));
        lines.push(`- ${evidence ? mdLink(evidence.url, evidence.title) : `证据 ${mdText(reference.evidence_id)}`}；${mdText(relationLabels[reference.relation] || reference.relation)}`, "", ...mdText(reference.quote || "未提供引用文字").split("\n").map((line) => `  > ${line}`), "");
      });
      asArray(claim.warnings).forEach((warning) => lines.push(`注意：${mdText(warning)}`, ""));
    });
    lines.push("## 覆盖范围与判断局限", "", "```json", JSON.stringify(report.coverage || {}, null, 2), "```", "", ...asArray(report.warnings).map((warning) => `- ${mdText(warning).replace(/\n/g, "\n  ")}`), "", "- 摘要可能缺失论证背景；精选评论不代表完整讨论或公众意见比例。", "- 认知深度评价机制、反例与适用条件，不表示公众认知程度。", "", "## 附录：原始材料与评论", "");
    asArray(report.sources).forEach((source, index) => {
      lines.push(`### 材料 ${index + 1}：${mdText(source.title)}`, "", `来源：${mdLink(source.url, source.url || source.title)}`, "", `ID：${mdText(source.id)}；作者：${mdText(source.author || "未提供")}；内容范围：${sourceScope(source)}；评论范围：${commentsScope(source)}`, "", `赞同数：${count(source.votes)}；评论总数：${count(source.comment_count)}；获取评论数：${asArray(source.comments).length}`, "", `发布时间：${mdText(source.created_at || "未提供")}；采集时间：${mdText(source.collected_at || "未提供")}`, "", mdText(source.text || "未获取正文"), "", "**已获取评论**", "");
      if (!asArray(source.comments).length) lines.push("未获取评论。", "");
      asArray(source.comments).forEach((comment) => lines.push(`- 评论 ID：${mdText(comment.id)}；作者：${mdText(comment.author || "未提供")}；赞同数：${count(comment.votes)}${comment.parent_id ? `；回复评论：${mdText(comment.parent_id)}` : ""}`, "", ...mdText(comment.text).split("\n").map((line) => `  > ${line}`), ""));
    });
    lines.push("## 附录：外部证据", "");
    if (!asArray(report.evidence).length) lines.push("没有已获取的外部证据。", "");
    asArray(report.evidence).forEach((evidence, index) => lines.push(`### 证据 ${index + 1}：${mdText(evidence.title)}`, "", `来源：${mdLink(evidence.url, evidence.url || evidence.title)}`, "", `ID：${mdText(evidence.id)}；内容范围：${evidence.scope === "full" ? "全文" : "摘要"}；发布时间：${mdText(evidence.published_at || "未提供")}`, "", mdText(evidence.text || "未获取证据正文"), ""));
    return lines.join("\n");
  }

  function download(content, extension, type, suffix = "观点报告") {
    const event = suffix === "观点报告" ? currentReport()?.event : suffix === "待补链接" ? "知见" : $("event-input").value;
    const filename = `${string(event || "知乎事件").replace(/[<>:"/\\|?*\u0000-\u001F]/g, "_").slice(0, 70)}-${suffix}.${extension}`;
    const blob = new Blob([content], { type });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = filename;
    document.body.append(anchor);
    anchor.click();
    anchor.remove();
    // The click dispatch has consumed the URL; no timers or persistent browser storage are needed.
    URL.revokeObjectURL(url);
  }

  $("access-secret").addEventListener("input", () => {
    state.zhihuSecretRevealed = false;
    state.credentialRevision += 1;
    clearConnection("密钥已变更，知乎连接需重新验证。");
    showStatus("");
    updateSettingsControls();
  });
  $("toggle-secret").addEventListener("click", () => toggleSecret("access-secret", "toggle-secret", "zhihu", state.hasServerSecret));
  $("save-secret").addEventListener("click", async () => {
    if (state.busy || !state.configLoaded) return;
    const secret = zhihuSecretDraft();
    if (!secret) { showStatus("请先输入要保存的知乎 Access Secret。", "error"); $("access-secret").focus(); return; }
    setBusy(true, "settings");
    try {
      await persistSettings({ zhihu_secret: secret });
      clearZhihuSecretInput();
      state.credentialRevision += 1;
      clearConnection("密钥已保存，知乎连接需重新验证。");
      showStatus("知乎密钥已加密保存在本机，刷新后无需重新输入。保存不代表鉴权成功，可点击“验证密钥与额度”。", "success");
    } catch (error) { showStatus(`密钥未确认保存：${error.message}`, "error"); }
    finally { setBusy(false); }
  });
  $("clear-secret").addEventListener("click", async () => {
    if (state.busy || !state.configLoaded || !state.savedSecret) return;
    setBusy(true, "settings");
    try {
      await persistSettings({ clear_zhihu_secret: true });
      clearZhihuSecretInput();
      state.credentialRevision += 1;
      clearConnection("已清除本机保存的知乎密钥，连接需重新验证。");
      showStatus(state.hasServerSecret ? "已清除本机保存的密钥。服务端环境变量仍提供密钥，可继续使用；环境变量需在服务端修改。" : "已清除本机保存的知乎密钥。", "success");
    } catch (error) { showStatus(`未能清除密钥：${error.message}`, "error"); }
    finally { setBusy(false); }
  });
  $("model-select").addEventListener("change", async () => {
    if (state.busy || !state.configLoaded) return;
    const selected = $("model-select").value;
    const previous = state.defaultModel;
    setBusy(true, "settings");
    $("model-status").textContent = "正在保存默认分析模型…";
    try {
      await persistSettings({ default_model: selected });
      $("model-status").textContent = "默认分析模型已保存，刷新后继续使用。尚未验证该模型接口。";
    } catch (error) {
      $("model-select").value = previous;
      $("model-status").textContent = "模型选择未保存，已恢复之前的默认模型。";
      showStatus(error.message, "error");
    } finally { setBusy(false); }
  });
  $("analysis-model-select").addEventListener("change", renderModelHint);
  function openSettings(manage = false) {
    if (state.busy) return;
    $("settings-dialog").showModal();
    if (manage) {
      $("connection-settings").open = true;
      $("model-settings").open = true;
      $("model-settings").scrollIntoView({ block: "nearest" });
      if (state.configLoaded) $("model-profile-select").focus();
    }
  }
  $("settings-open").addEventListener("click", () => openSettings());
  $("settings-close").addEventListener("click", () => $("settings-dialog").close());
  $("manage-models").addEventListener("click", () => openSettings(true));
  $("article-manage-models").addEventListener("click", () => openSettings(true));
  $("model-profile-select").addEventListener("change", () => { if (!state.busy) loadModelEditor($("model-profile-select").value); });
  $("research-toggle").addEventListener("change", renderModelHint);
  $("model-provider").addEventListener("change", () => {
    if (state.modelKeyRevealed || $("model-provider").value === "zhihu") $("model-api-key").value = "";
    state.modelKeyRevealed = false;
    maskSecret("model-api-key", "toggle-model-key");
    updateSettingsControls();
  });
  $("model-base-url").addEventListener("input", () => {
    if (state.modelKeyRevealed && changedEndpoint()) {
      $("model-api-key").value = "";
      state.modelKeyRevealed = false;
      maskSecret("model-api-key", "toggle-model-key");
    }
    updateSettingsControls();
  });
  $("model-api-key").addEventListener("input", () => {
    state.modelKeyRevealed = false;
    if ($("model-api-key").value) $("clear-model-key").checked = false;
    updateSettingsControls();
  });
  $("clear-model-key").addEventListener("change", () => {
    if ($("clear-model-key").checked) {
      $("model-api-key").value = "";
      state.modelKeyRevealed = false;
      maskSecret("model-api-key", "toggle-model-key");
    }
    updateSettingsControls();
  });
  $("toggle-model-key").addEventListener("click", () => {
    if ($("model-provider").value !== "openai_compatible" || $("clear-model-key").checked) return;
    return toggleSecret("model-api-key", "toggle-model-key", state.editingModelId, editingModel()?.has_api_key && !changedEndpoint());
  });
  $("save-model").addEventListener("click", async () => {
    if (state.busy || !state.configLoaded) return;
    const provider = $("model-provider").value;
    const previous = editingModel();
    const profile = { id: previous?.id || `custom-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`, label: $("model-label").value.trim(), provider, model: $("model-name").value.trim(), base_url: provider === "openai_compatible" ? $("model-base-url").value.trim() : "" };
    if (!profile.label || !profile.model) { showStatus("请填写配置名称和模型 ID。", "error"); return; }
    if (provider === "openai_compatible") {
      if (!safeUrl(profile.base_url)) { showStatus("请填写有效的 Base URL，包含 http:// 或 https://。", "error"); $("model-base-url").focus(); return; }
      const key = state.modelKeyRevealed ? "" : $("model-api-key").value.trim();
      if (key) profile.api_key = key;
      if ($("clear-model-key").checked) profile.clear_api_key = true;
      if (previous?.has_api_key && changedEndpoint(previous) && !key && !profile.clear_api_key) { showStatus("服务地址已变更。请重新输入新服务的 API Key，或勾选“保存时清除已有 API Key”。", "error"); return; }
    } else if (previous?.has_api_key) profile.clear_api_key = true;
    const models = customModelsPayload().filter((model) => model.id !== profile.id);
    models.push(profile);
    setBusy(true, "settings");
    try {
      await persistSettings({ models });
      loadModelEditor(profile.id);
      $("model-status").textContent = "模型配置已保存，可在“本次分析模型”中选择。";
      showStatus("自定义模型配置已保存到本机；API Key 输入已清空，保存的密钥会自动使用。", "success");
    } catch (error) { showStatus(`模型配置未确认保存：${error.message}`, "error"); }
    finally { setBusy(false); }
  });
  $("delete-model").addEventListener("click", async () => {
    if (state.busy || !state.configLoaded || !editingModel()) return;
    const id = state.editingModelId;
    const models = customModelsPayload().filter((model) => model.id !== id);
    const payload = { models };
    if (state.defaultModel === id) payload.default_model = state.models.find((model) => model.builtin).id;
    setBusy(true, "settings");
    try {
      await persistSettings(payload);
      loadModelEditor("");
      $("model-status").textContent = "已删除模型配置及其保存的 API Key。";
      showStatus("自定义模型配置已删除。", "success");
    } catch (error) { showStatus(`未能删除模型配置：${error.message}`, "error"); }
    finally { setBusy(false); }
  });
  $("connect-button").addEventListener("click", async () => {
    if (state.busy) return;
    const secret = zhihuSecretDraft();
    if (!secret && state.hasServerSecret === false) {
      clearConnection("尚未填写 Access Secret，也没有服务端密钥配置。");
      showStatus("请从知乎开放平台个人中心复制 Access Secret，在本页填写后验证。密钥不要发送到聊天中。", "error");
      $("access-secret").focus();
      return;
    }
    const revision = state.credentialRevision;
    clearConnection("正在验证知乎鉴权并查询额度…");
    setBusy(true, "connect");
    showStatus("");
    try {
      const data = await request("/api/connect", secret ? { secret, save_secret: true } : { secret });
      if (revision !== state.credentialRevision) return;
      if (data.connected !== true || data.capabilities?.authentication !== "verified" || !Array.isArray(data.quotas)) {
        throw new Error("知乎连接验证未返回有效确认，请重试。");
      }
      state.authVerified = true;
      state.quotas = data.quotas.filter((quota) => quota && typeof quota === "object");
      renderConnection();
      if (secret) {
        try {
          if (data.saved_config?.saved_secret !== true) throw new Error(data.save_error || "请点击“保存密钥”重试。");
          applyConfig(data.saved_config);
          state.configRevision += 1;
          clearZhihuSecretInput();
          showStatus("知乎鉴权已验证，密钥已加密保存在本机。刷新后无需重新输入。", "success");
        } catch (error) { showStatus(`知乎鉴权已验证，但密钥未确认保存：${error.message}`, "error"); }
      } else {
        showStatus("知乎鉴权已验证，额度已查询。可以输入事件并搜索真实讨论。", "success");
      }
    } catch (error) {
      if (revision === state.credentialRevision) {
        clearConnection("知乎连接未验证成功，请检查密钥、账号权限或网络后重试。");
        showStatus(error.message, "error");
      }
    } finally { setBusy(false); }
  });

  function articleStatus(message, isError = false) {
    $("article-status").textContent = message;
    $("article-status").classList.toggle("article-error", isError);
  }

  function hasArticleDraft() {
    return ["article-title-input", "article-text", "article-comments"].some((id) => $(id).value.trim());
  }

  function checkArticleDraft(address) {
    if (hasArticleDraft() && articleOwnerUrl && articleOwnerUrl !== address) {
      throw new Error("链接已更换。请先保存或清空上一条链接的正文和评论，再填入新材料。");
    }
  }

  function renderPendingLinks() {
    const list = $("link-list");
    list.hidden = !pendingLinks.length;
    $("link-download").hidden = list.hidden;
    list.innerHTML = pendingLinks.map((url, index) => `<li>${link(url, url)} <button class="text-button" type="button" data-link-index="${index}" ${state.busy ? "disabled" : ""}>填入单篇分析</button></li>`).join("");
  }

  $("article-model").addEventListener("change", renderArticleModelHint);
  $("article-reset").addEventListener("click", () => {
    if (state.busy) return;
    for (const id of ["article-title-input", "article-text", "article-comments"]) $(id).value = "";
    $("article-scope").value = "excerpt";
    articleOwnerUrl = "";
    articleStatus("已清空正文和评论，链接保留。");
  });
  for (const id of ["article-title-input", "article-text", "article-comments"]) {
    $(id).addEventListener("input", () => {
      if (!hasArticleDraft()) articleOwnerUrl = "";
      else if (!articleOwnerUrl) articleOwnerUrl = $("article-url").value.trim();
    });
  }
  $("article-url").addEventListener("input", () => {
    const address = $("article-url").value.trim();
    try { checkArticleDraft(address); articleStatus("可读取知乎公开页，或粘贴正文和评论。"); }
    catch (error) { articleStatus(error.message, true); }
  });
  $("article-read").addEventListener("click", async () => {
    if (state.busy) return;
    const url = $("article-url").value.trim();
    if (!url) { articleStatus("请先输入文章链接。", true); $("article-url").focus(); return; }
    try { checkArticleDraft(url); }
    catch (error) { articleStatus(error.message, true); return; }
    const hadDraft = hasArticleDraft();
    setBusy(true, "article-read");
    articleStatus("正在尝试读取知乎公开页…");
    try {
      const page = await request("/api/article/read", { url });
      if (!page || !string(page.text).trim() || !safeUrl(page.url)) throw new Error("公开页未返回可用正文。");
      $("article-url").value = page.url;
      articleOwnerUrl = page.url;
      if (!$("article-title-input").value.trim()) $("article-title-input").value = string(page.title);
      if (!$("article-text").value.trim()) { $("article-text").value = page.text; $("article-scope").value = "excerpt"; }
      if (!$("article-comments").value.trim()) $("article-comments").value = asArray(page.comments).join("\n");
      articleStatus(`${hadDraft ? "已保留现有草稿，仅补空白字段。" : "已预填公开页材料。"}${asArray(page.warnings).join(" ")}`);
    } catch (error) { articleStatus(error.message, true); }
    finally { setBusy(false); }
  });
  $("article-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (state.busy) return;
    const model = articleModel();
    const url = $("article-url").value.trim();
    const body = $("article-text").value.trim();
    if (!model || !url || !body) { articleStatus("请填写文章链接、正文或摘录，并选择分析模型。", true); return; }
    try { checkArticleDraft(url); }
    catch (error) { articleStatus(error.message, true); return; }
    const payload = { url, title: $("article-title-input").value.trim(), text: body,
      content_scope: $("article-scope").value || "excerpt", comments: $("article-comments").value, model: model.id };
    const secret = model.provider === "zhihu" ? zhihuSecretDraft() : "";
    if (secret) payload.secret = secret;
    articleOwnerUrl = url;
    articleStatus("正在归纳正文和评论样本…");
    setBusy(true, "article-analyze");
    try {
      const data = await request("/api/article/analyze", payload);
      if (data?.report?.report_type !== "article" || !data.report.source) throw new Error("服务未返回可用的单篇报告。");
      state.reports.article = data.report;
      articleStatus("单篇分析已完成。");
      if (state.page === "article") {
        renderReport();
        $("report-section").scrollIntoView({ behavior: "smooth", block: "start" });
      }
    } catch (error) { articleStatus(error.message, true); }
    finally { setBusy(false); }
  });
  $("link-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (state.busy || !$("link-input").value.trim()) return;
    const links = $("link-input").value;
    setBusy(true, "links");
    try {
      const data = await request("/api/links", { links });
      pendingLinks = asArray(data.links).filter((url) => Boolean(safeUrl(url)));
      const invalid = asArray(data.invalid_lines);
      $("link-status").textContent = `待补 ${pendingLinks.length} 条，去重 ${data.duplicates || 0} 条。${invalid.length ? ` 无效链接在第 ${invalid.join("、")} 行。` : ""}`;
    } catch (error) { $("link-status").textContent = error.message; }
    finally { setBusy(false); }
  });
  $("link-list").addEventListener("click", (event) => {
    const index = event.target.dataset.linkIndex;
    if (state.busy || index === undefined || !pendingLinks[index]) return;
    const url = pendingLinks[index];
    if (hasArticleDraft() && url !== $("article-url").value.trim()) {
      $("link-status").textContent = "单篇分析已有草稿。请先清空正文和评论，再填入其他链接。";
      return;
    }
    $("article-url").value = url;
    articleStatus("已填入候选链接。");
    $("article-url").focus();
  });
  $("link-download").addEventListener("click", () => {
    if (!state.busy && pendingLinks.length) download(`${pendingLinks.join("\n")}\n`, "txt", "text/plain;charset=utf-8", "待补链接");
  });

  $("add-query").addEventListener("click", () => addQuery());
  $("search-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (state.busy) return;
    const topic = $("event-input").value.trim();
    const startDate = $("start-date").value;
    const endDate = $("end-date").value;
    if (!topic) { showStatus("请先输入要分析的事件或讨论主题。", "error"); $("event-input").focus(); return; }
    if (startDate && endDate && startDate > endDate) { showStatus("开始日期不能晚于结束日期。", "error"); return; }
    const queries = [...new Set([...$("extra-queries").querySelectorAll("input")].map((input) => input.value.trim()).filter((query) => query && query !== topic))];
    const body = { event: topic, queries, min_votes: Number($("min-votes").value) || 0, min_comments: Number($("min-comments").value) || 0, start_date: startDate, end_date: endDate, secret: zhihuSecretDraft() };
    const revision = state.credentialRevision;
    showStatus("正在按关键词检索相关讨论。获取的正文或评论可能只是摘要与精选内容。");
    setBusy(true, "search");
    try {
      const data = await request("/api/search", body);
      installDataset(data);
      if (revision === state.credentialRevision) { state.searchVerified = true; renderConnection(); }
      showStatus(`检索完成，获得 ${state.sources.length} 篇材料。请选择需要分析的内容。`, "success");
    } catch (error) {
      if (revision === state.credentialRevision) clearConnection("最近一次知乎搜索失败，请重新验证密钥与额度。");
      showStatus(error.message, "error");
    }
    finally { setBusy(false); }
  });

  $("demo-button").addEventListener("click", async () => {
    if (state.busy) return;
    showStatus("");
    setBusy(true, "demo");
    try {
      const data = await request("/api/demo");
      installDataset(data, true);
      if (data.report) {
        state.reports.topics = { ...data.report, demo: true };
        renderReport();
      }
      showStatus("已加载虚构的离线示例及预制报告，没有联网检索或调用 AI。", "success");
    } catch (error) { showStatus(error.message, "error"); }
    finally { setBusy(false); }
  });

  $("import-button").addEventListener("click", () => { if (!state.busy) $("import-file").click(); });
  $("import-file").addEventListener("change", async () => {
    const file = $("import-file").files[0];
    if (!file || state.busy) return;
    setBusy(true, "import");
    showStatus("");
    try {
      if (file.size > 2 * 1024 * 1024) throw new Error("材料文件超过 2 MB，请拆分或减少内容后导入。服务端限制以包含 dataset 包裹字段的完整 JSON 请求大小为准。");
      let dataset;
      try { dataset = JSON.parse(await file.text()); }
      catch { throw new Error("文件不是有效的 JSON。请检查格式后重新导入。"); }
      if (!dataset || typeof dataset !== "object" || Array.isArray(dataset)) throw new Error("材料应为包含 event、sources 和 evidence 字段的 JSON 对象。");
      const data = await request("/api/import", { dataset });
      installDataset(data);
      showStatus(`已导入 ${state.sources.length} 篇材料和 ${state.evidence.length} 项证据。请核对内容范围后开始分析。`, "success");
    } catch (error) { showStatus(error.message, "error"); }
    finally { $("import-file").value = ""; setBusy(false); }
  });

  $("sources-list").addEventListener("change", (event) => {
    if (!event.target.matches(".source-select")) return;
    const index = Number(event.target.dataset.sourceIndex);
    if (event.target.checked) state.selected.add(index); else state.selected.delete(index);
    updateSelection();
  });
  $("select-all").addEventListener("click", () => {
    state.selected = new Set(state.sources.map((_, index) => index));
    document.querySelectorAll(".source-select").forEach((input) => { input.checked = true; });
    updateSelection();
  });
  $("select-none").addEventListener("click", () => {
    state.selected.clear();
    document.querySelectorAll(".source-select").forEach((input) => { input.checked = false; });
    updateSelection();
  });

  $("analyze-button").addEventListener("click", async () => {
    if (state.busy || !state.selected.size) return;
    const model = selectedAnalysisModel();
    if (!model) { showStatus("请先读取模型配置并选择本次分析模型。", "error"); return; }
    const topic = $("event-input").value.trim();
    if (!topic) { showStatus("请输入本次分析的事件名称。", "error"); $("event-input").focus(); return; }
    const selectedSources = [...state.selected].map((index) => state.sources[index]);
    const selectedComments = selectedSources.reduce((sum, source) => sum + asArray(source.comments).length, 0);
    if (selectedSources.length > 20 || selectedComments > 100) {
      showStatus(`当前选择 ${selectedSources.length} 篇材料、${selectedComments} 条评论。单次分析上限为 20 篇材料、100 条评论，请取消部分选择或精简导入材料后重试。`, "error");
      scrollToStatus();
      return;
    }
    const body = { event: topic, sources: selectedSources, evidence: state.evidence, secret: zhihuSecretDraft(), model: model.id, research: $("research-toggle").checked };
    state.reports.topics = null;
    renderReport();
    showStatus(state.demo ? "当前材料为虚构演示。真实分析需要先搜索或导入真实材料，后端会校验材料与密钥。" : `正在使用 ${modelName(model)} 提炼观点并核验事实，请保持页面打开。`);
    setBusy(true, "analyze");
    $("report-section").scrollIntoView({ behavior: "smooth", block: "start" });
    try {
      const data = await request("/api/analyze", body);
      if (!data.report || typeof data.report !== "object") throw new Error("服务未返回可用报告。请查看服务日志后重试。");
      state.reports.topics = data.report;
      renderReport();
      showStatus(`分析完成，提炼出 ${asArray(data.report.claims).length} 项观点。请结合原文和核验证据阅读评分。`, "success");
    } catch (error) { showStatus(error.message, "error"); scrollToStatus(); }
    finally { setBusy(false); }
  });

  $("export-materials").addEventListener("click", () => download(JSON.stringify({ event: $("event-input").value.trim(), sources: state.sources, evidence: state.evidence }, null, 2), "json", "application/json;charset=utf-8", "分析材料"));
  $("export-json").addEventListener("click", () => { const report = currentReport(); if (report) download(JSON.stringify(report, null, 2), "json", "application/json;charset=utf-8"); });
  $("export-markdown").addEventListener("click", () => { const report = currentReport(); if (report) download(markdownReport(report), "md", "text/markdown;charset=utf-8"); });

  $("nav-topics").addEventListener("click", (event) => changePage("topics", event));
  $("nav-article").addEventListener("click", (event) => changePage("article", event));
  window.addEventListener("popstate", () => {
    state.page = pageFromLocation();
    showStatus("");
    renderPage();
  });
  state.page = pageFromLocation();
  renderPage();

  updateSelection();
  loadModelEditor("");
  updateArticleControls();
  window.addEventListener("pagehide", () => { if (state.activeRequest) state.activeRequest.abort(); });
  const initialConfigRevision = state.configRevision;
  request("/api/config", undefined, false).then((config) => {
    if (state.configRevision !== initialConfigRevision) return;
    applyConfig(config);
    $("model-status").textContent = "切换默认模型会自动保存。本次分析也可以单独指定模型。";
  }).catch((error) => {
    $("secret-hint").textContent = "本机配置读取失败，尚未确认已保存的密钥。输入的密钥仍可用于当前请求，请刷新后重试配置读取。";
    $("model-status").textContent = "模型配置读取失败，保存功能暂不可用。请检查本地服务并刷新。";
    $("analysis-model-select").innerHTML = '<option value="">模型配置读取失败</option>';
    $("model-hint").textContent = "请检查本地服务并刷新页面，再选择模型。";
    showStatus(`无法读取本机配置：${error.message}`, "error");
  });
})();
