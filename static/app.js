"use strict";

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const state = {
  tasks: [], agents: [], tagHistory: [], projects: [], status: "all", priority: "", tag: "", project: "", query: "",
  editingId: null, view: "tasks", expandedTasks: new Set(), collapsedTasks: new Set(), activeTimer: null,
  timerState: { timers: [], paused_task_ids: [], paused_tasks: [], can_resume: false }, modalSelectedTags: new Set(),
  taskLayout: localStorage.getItem("taskLayout") === "board" ? "board" : "list",
  batchMode: false, selectedIds: new Set(), resourceTaskId: null, editingSubtaskId: null, editingSubtaskTaskId: null,
  dailySummary: null, issues: [], issueStatus: "active", issueSeverity: "", issueTag: "", issueProject: "", issueQuery: "",
  issueBatchMode: false, issueSelectedIds: new Set(), issueDetailId: null, issueReminderNotified: new Set(),
  calendarCursor: new Date(new Date().getFullYear(), new Date().getMonth(), 1), calendarSelected: localDay(),
  calendarSummaries: [],
  editingProjectId: null, projectTaskProjectId: null, projectTaskSelectedIds: new Set(), projectAutoSelectedTags: new Set(),
  historyQuery: "", historyTag: "", historyProject: "",
  commandIndex: 0, commandResults: [],
  dashboard: null, recycleBin: { items: [], counts: { total: 0, task: 0, issue: 0, project: 0 } }, recycleFilter: "all",
  quickSelectedTags: new Set(),
  taskActivities: [], periodReportType: "week", periodReport: null,
  createdTaskFocusTimer: null, createdTaskHighlightTimer: null,
  knowledgeArticles: [], knowledgeSelectedId: null, knowledgeQuery: "", knowledgeTags: new Set(), knowledgeDirty: false,
  knowledgeMode: "welcome",
};

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `请求失败（${response.status}）`);
  return data;
}

function toast(message, type = "success", title = type === "error" ? "操作失败" : "已完成") {
  const item = document.createElement("div");
  item.className = `toast toast-${type}`;
  item.innerHTML = `<span>${type === "error" ? "!" : "✓"}</span><div><p class="toast-title"></p><p class="toast-text"></p></div>`;
  $(".toast-title", item).textContent = title;
  $(".toast-text", item).textContent = message;
  $("#toasts").append(item);
  setTimeout(() => item.remove(), 3800);
}

function localDay(value = new Date()) {
  const d = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(d.getTime())) return "";
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function formatDate(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value.slice(0, 16).replace("T", " ");
  return new Intl.DateTimeFormat("zh-CN", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }).format(date);
}

function formatCreatedAt(value) {
  if (!value) return "未知时间";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value).slice(0, 16).replace("T", " ");
  const now = new Date();
  const time = new Intl.DateTimeFormat("zh-CN", {
    hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).format(date);
  if (localDay(date) === localDay(now)) return `今天 ${time}`;
  const yesterday = new Date(now);
  yesterday.setDate(yesterday.getDate() - 1);
  if (localDay(date) === localDay(yesterday)) return `昨天 ${time}`;
  const dateText = date.getFullYear() === now.getFullYear()
    ? `${date.getMonth() + 1}月${date.getDate()}日`
    : `${date.getFullYear()}年${date.getMonth() + 1}月${date.getDate()}日`;
  return `${dateText} ${time}`;
}

function toDatetimeLocal(value) {
  if (!value) return "";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value).slice(0, 16);
  const offset = d.getTimezoneOffset() * 60000;
  return new Date(d.getTime() - offset).toISOString().slice(0, 16);
}

async function loadTasks() {
  try {
    const [tasks, timerState] = await Promise.all([api("/api/tasks"), api("/api/timers/active")]);
    state.tasks = tasks;
    state.timerState = timerState;
    state.activeTimer = state.tasks.find(task => task.active_timer)?.active_timer || null;
    renderTasks();
    ensureTimerTicker();
  } catch (error) { toast(error.message, "error"); }
}

async function loadProjects(refreshRelated = false) {
  try {
    state.projects = await api("/api/projects");
    renderProjectOptions();
    renderProjects();
    if (refreshRelated) await Promise.all([loadTasks(), loadIssues()]);
  } catch (error) { toast(error.message, "error"); }
}

async function loadKnowledgeArticles(selectedId = state.knowledgeSelectedId) {
  try {
    state.knowledgeArticles = await api("/api/knowledge");
    $("#knowledgeNavCount").textContent = state.knowledgeArticles.length;
    renderKnowledgeTagFilter();
    renderKnowledgeList();
    if (state.knowledgeMode !== "editor") {
      const article = state.knowledgeArticles.find(item => item.id === selectedId) || state.knowledgeArticles[0];
      if (article) openKnowledgeArticle(article, true);
      else showKnowledgeWelcome();
    }
  } catch (error) { toast(error.message, "error"); }
}

function renderKnowledgeTagFilter() {
  const tags = [...new Set(state.knowledgeArticles.flatMap(article => article.tags || []))]
    .sort((a, b) => a.localeCompare(b, "zh-CN"));
  const available = new Set(tags);
  state.knowledgeTags = new Set([...state.knowledgeTags].filter(tag => available.has(tag)));
  $("#knowledgeTagFilterLabel").textContent = state.knowledgeTags.size
    ? `已选 ${state.knowledgeTags.size} 个`
    : "全部标签";
  const options = $("#knowledgeTagOptions");
  options.replaceChildren();
  for (const tag of tags) {
    const label = document.createElement("label");
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.value = tag;
    checkbox.checked = state.knowledgeTags.has(tag);
    const text = document.createElement("span");
    text.textContent = tag;
    checkbox.addEventListener("change", () => {
      if (checkbox.checked) state.knowledgeTags.add(tag);
      else state.knowledgeTags.delete(tag);
      $("#knowledgeTagFilterLabel").textContent = state.knowledgeTags.size
        ? `已选 ${state.knowledgeTags.size} 个`
        : "全部标签";
      renderKnowledgeList();
    });
    label.append(checkbox, text);
    options.append(label);
  }
  if (!tags.length) {
    const empty = document.createElement("p");
    empty.textContent = "暂无可选标签";
    options.append(empty);
  }
}

function filteredKnowledgeArticles() {
  const query = state.knowledgeQuery.trim().toLocaleLowerCase();
  return state.knowledgeArticles.filter(article => {
    const articleTags = new Set(article.tags || []);
    if (state.knowledgeTags.size && ![...state.knowledgeTags].some(tag => articleTags.has(tag))) return false;
    if (!query) return true;
    return [article.title, article.category, article.content, ...(article.tags || [])]
      .some(value => String(value || "").toLocaleLowerCase().includes(query));
  });
}

function renderKnowledgeList() {
  const list = $("#knowledgeList");
  if (!list) return;
  const articles = filteredKnowledgeArticles();
  list.replaceChildren();
  $("#knowledgeCountLabel").textContent = `显示 ${articles.length} / ${state.knowledgeArticles.length} 条`;
  for (const article of articles) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = `knowledge-list-item${article.id === state.knowledgeSelectedId ? " is-active" : ""}`;
    const heading = document.createElement("span");
    heading.className = "knowledge-list-item-heading";
    const title = document.createElement("strong");
    title.textContent = article.title;
    const category = document.createElement("small");
    category.textContent = article.category || "未分类";
    heading.append(title, category);
    const excerpt = document.createElement("span");
    excerpt.className = "knowledge-list-excerpt";
    excerpt.textContent = String(article.content || "").replace(/[`#>*_|\[\]]/g, " ").replace(/\s+/g, " ").trim() || "暂无正文";
    const footer = document.createElement("span");
    footer.className = "knowledge-list-item-footer";
    const tags = document.createElement("span");
    tags.textContent = (article.tags || []).slice(0, 3).map(tag => `#${tag}`).join(" ") || "无标签";
    const time = document.createElement("time");
    time.dateTime = article.updated_at;
    time.textContent = formatDate(article.updated_at);
    footer.append(tags, time);
    button.append(heading, excerpt, footer);
    button.addEventListener("click", () => openKnowledgeArticle(article));
    list.append(button);
  }
  $("#knowledgeListEmpty").hidden = articles.length !== 0;
}

function canLeaveKnowledgeEditor() {
  return !state.knowledgeDirty || confirm("当前处理方式有尚未保存的修改，确定放弃吗？");
}

function showKnowledgeWelcome() {
  state.knowledgeMode = "welcome";
  state.knowledgeSelectedId = null;
  state.knowledgeDirty = false;
  $("#knowledgeWelcome").hidden = false;
  $("#knowledgeReader").hidden = true;
  $("#knowledgeForm").hidden = true;
  renderKnowledgeList();
}

function openKnowledgeArticle(article, force = false) {
  if (!force && article.id === state.knowledgeSelectedId && state.knowledgeMode === "reader") return;
  if (!force && state.knowledgeMode === "editor" && !canLeaveKnowledgeEditor()) return;
  state.knowledgeSelectedId = article.id;
  state.knowledgeDirty = false;
  state.knowledgeMode = "reader";
  $("#knowledgeWelcome").hidden = true;
  $("#knowledgeReader").hidden = false;
  $("#knowledgeForm").hidden = true;
  $("#knowledgeReaderCategory").textContent = article.category || "未分类";
  $("#knowledgeReaderTitle").textContent = article.title;
  $("#knowledgeReaderUpdated").textContent = `更新于 ${formatDate(article.updated_at)}`;
  $("#knowledgeReaderUpdated").dateTime = article.updated_at;
  const tags = $("#knowledgeReaderTags");
  tags.replaceChildren();
  for (const tag of article.tags || []) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = `# ${tag}`;
    button.addEventListener("click", () => {
      state.knowledgeTags.add(tag);
      renderKnowledgeTagFilter();
      renderKnowledgeList();
    });
    tags.append(button);
  }
  if (!tags.childElementCount) {
    const empty = document.createElement("span");
    empty.textContent = "无标签";
    tags.append(empty);
  }
  renderMarkdownDocument(article.content || "", $("#knowledgeReaderContent"));
  renderKnowledgeOutline();
  renderKnowledgeList();
}

function editKnowledgeArticle() {
  const article = state.knowledgeArticles.find(item => item.id === state.knowledgeSelectedId);
  if (!article) return toast("这条处理方式可能已被删除", "error");
  state.knowledgeMode = "editor";
  state.knowledgeDirty = false;
  $("#knowledgeWelcome").hidden = true;
  $("#knowledgeReader").hidden = true;
  $("#knowledgeForm").hidden = false;
  $("#knowledgeEditorMode").textContent = "编辑处理方式";
  $("#knowledgeEditorHeading").textContent = article.title;
  $("#knowledgeTitle").value = article.title;
  $("#knowledgeCategory").value = article.category || "";
  $("#knowledgeTags").value = (article.tags || []).join(", ");
  $("#knowledgeContent").value = article.content || "";
  $("#deleteKnowledgeArticle").hidden = false;
  $("#knowledgeSaveStatus").textContent = `更新于 ${formatDate(article.updated_at)}`;
  updateKnowledgePreview();
  setTimeout(() => $("#knowledgeContent").focus(), 0);
}

function newKnowledgeArticle() {
  if (!canLeaveKnowledgeEditor()) return;
  state.knowledgeSelectedId = null;
  state.knowledgeDirty = false;
  state.knowledgeMode = "editor";
  $("#knowledgeWelcome").hidden = true;
  $("#knowledgeReader").hidden = true;
  $("#knowledgeForm").hidden = false;
  $("#knowledgeForm").reset();
  $("#knowledgeEditorMode").textContent = "新建记录";
  $("#knowledgeEditorHeading").textContent = "未命名处理方式";
  $("#deleteKnowledgeArticle").hidden = true;
  $("#knowledgeSaveStatus").textContent = "尚未保存";
  updateKnowledgePreview();
  renderKnowledgeList();
  setTimeout(() => $("#knowledgeTitle").focus(), 0);
}

function updateKnowledgePreview(markDirty = false) {
  if (markDirty) {
    state.knowledgeDirty = true;
    $("#knowledgeSaveStatus").textContent = "有未保存修改";
  }
  const title = $("#knowledgeTitle").value.trim();
  $("#knowledgeEditorHeading").textContent = title || "未命名处理方式";
  const content = $("#knowledgeContent").value;
  $("#knowledgeCharacterCount").textContent = `${content.length.toLocaleString()} 字符`;
}

function cancelKnowledgeEdit() {
  if (!canLeaveKnowledgeEditor()) return;
  state.knowledgeDirty = false;
  const article = state.knowledgeArticles.find(item => item.id === state.knowledgeSelectedId);
  if (article) openKnowledgeArticle(article, true);
  else showKnowledgeWelcome();
}

function renderKnowledgeOutline() {
  const headings = $$("h1, h2, h3, h4, h5, h6", $("#knowledgeReaderContent"));
  const outline = $("#knowledgeOutline");
  const list = $("#knowledgeOutlineList");
  list.replaceChildren();
  outline.hidden = headings.length < 2;
  headings.forEach((heading, index) => {
    heading.id = `knowledge-heading-${index + 1}`;
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = heading.textContent;
    button.dataset.level = heading.tagName.slice(1);
    button.addEventListener("click", () => heading.scrollIntoView({ behavior: "smooth", block: "start" }));
    list.append(button);
  });
}

async function saveKnowledgeArticle(event) {
  event.preventDefault();
  const title = $("#knowledgeTitle").value.trim();
  if (!title) return;
  const payload = {
    title,
    category: $("#knowledgeCategory").value.trim(),
    tags: $("#knowledgeTags").value.split(/[,，]/).map(tag => tag.trim()).filter(Boolean),
    content: $("#knowledgeContent").value,
  };
  const button = $("#saveKnowledgeArticle");
  button.disabled = true;
  button.innerHTML = '<span class="spinner"></span>保存中';
  try {
    const article = await api(state.knowledgeSelectedId
      ? `/api/knowledge/${encodeURIComponent(state.knowledgeSelectedId)}` : "/api/knowledge", {
      method: state.knowledgeSelectedId ? "PATCH" : "POST",
      body: JSON.stringify(payload),
    });
    state.knowledgeDirty = false;
    state.knowledgeMode = "reader";
    await loadKnowledgeArticles(article.id);
    toast("处理方式已保存");
  } catch (error) { toast(error.message, "error"); }
  finally { button.disabled = false; button.textContent = "保存并查看"; }
}

async function deleteKnowledgeArticle() {
  const article = state.knowledgeArticles.find(item => item.id === state.knowledgeSelectedId);
  if (!article || !confirm(`删除处理方式“${article.title}”吗？`)) return;
  try {
    await api(`/api/knowledge/${encodeURIComponent(article.id)}`, { method: "DELETE" });
    state.knowledgeSelectedId = null;
    state.knowledgeDirty = false;
    state.knowledgeMode = "welcome";
    $("#knowledgeForm").hidden = true;
    $("#knowledgeReader").hidden = true;
    await loadKnowledgeArticles(null);
    toast("处理方式已删除");
  } catch (error) { toast(error.message, "error"); }
}

async function copyKnowledgeArticle() {
  const article = state.knowledgeArticles.find(item => item.id === state.knowledgeSelectedId);
  const content = state.knowledgeMode === "editor" ? $("#knowledgeContent").value : article?.content || "";
  try {
    await navigator.clipboard.writeText(content);
    toast("Markdown 已复制到剪贴板");
  } catch {
    const helper = document.createElement("textarea");
    helper.value = content;
    helper.style.position = "fixed";
    helper.style.opacity = "0";
    document.body.append(helper);
    helper.select();
    document.execCommand("copy");
    helper.remove();
    toast("Markdown 已复制到剪贴板");
  }
}

function appendMarkdownInline(element, value) {
  const text = String(value || "");
  const pattern = /(`[^`\n]+`|\*\*[^*\n]+\*\*|\[[^\]\n]+\]\(https?:\/\/[^\s)]+\))/g;
  let cursor = 0;
  for (const match of text.matchAll(pattern)) {
    if (match.index > cursor) element.append(document.createTextNode(text.slice(cursor, match.index)));
    const token = match[0];
    if (token.startsWith("`")) {
      const code = document.createElement("code");
      code.textContent = token.slice(1, -1);
      element.append(code);
    } else if (token.startsWith("**")) {
      const strong = document.createElement("strong");
      strong.textContent = token.slice(2, -2);
      element.append(strong);
    } else {
      const parsed = token.match(/^\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)$/);
      const link = document.createElement("a");
      link.textContent = parsed[1];
      link.href = parsed[2];
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      element.append(link);
    }
    cursor = match.index + token.length;
  }
  if (cursor < text.length) element.append(document.createTextNode(text.slice(cursor)));
}

function markdownTableCells(line) {
  let value = line.trim();
  if (value.startsWith("|")) value = value.slice(1);
  if (value.endsWith("|")) value = value.slice(0, -1);
  return value.split("|").map(cell => cell.trim());
}

function isMarkdownTableSeparator(line) {
  const cells = markdownTableCells(line);
  return cells.length > 0 && cells.every(cell => /^:?-{3,}:?$/.test(cell));
}

function isMarkdownBlockStart(lines, index) {
  const line = lines[index] || "";
  return /^\s*```/.test(line) || /^\s{0,3}#{1,6}\s+/.test(line) || /^\s*(---+|\*\*\*+)\s*$/.test(line)
    || /^\s*>/.test(line) || /^\s*([-+*]|\d+\.)\s+/.test(line)
    || (line.includes("|") && index + 1 < lines.length && isMarkdownTableSeparator(lines[index + 1]));
}

function renderMarkdownDocument(source, root) {
  root.replaceChildren();
  const lines = String(source || "").replace(/\r\n?/g, "\n").split("\n");
  if (!String(source || "").trim()) {
    const empty = document.createElement("p");
    empty.className = "markdown-empty";
    empty.textContent = "Markdown 预览会显示在这里。";
    root.append(empty);
    return;
  }
  let index = 0;
  while (index < lines.length) {
    const line = lines[index];
    if (!line.trim()) { index += 1; continue; }
    const fence = line.match(/^\s*```([^`]*)$/);
    if (fence) {
      const codeLines = [];
      index += 1;
      while (index < lines.length && !/^\s*```\s*$/.test(lines[index])) codeLines.push(lines[index++]);
      if (index < lines.length) index += 1;
      const pre = document.createElement("pre");
      const code = document.createElement("code");
      code.textContent = codeLines.join("\n");
      if (fence[1].trim()) code.dataset.language = fence[1].trim();
      pre.append(code);
      root.append(pre);
      continue;
    }
    const heading = line.match(/^\s{0,3}(#{1,6})\s+(.+)$/);
    if (heading) {
      const element = document.createElement(`h${heading[1].length}`);
      appendMarkdownInline(element, heading[2].replace(/\s+#+\s*$/, ""));
      root.append(element);
      index += 1;
      continue;
    }
    if (/^\s*(---+|\*\*\*+)\s*$/.test(line)) {
      root.append(document.createElement("hr"));
      index += 1;
      continue;
    }
    if (line.includes("|") && index + 1 < lines.length && isMarkdownTableSeparator(lines[index + 1])) {
      const table = document.createElement("table");
      const thead = document.createElement("thead");
      const headRow = document.createElement("tr");
      for (const cell of markdownTableCells(line)) {
        const th = document.createElement("th");
        appendMarkdownInline(th, cell);
        headRow.append(th);
      }
      thead.append(headRow);
      table.append(thead);
      index += 2;
      const tbody = document.createElement("tbody");
      while (index < lines.length && lines[index].includes("|") && lines[index].trim()) {
        const row = document.createElement("tr");
        for (const cell of markdownTableCells(lines[index])) {
          const td = document.createElement("td");
          appendMarkdownInline(td, cell);
          row.append(td);
        }
        tbody.append(row);
        index += 1;
      }
      table.append(tbody);
      const wrapper = document.createElement("div");
      wrapper.className = "markdown-table-wrap";
      wrapper.append(table);
      root.append(wrapper);
      continue;
    }
    const listMatch = line.match(/^\s*([-+*]|\d+\.)\s+(.+)$/);
    if (listMatch) {
      const ordered = /\d+\./.test(listMatch[1]);
      const list = document.createElement(ordered ? "ol" : "ul");
      while (index < lines.length) {
        const match = lines[index].match(/^\s*([-+*]|\d+\.)\s+(.+)$/);
        if (!match || /\d+\./.test(match[1]) !== ordered) break;
        const item = document.createElement("li");
        appendMarkdownInline(item, match[2]);
        list.append(item);
        index += 1;
      }
      root.append(list);
      continue;
    }
    if (/^\s*>/.test(line)) {
      const quote = document.createElement("blockquote");
      const quoteLines = [];
      while (index < lines.length && /^\s*>/.test(lines[index])) quoteLines.push(lines[index++].replace(/^\s*>\s?/, ""));
      appendMarkdownInline(quote, quoteLines.join("\n"));
      root.append(quote);
      continue;
    }
    const paragraphLines = [line.trim()];
    index += 1;
    while (index < lines.length && lines[index].trim() && !isMarkdownBlockStart(lines, index)) {
      paragraphLines.push(lines[index].trim());
      index += 1;
    }
    const paragraph = document.createElement("p");
    appendMarkdownInline(paragraph, paragraphLines.join("\n"));
    root.append(paragraph);
  }
}

async function loadRecycleBin() {
  try {
    state.recycleBin = await api("/api/recycle-bin");
    $("#recycleCount").textContent = state.recycleBin.counts.total;
    renderRecycleBin();
  } catch (error) { toast(error.message, "error"); }
}

function renderRecycleBin() {
  const counts = state.recycleBin.counts || {};
  $("#recycleTotal").textContent = counts.total || 0;
  $("#recycleTaskCount").textContent = counts.task || 0;
  $("#recycleIssueCount").textContent = counts.issue || 0;
  $("#recycleProjectCount").textContent = counts.project || 0;
  const items = (state.recycleBin.items || []).filter(item => state.recycleFilter === "all" || item.type === state.recycleFilter);
  const list = $("#recycleList");
  list.replaceChildren();
  const typeNames = { task: "任务", issue: "问题", project: "项目" };
  const typeIcons = { task: "☷", issue: "◇", project: "◆" };
  for (const item of items) {
    const card = document.createElement("article");
    card.className = `recycle-item recycle-${item.type}`;
    const icon = document.createElement("span");
    icon.className = "recycle-icon";
    icon.textContent = typeIcons[item.type] || "♲";
    const content = document.createElement("div");
    content.className = "recycle-content";
    const heading = document.createElement("div");
    heading.className = "recycle-heading";
    const name = document.createElement("strong");
    name.textContent = item.name;
    const badge = document.createElement("span");
    badge.className = "recycle-type";
    badge.textContent = typeNames[item.type] || item.type;
    heading.append(name, badge);
    const meta = document.createElement("small");
    meta.textContent = `${item.subtitle || ""} · 删除于 ${formatDate(item.deleted_at)}`;
    content.append(heading, meta);
    const actions = document.createElement("div");
    actions.className = "recycle-actions";
    const restore = document.createElement("button");
    restore.type = "button"; restore.className = "btn btn-primary btn-sm"; restore.textContent = "恢复";
    restore.addEventListener("click", () => restoreRecycleItem(item));
    const remove = document.createElement("button");
    remove.type = "button"; remove.className = "btn btn-danger btn-sm"; remove.textContent = "彻底删除";
    remove.addEventListener("click", () => permanentlyDeleteRecycleItem(item));
    actions.append(restore, remove);
    card.append(icon, content, actions);
    list.append(card);
  }
  $("#recycleEmpty").hidden = items.length !== 0;
  $("#emptyRecycleBin").disabled = !(counts.total > 0);
}

async function refreshWorkspaceAfterRecycle() {
  await Promise.all([loadTasks(), loadIssues(), loadProjects(), loadRecycleBin()]);
  if (state.dashboard) await loadDashboard();
}

async function restoreRecycleItem(item) {
  try {
    await api(`/api/recycle-bin/${item.type}/${encodeURIComponent(item.id)}/restore`, { method: "POST", body: "{}" });
    await refreshWorkspaceAfterRecycle();
    toast(`“${item.name}”已恢复`);
  } catch (error) { toast(error.message, "error"); }
}

async function permanentlyDeleteRecycleItem(item) {
  if (!confirm(`彻底删除“${item.name}”吗？此操作无法撤销。`)) return;
  try {
    await api(`/api/recycle-bin/${item.type}/${encodeURIComponent(item.id)}`, { method: "DELETE" });
    await loadRecycleBin();
    toast("记录已彻底删除");
  } catch (error) { toast(error.message, "error"); }
}

async function emptyRecycleBin() {
  const count = state.recycleBin.counts?.total || 0;
  if (!count || !confirm(`彻底删除回收站中的 ${count} 条记录吗？此操作无法撤销。`)) return;
  try {
    await api("/api/recycle-bin", { method: "DELETE" });
    await loadRecycleBin();
    toast("回收站已清空");
  } catch (error) { toast(error.message, "error"); }
}

async function loadDashboard() {
  try {
    state.dashboard = await api("/api/dashboard");
    renderDashboard();
  } catch (error) { toast(error.message, "error"); }
}

function humanMinutes(seconds) {
  const minutes = Math.round(Number(seconds || 0) / 60);
  if (minutes < 60) return `${minutes} 分钟`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest ? `${hours} 小时 ${rest} 分` : `${hours} 小时`;
}

function renderMetricBars(selector, values, labels, colors = {}) {
  const root = $(selector); root.replaceChildren();
  const maximum = Math.max(1, ...Object.values(values || {}).map(Number));
  for (const [key, label] of Object.entries(labels)) {
    const value = Number(values?.[key] || 0);
    const row = document.createElement("div"); row.className = "metric-row";
    const head = document.createElement("div"); head.className = "metric-head";
    const name = document.createElement("span"); name.textContent = label;
    const count = document.createElement("strong"); count.textContent = value;
    head.append(name, count);
    const track = document.createElement("div"); track.className = "metric-track";
    const bar = document.createElement("i"); bar.style.width = `${Math.max(value ? 5 : 0, value * 100 / maximum)}%`;
    if (colors[key]) bar.style.background = colors[key];
    track.append(bar); row.append(head, track); root.append(row);
  }
}

function renderDashboard() {
  const data = state.dashboard; if (!data) return;
  $("#dashboardOpenTasks").textContent = data.counts.open_tasks || 0;
  $("#dashboardTodayDone").textContent = data.counts.completed_today || 0;
  $("#dashboardOpenIssues").textContent = data.counts.open_issues || 0;
  $("#dashboardTime").textContent = humanMinutes(data.counts.total_seconds);
  renderMetricBars("#dashboardStatus", data.status, { current: "当前进行", doing: "进行中", todo: "待处理", done: "已完成", archived: "已归档" });
  renderMetricBars("#dashboardPriorities", data.priorities, { urgent: "紧急", high: "高", medium: "中", low: "低" },
    { urgent: "#ef4444", high: "#f97316", medium: "#6366f1", low: "#22c55e" });

  const trend = $("#dashboardTrend"); trend.replaceChildren();
  const maxCompleted = Math.max(1, ...data.trend.map(day => day.completed));
  for (const day of data.trend) {
    const column = document.createElement("div"); column.className = "trend-column";
    const value = document.createElement("strong"); value.textContent = day.completed;
    const track = document.createElement("div"); track.className = "trend-track";
    const bar = document.createElement("i"); bar.style.height = `${Math.max(day.completed ? 8 : 2, day.completed * 100 / maxCompleted)}%`;
    bar.title = `${day.tasks} 个主任务，${day.subtasks} 个子任务；专注 ${humanMinutes(day.seconds)}`;
    track.append(bar);
    const label = document.createElement("span"); label.textContent = `${Number(day.date.slice(5, 7))}/${Number(day.date.slice(8, 10))}`;
    const detail = document.createElement("small"); detail.textContent = humanMinutes(day.seconds);
    column.append(value, track, label, detail); trend.append(column);
  }

  const projects = $("#dashboardProjects"); projects.replaceChildren();
  for (const project of data.projects) {
    const row = document.createElement("button"); row.type = "button"; row.className = "dashboard-project-row";
    row.addEventListener("click", () => openProjectTasks(project));
    const head = document.createElement("div");
    const name = document.createElement("strong"); name.textContent = project.name;
    const meta = document.createElement("span"); meta.textContent = `${project.done_count}/${project.task_count} 完成 · ${project.open_issue_count} 个开放问题`;
    head.append(name, meta);
    const progress = document.createElement("div"); progress.className = "project-progress";
    const bar = document.createElement("i"); bar.style.width = `${project.progress}%`; bar.style.background = project.color;
    progress.append(bar);
    const percent = document.createElement("b"); percent.textContent = `${project.progress}%`;
    row.append(head, progress, percent); projects.append(row);
  }
  $("#dashboardProjectsEmpty").hidden = data.projects.length !== 0;
  const tags = $("#dashboardTags"); tags.replaceChildren();
  for (const tag of data.top_tags) {
    const chip = document.createElement("span"); chip.className = "dashboard-tag";
    const name = document.createElement("span"); name.textContent = `#${tag.name}`;
    const count = document.createElement("strong"); count.textContent = tag.count;
    chip.append(name, count); tags.append(chip);
  }
  $("#dashboardTagsEmpty").hidden = data.top_tags.length !== 0;
  const accuracy = data.estimate_accuracy;
  $("#dashboardEstimateRatio").textContent = accuracy.average_ratio == null ? "—" : `${Math.round(accuracy.average_ratio * 100)}%`;
  $("#dashboardEstimateHint").textContent = accuracy.sample_count
    ? `实际用时 / 预计用时，基于 ${accuracy.sample_count} 个有计时的任务`
    : "暂无同时包含预计用时和计时的任务";
}

function fillProjectSelect(selector, firstLabel) {
  const select = $(selector);
  if (!select) return;
  const current = select.value;
  select.replaceChildren(new Option(firstLabel, ""), ...state.projects.map(project => new Option(project.name, project.id)));
  select.value = state.projects.some(project => project.id === current) ? current : "";
}

function renderProjectOptions() {
  fillProjectSelect("#projectFilter", "全部项目");
  fillProjectSelect("#quickProject", "未分组");
  fillProjectSelect("#planProject", "未分组");
  fillProjectSelect("#issueProjectFilter", "全部项目");
  fillProjectSelect("#taskProject", "未分组");
  fillProjectSelect("#issueProject", "未分组");
  fillProjectSelect("#issueDetailProject", "未分组");
  fillProjectSelect("#exportProject", "全部数据");
  fillProjectSelect("#historyProjectFilter", "全部项目");
  $("#projectFilter").value = state.projects.some(project => project.id === state.project) ? state.project : "";
  $("#issueProjectFilter").value = state.projects.some(project => project.id === state.issueProject) ? state.issueProject : "";
  $("#historyProjectFilter").value = state.projects.some(project => project.id === state.historyProject) ? state.historyProject : "";
  if (!$("#quickProject").value && state.projects.some(project => project.id === state.project)) {
    $("#quickProject").value = state.project;
  }
}

function resetProjectForm() {
  state.editingProjectId = null;
  $("#projectForm").reset();
  $("#projectColor").value = "#6366f1";
  state.projectAutoSelectedTags.clear();
  $("#projectAutoAssignEnabled").checked = false;
  $("#projectAutoTagInput").value = "";
  $("#projectAutoConfiguration").hidden = true;
  renderProjectAutoTags();
  $("#projectFormTitle").textContent = "新建项目";
  $("#projectFormSubtitle").textContent = "先创建项目，随后在对应项目中配置自动归集";
  $("#cancelProjectEdit").hidden = true;
}

function updateProjectAutoSettingsState() {
  const enabled = $("#projectAutoAssignEnabled").checked;
  $("#projectAutoSettings").classList.toggle("is-disabled", !enabled);
  $("#projectAutoTagSelect").disabled = !enabled;
  $("#projectAutoTagInput").disabled = !enabled;
  $("#addProjectAutoTag").disabled = !enabled;
}

function addProjectAutoTag(value) {
  const tag = String(value || "").trim().replace(/^#/, "").slice(0, 40);
  if (!tag) return;
  const existing = [...state.projectAutoSelectedTags].find(item => item.toLocaleLowerCase() === tag.toLocaleLowerCase());
  if (!existing && state.projectAutoSelectedTags.size < 20) state.projectAutoSelectedTags.add(tag);
  $("#projectAutoTagInput").value = "";
  $("#projectAutoTagSelect").value = "";
  renderProjectAutoTags();
}

function renderProjectAutoTags() {
  const select = $("#projectAutoTagSelect");
  const root = $("#projectAutoTags");
  if (!select || !root) return;
  select.replaceChildren(new Option("从历史标签选择…", ""));
  for (const item of state.tagHistory) {
    if ([...state.projectAutoSelectedTags].some(tag => tag.toLocaleLowerCase() === item.name.toLocaleLowerCase())) continue;
    select.append(new Option(`#${item.name}`, item.name));
  }
  root.replaceChildren();
  for (const tag of state.projectAutoSelectedTags) {
    const chip = document.createElement("button");
    chip.type = "button";
    chip.className = "project-auto-tag-chip";
    chip.textContent = `#${tag} ×`;
    chip.title = `移除自动归集标签 ${tag}`;
    chip.addEventListener("click", () => { state.projectAutoSelectedTags.delete(tag); renderProjectAutoTags(); });
    root.append(chip);
  }
  if (!state.projectAutoSelectedTags.size) {
    const empty = document.createElement("span");
    empty.textContent = "尚未选择标签";
    root.append(empty);
  }
  updateProjectAutoSettingsState();
}

function editProject(project, focusAutoSettings = false) {
  state.editingProjectId = project.id;
  $("#projectName").value = project.name;
  $("#projectDescription").value = project.description || "";
  $("#projectColor").value = project.color || "#6366f1";
  state.projectAutoSelectedTags = new Set(project.auto_tags || []);
  $("#projectAutoAssignEnabled").checked = Boolean(project.auto_assign_enabled);
  $("#projectAutoConfiguration").hidden = false;
  renderProjectAutoTags();
  $("#projectFormTitle").textContent = `项目设置 · ${project.name}`;
  $("#projectFormSubtitle").textContent = "当前设置只属于这个项目";
  $("#cancelProjectEdit").hidden = false;
  const target = focusAutoSettings ? $("#projectAutoConfiguration") : $("#projectName");
  target.scrollIntoView({ behavior: "smooth", block: "center" });
  setTimeout(() => (focusAutoSettings ? $("#projectAutoAssignEnabled") : $("#projectName")).focus(), 180);
}

async function saveProject(event) {
  event.preventDefault();
  const payload = { name: $("#projectName").value, description: $("#projectDescription").value, color: $("#projectColor").value };
  if (state.editingProjectId) {
    payload.auto_assign_enabled = $("#projectAutoAssignEnabled").checked;
    payload.auto_tags = [...state.projectAutoSelectedTags];
  }
  const path = state.editingProjectId ? `/api/projects/${encodeURIComponent(state.editingProjectId)}` : "/api/projects";
  try {
    await api(path, { method: state.editingProjectId ? "PATCH" : "POST", body: JSON.stringify(payload) });
    const edited = Boolean(state.editingProjectId);
    resetProjectForm();
    await loadProjects(true);
    toast(edited ? "项目已更新" : "项目已创建");
  } catch (error) { toast(error.message, "error"); }
}

async function removeProject(project) {
  if (!confirm(`将项目“${project.name}”移到回收站吗？\n\n任务和问题会保留；恢复项目后会重新显示原有分组。`)) return;
  try {
    await api(`/api/projects/${encodeURIComponent(project.id)}`, { method: "DELETE" });
    if (state.project === project.id) state.project = "";
    if (state.issueProject === project.id) state.issueProject = "";
    await Promise.all([loadProjects(true), loadRecycleBin()]);
    toast("项目已移到回收站");
  } catch (error) { toast(error.message, "error"); }
}

function openProjectTasks(project) {
  state.project = project.id;
  state.status = "all";
  showView("tasks");
  $("#projectFilter").value = project.id;
  $$(".filter-chip").forEach(item => item.classList.toggle("is-active", item.dataset.status === "all"));
  renderTasks();
}

function projectTaskCandidates() {
  const query = $("#projectTaskSearch")?.value.trim().toLocaleLowerCase() || "";
  const tag = $("#projectTaskTag")?.value.toLocaleLowerCase() || "";
  return state.tasks.filter(task => {
    if (task.status === "archived" || task.project_id === state.projectTaskProjectId) return false;
    const matchesTag = !tag || (task.tags || []).some(value => value.toLocaleLowerCase() === tag);
    const haystack = `${task.title} ${task.description || ""} ${task.solution || ""} ${(task.tags || []).join(" ")} ${task.project?.name || ""}`.toLocaleLowerCase();
    return matchesTag && (!query || haystack.includes(query));
  }).sort(compareTaskPlacement);
}

function openProjectTaskPicker(project) {
  state.projectTaskProjectId = project.id;
  state.projectTaskSelectedIds.clear();
  $("#projectTaskModalTitle").textContent = `向“${project.name}”添加任务`;
  $("#projectTaskSearch").value = "";
  const tags = [...new Set(state.tasks.flatMap(task => task.tags || []))].sort((a, b) => a.localeCompare(b, "zh-CN"));
  $("#projectTaskTag").replaceChildren(new Option("全部标签", ""), ...tags.map(tag => new Option(`#${tag}`, tag)));
  $("#projectTaskModal").hidden = false;
  renderProjectTaskPicker();
  setTimeout(() => $("#projectTaskSearch").focus(), 0);
}

function closeProjectTaskPicker() {
  $("#projectTaskModal").hidden = true;
  state.projectTaskProjectId = null;
  state.projectTaskSelectedIds.clear();
}

function renderProjectTaskPicker() {
  const list = $("#projectTaskPickerList");
  if (!list) return;
  const candidates = projectTaskCandidates();
  list.replaceChildren();
  const statusLabels = { todo: "待处理", doing: "进行中", current: "当前进行", done: "已完成" };
  for (const task of candidates) {
    const label = document.createElement("label");
    label.className = "project-task-option";
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.checked = state.projectTaskSelectedIds.has(task.id);
    checkbox.addEventListener("change", () => {
      if (checkbox.checked) state.projectTaskSelectedIds.add(task.id);
      else state.projectTaskSelectedIds.delete(task.id);
      updateProjectTaskSelection();
    });
    const body = document.createElement("span");
    const title = document.createElement("strong");
    title.textContent = task.title;
    const meta = document.createElement("small");
    const parts = [statusLabels[task.status] || task.status, `${priorityNames[task.priority] || task.priority}优先级`];
    if (task.project?.name) parts.push(`当前项目：${task.project.name}`);
    if (task.tags?.length) parts.push(task.tags.map(tag => `#${tag}`).join(" "));
    meta.textContent = parts.join(" · ");
    body.append(title, meta);
    label.append(checkbox, body);
    list.append(label);
  }
  $("#projectTaskPickerEmpty").hidden = candidates.length !== 0;
  updateProjectTaskSelection();
}

function updateProjectTaskSelection() {
  const count = state.projectTaskSelectedIds.size;
  $("#projectTaskSelectedCount").textContent = `已选择 ${count} 项`;
  $("#assignProjectTasks").disabled = count === 0;
}

function selectVisibleProjectTasks() {
  projectTaskCandidates().forEach(task => state.projectTaskSelectedIds.add(task.id));
  renderProjectTaskPicker();
}

async function assignSelectedTasksToProject() {
  const project = state.projects.find(item => item.id === state.projectTaskProjectId);
  if (!project || !state.projectTaskSelectedIds.size) return;
  const button = $("#assignProjectTasks");
  button.disabled = true;
  try {
    const result = await api("/api/tasks/batch", {
      method: "POST",
      body: JSON.stringify({ ids: [...state.projectTaskSelectedIds], action: "update", changes: { project_id: project.id } }),
    });
    closeProjectTaskPicker();
    await loadProjects(true);
    toast(`已向“${project.name}”添加 ${result.updated} 个任务`);
  } catch (error) { toast(error.message, "error"); }
  finally { button.disabled = false; }
}

async function autoAssignExistingProjectTasks(project, button) {
  if (!project.auto_assign_enabled || !project.auto_tags?.length) return;
  button.disabled = true;
  try {
    const result = await api(`/api/projects/${encodeURIComponent(project.id)}/auto-assign`, {
      method: "POST", body: "{}",
    });
    await loadProjects(true);
    toast(result.assigned ? `已按标签归集 ${result.assigned} 个未分组任务` : "没有发现可归集的未分组任务");
  } catch (error) { toast(error.message, "error"); }
  finally { button.disabled = false; }
}

function renderProjects() {
  const list = $("#projectList");
  if (!list) return;
  list.replaceChildren();
  $("#projectNavCount").textContent = state.projects.length;
  $("#projectCount").textContent = state.projects.length;
  $("#projectTaskCount").textContent = state.projects.reduce((sum, project) => sum + Number(project.task_count || 0), 0);
  $("#projectIssueCount").textContent = state.projects.reduce((sum, project) => sum + Number(project.open_issue_count || 0), 0);
  for (const project of state.projects) {
    const card = document.createElement("article");
    card.className = "project-card";
    card.style.setProperty("--project-color", project.color);
    const main = document.createElement("button");
    main.type = "button";
    main.className = "project-card-main";
    main.innerHTML = '<i></i><span><strong></strong><small></small></span>';
    $("strong", main).textContent = project.name;
    $("small", main).textContent = project.description || "暂无项目说明";
    main.addEventListener("click", () => openProjectTasks(project));
    const autoRule = document.createElement("button");
    autoRule.type = "button";
    autoRule.className = `project-auto-rule${project.auto_assign_enabled ? " is-enabled" : ""}`;
    autoRule.textContent = project.auto_assign_enabled
      ? (project.auto_tags?.length ? `自动归集 ${project.auto_tags.map(tag => `#${tag}`).join(" ")}` : "自动归集已开启 · 尚未选择标签")
      : "标签自动归集已关闭";
    autoRule.title = `设置“${project.name}”的标签自动归集`;
    autoRule.addEventListener("click", () => editProject(project, true));
    const stats = document.createElement("div");
    stats.className = "project-card-stats";
    stats.innerHTML = `<span>任务 <strong>${project.task_count}</strong></span><span>已完成 <strong>${project.done_count}</strong></span><span>开放问题 <strong>${project.open_issue_count}</strong></span><span>附件 <strong>${project.attachment_count}</strong></span>`;
    const actions = document.createElement("div");
    actions.className = "project-card-actions";
    const addTasks = document.createElement("button"); addTasks.type = "button"; addTasks.className = "btn btn-sm btn-primary"; addTasks.textContent = "＋ 添加任务"; addTasks.addEventListener("click", () => openProjectTaskPicker(project));
    actions.append(addTasks);
    if (project.auto_assign_enabled && project.auto_tags?.length) {
      const collect = document.createElement("button"); collect.type = "button"; collect.className = "btn btn-sm"; collect.textContent = "归集现有";
      collect.addEventListener("click", () => autoAssignExistingProjectTasks(project, collect));
      actions.append(collect);
    }
    const edit = document.createElement("button"); edit.type = "button"; edit.className = "btn btn-sm"; edit.textContent = "项目设置"; edit.addEventListener("click", () => editProject(project));
    const remove = document.createElement("button"); remove.type = "button"; remove.className = "btn btn-sm btn-danger"; remove.textContent = "删除"; remove.addEventListener("click", () => removeProject(project));
    actions.append(edit, remove);
    card.append(main, autoRule, stats, actions);
    list.append(card);
  }
  list.hidden = state.projects.length === 0;
  $("#projectEmpty").hidden = state.projects.length !== 0;
}

function visibleTasks() {
  const q = state.query.trim().toLocaleLowerCase();
  return state.tasks.filter(task => {
    if (isHistoricalCompletion(task)) return false;
    const matchesStatus = state.status === "all" || task.status === state.status;
    const matchesPriority = !state.priority || task.priority === state.priority;
    const matchesTag = !state.tag || (task.tags || []).some(tag => tag.toLocaleLowerCase() === state.tag.toLocaleLowerCase());
    const matchesProject = !state.project || task.project_id === state.project;
    const haystack = `${task.title} ${task.description || ""} ${task.solution || ""} ${(task.tags || []).join(" ")}`.toLocaleLowerCase();
    return matchesStatus && matchesPriority && matchesTag && matchesProject && (!q || haystack.includes(q));
  }).sort(compareTaskPlacement);
}

function isCompletedToday(task) {
  return task.status === "done" && Boolean(task.completed_at) && localDay(task.completed_at) === localDay();
}

function isHistoricalCompletion(task) {
  return task.status === "done" && !isCompletedToday(task);
}

function visibleCompletionHistory() {
  const query = state.historyQuery.trim().toLocaleLowerCase();
  return state.tasks.filter(task => {
    if (!isHistoricalCompletion(task)) return false;
    const matchesTag = !state.historyTag || (task.tags || []).some(tag => tag.toLocaleLowerCase() === state.historyTag.toLocaleLowerCase());
    const matchesProject = !state.historyProject || task.project_id === state.historyProject;
    const haystack = `${task.title} ${task.description || ""} ${task.solution || ""} ${(task.tags || []).join(" ")} ${task.project?.name || ""}`.toLocaleLowerCase();
    return matchesTag && matchesProject && (!query || haystack.includes(query));
  }).sort((a, b) => String(b.completed_at || "").localeCompare(String(a.completed_at || "")) || compareTaskPlacement(a, b));
}

const taskStatusPlacement = { current: 0, doing: 1, todo: 2, archived: 3, done: 4 };
const taskPriorityPlacement = { urgent: 0, high: 1, medium: 2, low: 3 };

function compareTaskPlacement(a, b) {
  const statusDifference = (taskStatusPlacement[a.status] ?? 5) - (taskStatusPlacement[b.status] ?? 5);
  if (statusDifference) return statusDifference;
  const priorityDifference = (taskPriorityPlacement[a.priority] ?? 4) - (taskPriorityPlacement[b.priority] ?? 4);
  if (priorityDifference) return priorityDifference;
  if (Boolean(a.due_date) !== Boolean(b.due_date)) return a.due_date ? -1 : 1;
  if (a.due_date && b.due_date) {
    const dueDifference = String(a.due_date).localeCompare(String(b.due_date));
    if (dueDifference) return dueDifference;
  }
  return String(a.created_at || "").localeCompare(String(b.created_at || ""));
}

const priorityNames = { urgent: "紧急", high: "高", medium: "中", low: "低" };
const taskStatusNames = { todo: "待处理", doing: "进行中", current: "当前进行", done: "已完成", archived: "已归档" };
const issueStatusNames = { open: "待处理", investigating: "调查中", waiting: "等待外部", resolved: "已解决", converted: "已转任务", archived: "已归档" };
const issueSeverityNames = { low: "较低", medium: "一般", high: "重要", blocking: "阻塞" };

function renderTasks() {
  renderTagFilter();
  const list = $("#taskList");
  list.replaceChildren();
  const board = $("#kanbanBoard");
  const tasks = visibleTasks();
  const displayedTasks = state.taskLayout === "board"
    ? tasks.filter(task => ["todo", "doing", "current", "done"].includes(task.status))
    : tasks;
  state.selectedIds = new Set([...state.selectedIds].filter(id => state.tasks.some(task => task.id === id)));
  if (state.taskLayout === "board") {
    renderKanban(displayedTasks);
    list.hidden = true;
    board.hidden = displayedTasks.length === 0;
  } else {
    for (const task of displayedTasks) list.append(taskElement(task));
    list.hidden = displayedTasks.length === 0;
    board.hidden = true;
  }
  $("#emptyState").hidden = displayedTasks.length !== 0;
  updateBatchBar();
  renderStats();
  renderActiveTimerBar();
  renderCompletionHistory();
  if (state.view === "calendar") renderCalendar();
}

function locateCreatedTask(taskOrId) {
  const taskId = typeof taskOrId === "object" ? taskOrId?.id : taskOrId;
  const task = state.tasks.find(item => item.id === taskId);
  if (!task) return;

  showView("tasks");
  if (!visibleTasks().some(item => item.id === taskId)) {
    state.status = "all";
    state.priority = "";
    state.tag = "";
    state.project = "";
    state.query = "";
    $$(".filter-chip").forEach(item => item.classList.toggle("is-active", item.dataset.status === "all"));
    $("#priorityFilter").value = "";
    $("#tagFilter").value = "";
    $("#projectFilter").value = "";
    $("#searchInput").value = "";
  }
  renderTasks();

  clearTimeout(state.createdTaskFocusTimer);
  clearTimeout(state.createdTaskHighlightTimer);
  state.createdTaskFocusTimer = setTimeout(() => {
    const card = $$("#taskList .task-item, #kanbanBoard .task-item")
      .find(item => item.dataset.id === taskId);
    if (!card) return;
    card.classList.add("is-newly-created");
    card.scrollIntoView({ behavior: "smooth", block: "center" });
    $(".inline-status-select", card)?.focus({ preventScroll: true });
    state.createdTaskHighlightTimer = setTimeout(() => card.classList.remove("is-newly-created"), 2600);
  }, 100);
}

function renderCompletionHistory() {
  const list = $("#completionHistoryList");
  if (!list) return;
  const tags = [...new Set(state.tasks.filter(isHistoricalCompletion).flatMap(task => task.tags || []))]
    .sort((a, b) => a.localeCompare(b, "zh-CN"));
  if (state.historyTag && !tags.some(tag => tag.toLocaleLowerCase() === state.historyTag.toLocaleLowerCase())) state.historyTag = "";
  const tagSelect = $("#historyTagFilter");
  tagSelect.replaceChildren(new Option("全部标签", ""), ...tags.map(tag => new Option(`#${tag}`, tag)));
  tagSelect.value = state.historyTag;
  fillProjectSelect("#historyProjectFilter", "全部项目");
  $("#historyProjectFilter").value = state.projects.some(project => project.id === state.historyProject) ? state.historyProject : "";
  const allHistory = state.tasks.filter(isHistoricalCompletion);
  const tasks = visibleCompletionHistory();
  list.replaceChildren();
  for (const task of tasks) list.append(taskElement(task, "history"));
  list.hidden = tasks.length === 0;
  $("#completionHistoryEmpty").hidden = tasks.length !== 0;
  $("#historyCountLabel").textContent = `显示 ${tasks.length} / ${allHistory.length} 项`;
  $("#historyTotalCount").textContent = allHistory.length;
  const sevenDaysAgo = new Date(); sevenDaysAgo.setDate(sevenDaysAgo.getDate() - 7);
  $("#historyWeekCount").textContent = allHistory.filter(task => task.completed_at && new Date(task.completed_at) >= sevenDaysAgo).length;
  const minutes = allHistory.reduce((sum, task) => sum + Number(task.estimated_minutes || 0), 0);
  $("#historyMinutes").textContent = minutes >= 60 ? `${Math.floor(minutes / 60)} 小时 ${minutes % 60} 分` : `${minutes} 分钟`;
}

const boardStatuses = [
  ["current", "▶ 当前进行"], ["doing", "◐ 进行中"], ["todo", "○ 待处理"], ["done", "✓ 已完成"],
];

function renderKanban(tasks) {
  const board = $("#kanbanBoard");
  board.replaceChildren();
  for (const [status, label] of boardStatuses) {
    const column = document.createElement("section");
    column.className = `kanban-column kanban-${status}`;
    column.dataset.status = status;
    const matching = tasks.filter(task => task.status === status);
    const header = document.createElement("header");
    header.className = "kanban-column-header";
    header.innerHTML = `<strong></strong><span>${matching.length}</span>`;
    $("strong", header).textContent = label;
    const taskList = document.createElement("ul");
    taskList.className = "kanban-task-list";
    for (const task of matching) taskList.append(taskElement(task));
    column.append(header, taskList);
    column.addEventListener("dragover", event => { event.preventDefault(); column.classList.add("is-drag-over"); });
    column.addEventListener("dragleave", event => { if (!column.contains(event.relatedTarget)) column.classList.remove("is-drag-over"); });
    column.addEventListener("drop", async event => {
      event.preventDefault();
      column.classList.remove("is-drag-over");
      const task = state.tasks.find(item => item.id === event.dataTransfer.getData("text/task-id"));
      if (!task || task.status === status) return;
      const unfinished = (task.subtasks || []).filter(item => !item.is_completed).length;
      if (status === "done" && unfinished && !confirm(`还有 ${unfinished} 个子任务未完成，仍要完成主任务吗？`)) return;
      const updated = await setTaskStatus(task, status);
      if (updated) toast(`“${task.title}”已移到${label.replace(/^[^ ]+ /, "")}`);
    });
    board.append(column);
  }
}

function renderTagFilter() {
  const select = $("#tagFilter");
  const tags = [...new Set(state.tasks.flatMap(task => task.tags || []))]
    .sort((a, b) => a.localeCompare(b, "zh-CN"));
  if (state.tag && !tags.some(tag => tag.toLocaleLowerCase() === state.tag.toLocaleLowerCase())) state.tag = "";
  select.replaceChildren(new Option("全部标签", ""));
  for (const tag of tags) select.add(new Option(`#${tag}`, tag));
  select.value = state.tag;
}

function taskElement(task, context = "workspace") {
  const li = document.createElement("li");
  li.className = `task-item priority-${task.priority}${task.status === "done" ? " is-completed" : ""}`;
  li.dataset.id = task.id;
  if (context === "workspace" && state.selectedIds.has(task.id)) li.classList.add("is-selected");
  if (context === "workspace" && state.taskLayout === "board" && !state.batchMode) {
    li.draggable = true;
    li.addEventListener("dragstart", event => {
      event.dataTransfer.setData("text/task-id", task.id);
      event.dataTransfer.effectAllowed = "move";
      li.classList.add("is-dragging");
    });
    li.addEventListener("dragend", () => li.classList.remove("is-dragging"));
  }

  const check = document.createElement("input");
  check.type = "checkbox";
  check.className = "task-check";
  if (context === "workspace" && state.batchMode) {
    check.classList.add("is-batch-check");
    check.checked = state.selectedIds.has(task.id);
    check.setAttribute("aria-label", `选择任务：${task.title}`);
    check.addEventListener("change", () => {
      if (check.checked) state.selectedIds.add(task.id);
      else state.selectedIds.delete(task.id);
      li.classList.toggle("is-selected", check.checked);
      updateBatchBar();
    });
  } else {
    check.checked = task.status === "done";
    check.setAttribute("aria-label", `${check.checked ? "恢复" : "完成"}任务：${task.title}`);
    check.addEventListener("change", async () => {
      const unfinished = (task.subtasks || []).filter(item => !item.is_completed).length;
      if (check.checked && unfinished && !confirm(`还有 ${unfinished} 个子任务未完成，仍要完成主任务吗？`)) {
        check.checked = false;
        return;
      }
      await setTaskStatus(task, check.checked ? "done" : "todo");
    });
  }

  const body = document.createElement("div");
  body.className = "task-body";
  const title = document.createElement("h3");
  title.className = "task-title";
  title.textContent = task.title;
  body.append(title);
  if (task.description) {
    const description = document.createElement("p");
    description.className = "task-description";
    description.textContent = task.description;
    body.append(description);
  }
  if (task.solution) body.append(taskSolutionOverview(task));
  const meta = document.createElement("div");
  meta.className = "task-meta";
  if (context === "history") meta.append(metaSpan(`✓ 完成于 ${formatDate(task.completed_at) || "较早记录"}`));
  const badge = document.createElement("span");
  badge.className = `badge badge-${task.priority}`;
  badge.textContent = priorityNames[task.priority] || task.priority;
  meta.append(badge);
  meta.append(inlineStatusEditor(task));
  const createdAt = metaSpan(`创建于 ${formatCreatedAt(task.created_at)}`);
  createdAt.classList.add("task-created-at");
  createdAt.title = task.created_at ? `完整创建时间：${new Date(task.created_at).toLocaleString("zh-CN")}` : "未记录创建时间";
  meta.append(createdAt);
  if (task.project) {
    const project = document.createElement("button");
    project.type = "button";
    project.className = "project-chip";
    project.style.setProperty("--project-color", task.project.color);
    project.textContent = `◆ ${task.project.name}`;
    project.addEventListener("click", () => {
      if (context === "history") {
        state.historyProject = task.project.id;
        renderCompletionHistory();
      } else openProjectTasks(task.project);
    });
    meta.append(project);
  }
  if (task.due_date) {
    const due = metaSpan(`◷ ${formatDate(task.due_date)}`);
    if (new Date(task.due_date) < new Date() && task.status !== "done") due.classList.add("is-overdue");
    meta.append(due);
  }
  if (task.estimated_minutes) meta.append(metaSpan(`⌛ ${task.estimated_minutes} 分钟`));
  if (task.subtask_progress?.total) {
    const progress = document.createElement("button");
    progress.type = "button";
    progress.className = "subtask-progress-pill";
    progress.textContent = `☷ ${task.subtask_progress.completed}/${task.subtask_progress.total}`;
    progress.title = isSubtaskPanelExpanded(task) ? "收起子任务" : "展开子任务";
    progress.addEventListener("click", () => toggleSubtasks(task.id));
    meta.append(progress);
  }
  if (task.actual_seconds || task.active_timer) {
    const time = metaSpan(`◷ ${formatDuration(taskElapsedSeconds(task))}`);
    time.classList.add("actual-time");
    time.dataset.timerTask = task.id;
    meta.append(time);
  }
  meta.append(inlineTagEditor(task));
  body.append(meta);
  body.append(taskResourceOverview(task));

  const actions = document.createElement("div");
  actions.className = "task-actions";
  const timer = actionButton(task.active_timer ? "停止计时" : "开始计时", task.active_timer ? "■" : "▶", () => toggleTaskTimer(task));
  timer.classList.add("timer-button");
  if (task.active_timer) timer.classList.add("is-running");
  const subtasks = actionButton(isSubtaskPanelExpanded(task) ? "收起子任务" : "管理子任务", "☷", () => toggleSubtasks(task.id));
  const resources = actionButton("资料与操作记录", "📎", () => openResourceModal(task));
  const edit = actionButton("编辑", "✎", () => openTaskModal(task));
  const remove = actionButton("删除", "⌫", () => deleteTask(task));
  actions.append(timer, subtasks, resources, edit, remove);
  li.append(check, body, actions);
  if (isSubtaskPanelExpanded(task)) li.append(subtaskPanel(task));
  return li;
}

function taskSolutionOverview(task) {
  const section = document.createElement("section");
  section.className = "task-solution-overview";
  section.setAttribute("aria-label", `${task.title}的解决方案`);
  const header = document.createElement("div");
  header.className = "task-solution-header";
  const heading = document.createElement("strong");
  heading.textContent = "◆ 解决方案";
  const edit = document.createElement("button");
  edit.type = "button";
  edit.className = "task-solution-edit";
  edit.textContent = "编辑方案";
  edit.addEventListener("click", () => {
    openTaskModal(task);
    setTimeout(() => $("#taskSolution").focus(), 0);
  });
  header.append(heading, edit);
  const content = document.createElement("div");
  content.className = "task-solution-content";
  content.textContent = task.solution;
  section.append(header, content);
  return section;
}

function taskResourceOverview(task) {
  const attachments = task.attachments || [];
  const hasNotes = Boolean((task.notes || "").trim());
  const overview = document.createElement("button");
  overview.type = "button";
  overview.className = `task-resource-overview${hasNotes || attachments.length ? " has-content" : " is-empty"}`;
  overview.setAttribute("aria-label", `打开“${task.title}”的笔记和附件`);

  const header = document.createElement("span");
  header.className = "resource-overview-header";
  const title = document.createElement("strong");
  title.textContent = "📝 任务资料";
  const count = document.createElement("span");
  const counts = [];
  if (hasNotes) counts.push("有笔记");
  if (attachments.length) counts.push(`${attachments.length} 个附件`);
  count.textContent = counts.length ? counts.join(" · ") : "点击添加笔记或附件";
  header.append(title, count);
  overview.append(header);

  if (hasNotes) {
    const preview = document.createElement("span");
    preview.className = "resource-note-preview";
    preview.textContent = task.notes.replace(/\s+/g, " ").trim();
    overview.append(preview);
  }
  if (attachments.length) {
    const files = document.createElement("span");
    files.className = "resource-file-preview";
    for (const attachment of attachments.slice(0, 3)) {
      const chip = document.createElement("span");
      chip.textContent = `${attachment.kind === "link" ? "↗" : "📎"} ${attachment.name}`;
      files.append(chip);
    }
    if (attachments.length > 3) {
      const more = document.createElement("span");
      more.textContent = `＋${attachments.length - 3}`;
      files.append(more);
    }
    overview.append(files);
  }
  overview.addEventListener("click", () => openResourceModal(task));
  return overview;
}

function metaSpan(text) {
  const el = document.createElement("span");
  el.className = "task-meta-item";
  el.textContent = text;
  return el;
}

function inlineStatusEditor(task) {
  const select = document.createElement("select");
  select.className = `inline-status-select status-${task.status}`;
  select.setAttribute("aria-label", `修改“${task.title}”的状态`);
  for (const [value, label] of [["todo", "○ 待处理"], ["doing", "◐ 进行中"], ["current", "▶ 当前进行"], ["done", "✓ 已完成"], ["archived", "▣ 已归档"]]) {
    select.add(new Option(label, value));
  }
  select.value = task.status;
  select.addEventListener("click", event => event.stopPropagation());
  select.addEventListener("change", async event => {
    const status = event.target.value;
    const unfinished = (task.subtasks || []).filter(item => !item.is_completed).length;
    if (status === "done" && unfinished && !confirm(`还有 ${unfinished} 个子任务未完成，仍要完成主任务吗？`)) {
      select.value = task.status;
      return;
    }
    select.disabled = true;
    if (await setTaskStatus(task, status)) {
      const labels = { todo: "待处理", doing: "进行中", current: "当前进行", done: "已完成" };
      toast(`任务状态已改为${labels[status]}`);
    }
  });
  return select;
}

function inlineTagEditor(task) {
  const editor = document.createElement("span");
  editor.className = "inline-tags";
  editor.setAttribute("aria-label", `${task.title}的标签`);
  const currentTags = [...(task.tags || [])];

  for (const tag of currentTags) {
    const chip = document.createElement("span");
    chip.className = "tag-chip";
    const label = document.createElement("button");
    label.type = "button";
    label.className = "tag-chip-filter";
    label.textContent = `#${tag}`;
    label.title = `筛选标签“${tag}”`;
    label.setAttribute("aria-label", `筛选标签 ${tag}`);
    label.addEventListener("click", event => {
      event.stopPropagation();
      state.tag = tag;
      $("#tagFilter").value = tag;
      renderTasks();
      toast(`正在查看标签 #${tag}`, "success", "标签筛选");
    });
    const close = document.createElement("button");
    close.type = "button";
    close.className = "tag-chip-remove";
    close.textContent = "×";
    close.title = `删除标签“${tag}”`;
    close.setAttribute("aria-label", `删除标签 ${tag}`);
    chip.append(label, close);
    close.addEventListener("click", async event => {
      event.stopPropagation();
      close.disabled = true;
      const nextTags = currentTags.filter(item => item !== tag);
      if (await updateTask(task.id, { tags: nextTags })) toast(`已移除标签 #${tag}`);
    });
    editor.append(chip);
  }

  const input = document.createElement("input");
  input.className = "tag-inline-input";
  input.maxLength = 80;
  input.setAttribute("list", "tagSuggestions");
  input.placeholder = "+ 添加标签";
  input.setAttribute("aria-label", `给“${task.title}”添加标签，按回车保存`);
  let committing = false;
  const commit = async () => {
    if (committing) return;
    const additions = input.value.split(/[,，]/).map(value => value.trim().replace(/^#/, "")).filter(Boolean);
    if (!additions.length) { input.value = ""; return; }
    const nextTags = [...currentTags];
    for (const tag of additions) {
      if (!nextTags.some(item => item.toLocaleLowerCase() === tag.toLocaleLowerCase())) nextTags.push(tag.slice(0, 40));
    }
    if (nextTags.length > 20) { toast("每个任务最多添加 20 个标签", "error"); return; }
    committing = true;
    input.disabled = true;
    const ok = await updateTask(task.id, { tags: nextTags });
    if (ok) toast(`已添加标签 ${additions.map(tag => `#${tag}`).join(" ")}`);
    committing = false;
  };
  input.addEventListener("keydown", event => {
    event.stopPropagation();
    if (event.key === "Enter") { event.preventDefault(); commit(); }
    if (event.key === "Escape") { input.value = ""; input.blur(); }
  });
  input.addEventListener("click", event => event.stopPropagation());
  input.addEventListener("change", commit);
  input.addEventListener("blur", commit);
  editor.append(input);
  return editor;
}

function actionButton(label, icon, handler) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "icon-btn icon-btn-sm";
  button.title = label;
  button.setAttribute("aria-label", label);
  button.textContent = icon;
  button.addEventListener("click", handler);
  return button;
}

function replaceTask(task) {
  const index = state.tasks.findIndex(item => item.id === task.id);
  if (index >= 0) state.tasks[index] = task;
  else state.tasks.unshift(task);
}

function formatDuration(totalSeconds) {
  const value = Math.max(0, Math.floor(totalSeconds || 0));
  const hours = Math.floor(value / 3600);
  const minutes = Math.floor((value % 3600) / 60);
  const seconds = value % 60;
  return hours
    ? `${String(hours).padStart(2, "0")}:${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`
    : `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
}

function taskElapsedSeconds(task) {
  let seconds = Number(task.actual_seconds || 0);
  if (task.active_timer?.started_at) {
    seconds += Math.max(0, Math.floor((Date.now() - new Date(task.active_timer.started_at).getTime()) / 1000));
  }
  return seconds;
}

function subtaskElapsedSeconds(subtask) {
  let seconds = Number(subtask.actual_seconds || 0);
  if (subtask.active_timer?.started_at) {
    seconds += Math.max(0, Math.floor((Date.now() - new Date(subtask.active_timer.started_at).getTime()) / 1000));
  }
  return seconds;
}

function activeSubtaskForTask(task) {
  const subtaskId = task.active_timer?.subtask_id;
  return subtaskId ? (task.subtasks || []).find(subtask => subtask.id === subtaskId) || null : null;
}

function ensureTimerTicker() {
  if (ensureTimerTicker.timer) return;
  ensureTimerTicker.timer = setInterval(() => {
    const activeTasks = state.tasks.filter(task => task.active_timer);
    for (const task of activeTasks) {
      const label = document.querySelector(`[data-timer-task="${task.id}"]`);
      if (label) label.textContent = `◷ ${formatDuration(taskElapsedSeconds(task))}`;
      const subtask = activeSubtaskForTask(task);
      if (subtask) {
        const subtaskLabel = document.querySelector(`[data-subtask-timer="${subtask.id}"]`);
        if (subtaskLabel) subtaskLabel.textContent = `◷ ${formatDuration(subtaskElapsedSeconds(subtask))} · 计时中`;
      }
    }
    if (activeTasks.length === 1 && !$("#activeTimerBar").hidden) {
      $("#activeTimerClock").textContent = formatDuration(taskElapsedSeconds(activeTasks[0]));
    }
  }, 1000);
}

function renderActiveTimerBar() {
  const activeTasks = state.tasks.filter(item => item.active_timer);
  const bar = $("#activeTimerBar");
  const pausedTasks = state.timerState?.paused_tasks || [];
  const cluster = $("#timerCluster");
  cluster.hidden = activeTasks.length === 0 && pausedTasks.length === 0;
  bar.hidden = activeTasks.length === 0;
  if (activeTasks.length) {
    const task = activeTasks[0];
    const isSingle = activeTasks.length === 1;
    bar.dataset.taskId = isSingle ? task.id : "";
    const subtask = activeSubtaskForTask(task);
    $("#activeTimerTitle").textContent = isSingle
      ? subtask ? `${task.title} · ${subtask.title}` : task.title
      : `${activeTasks.length} 个任务计时中`;
    $("#activeTimerClock").textContent = isSingle ? formatDuration(taskElapsedSeconds(task)) : "查看";
    bar.title = isSingle
      ? `停止“${task.title}”${subtask ? `下的子任务“${subtask.title}”` : ""}计时`
      : "查看所有当前进行的任务";
  }
  const groupButton = $("#timerGroupButton");
  const shouldPause = activeTasks.length > 0;
  groupButton.dataset.action = shouldPause ? "pause" : "resume";
  groupButton.classList.toggle("is-resume", !shouldPause);
  $("#timerGroupIcon").textContent = shouldPause ? "Ⅱ" : "▶";
  $("#timerGroupLabel").textContent = shouldPause ? `全部暂停${activeTasks.length > 1 ? ` ${activeTasks.length}` : ""}` : `继续全部${pausedTasks.length > 1 ? ` ${pausedTasks.length}` : ""}`;
  groupButton.title = shouldPause
    ? `暂停当前 ${activeTasks.length} 个计时任务`
    : `继续上次暂停的 ${pausedTasks.length} 个任务`;
}

async function toggleAllTimers() {
  const button = $("#timerGroupButton");
  const action = button.dataset.action === "resume" ? "resume-all" : "pause-all";
  button.disabled = true;
  try {
    const result = await api(`/api/timers/${action}`, { method: "POST" });
    await loadTasks();
    if (action === "pause-all") toast(`已暂停 ${result.paused_count} 个计时任务`);
    else toast(`已继续 ${result.resumed_count} 个计时任务`);
  } catch (error) { toast(error.message, "error"); }
  finally { button.disabled = false; }
}

async function toggleTaskTimer(task, quiet = false) {
  const action = task.active_timer ? "stop" : "start";
  try {
    const result = await api(`/api/tasks/${encodeURIComponent(task.id)}/timer/${action}`, { method: "POST" });
    replaceTask(result.task);
    state.activeTimer = result.timer;
    renderTasks();
    ensureTimerTicker();
    if (!quiet) {
      const timedSubtask = activeSubtaskForTask(result.task);
      toast(action === "start"
        ? timedSubtask ? `已开始计时，时间计入子任务“${timedSubtask.title}”` : `已开始为“${task.title}”计时`
        : `计时已保存：${formatDuration(result.task.actual_seconds)}`);
    }
    return result.task;
  } catch (error) { toast(error.message, "error"); return null; }
}

async function setTaskStatus(task, status) {
  if (status === "current") {
    if (task.active_timer) return updateTask(task.id, { status: "current" });
    return toggleTaskTimer(task, true);
  }
  if (task.active_timer) {
    const stopped = await toggleTaskTimer(task, true);
    if (!stopped) return null;
    if (status === "doing") return stopped;
    return updateTask(stopped.id, { status });
  }
  return updateTask(task.id, { status });
}

function isSubtaskPanelExpanded(task) {
  const hasSubtasks = Number(task.subtask_progress?.total || (task.subtasks || []).length) > 0;
  return state.expandedTasks.has(task.id) || (hasSubtasks && !state.collapsedTasks.has(task.id));
}

function toggleSubtasks(taskId) {
  const task = state.tasks.find(item => item.id === taskId);
  if (!task) return;
  if (isSubtaskPanelExpanded(task)) {
    state.expandedTasks.delete(taskId);
    state.collapsedTasks.add(taskId);
  } else {
    state.collapsedTasks.delete(taskId);
    state.expandedTasks.add(taskId);
  }
  renderTasks();
  if (isSubtaskPanelExpanded(task)) {
    setTimeout(() => document.querySelector(`[data-subtask-input="${taskId}"]`)?.focus(), 0);
  }
}

let activeSubtaskDragId = "";

function subtaskPanel(task) {
  const panel = document.createElement("section");
  panel.className = "subtask-panel";
  panel.setAttribute("aria-label", `${task.title}的子任务`);
  const total = task.subtask_progress?.total || 0;
  const completed = task.subtask_progress?.completed || 0;
  const header = document.createElement("div");
  header.className = "subtask-panel-header";
  const heading = document.createElement("strong");
  heading.textContent = `子任务 ${completed}/${total}`;
  const track = document.createElement("span");
  track.className = "subtask-progress-track";
  const bar = document.createElement("span");
  bar.style.width = `${total ? Math.round(completed / total * 100) : 0}%`;
  track.append(bar);
  header.append(heading, track);
  panel.append(header);

  const list = document.createElement("ul");
  list.className = "subtask-list";
  const subtasks = task.subtasks || [];
  for (const [index, subtask] of subtasks.entries()) {
    const item = document.createElement("li");
    item.className = `subtask-item${subtask.is_completed ? " is-completed" : ""}${subtask.active_timer ? " is-timing" : ""}`;
    item.dataset.subtaskId = subtask.id;
    const dragHandle = document.createElement("span");
    dragHandle.className = "subtask-drag-handle";
    dragHandle.textContent = "⠿";
    dragHandle.title = "拖动调整顺序";
    dragHandle.setAttribute("aria-hidden", "true");
    dragHandle.draggable = true;
    dragHandle.addEventListener("dragstart", event => {
      event.stopPropagation();
      activeSubtaskDragId = subtask.id;
      item.classList.add("is-dragging");
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/subtask-id", subtask.id);
      event.dataTransfer.setData("text/plain", subtask.id);
    });
    dragHandle.addEventListener("dragend", event => {
      event.stopPropagation();
      activeSubtaskDragId = "";
      clearSubtaskDropState(list);
    });
    item.addEventListener("dragover", event => {
      const draggedId = activeSubtaskDragId;
      if (!draggedId || draggedId === subtask.id) return;
      event.preventDefault();
      event.stopPropagation();
      clearSubtaskDropMarkers(list);
      const rect = item.getBoundingClientRect();
      item.classList.add(event.clientY < rect.top + rect.height / 2 ? "is-drop-before" : "is-drop-after");
    });
    item.addEventListener("drop", event => {
      const draggedId = event.dataTransfer.getData("text/subtask-id") || activeSubtaskDragId;
      if (!draggedId || draggedId === subtask.id) return;
      event.preventDefault();
      event.stopPropagation();
      const rect = item.getBoundingClientRect();
      const insertAfter = event.clientY >= rect.top + rect.height / 2;
      const orderedIds = subtasks.map(item => item.id).filter(id => id !== draggedId);
      let targetIndex = orderedIds.indexOf(subtask.id);
      if (insertAfter) targetIndex += 1;
      orderedIds.splice(targetIndex, 0, draggedId);
      clearSubtaskDropState(list);
      reorderSubtasks(task, orderedIds);
    });
    const check = document.createElement("input");
    check.type = "checkbox";
    check.className = "subtask-check";
    check.checked = subtask.is_completed;
    check.setAttribute("aria-label", `完成子任务：${subtask.title}`);
    check.addEventListener("change", () => updateSubtaskItem(subtask.id, { is_completed: check.checked }));
    const content = document.createElement("span");
    content.className = "subtask-content";
    const title = document.createElement("span");
    title.className = "subtask-title";
    title.textContent = subtask.title;
    content.append(title);
    if (subtask.description) {
      const description = document.createElement("span");
      description.className = "subtask-description";
      description.textContent = subtask.description;
      content.append(description);
    }
    if (subtask.actual_seconds || subtask.active_timer) {
      const timer = document.createElement("span");
      timer.className = "subtask-timer";
      timer.dataset.subtaskTimer = subtask.id;
      timer.textContent = `◷ ${formatDuration(subtaskElapsedSeconds(subtask))}${subtask.active_timer ? " · 计时中" : ""}`;
      content.append(timer);
    }
    const edit = actionButton("编辑子任务", "✎", () => openSubtaskModal(task, subtask));
    const remove = actionButton("删除子任务", "×", () => deleteSubtaskItem(subtask));
    const actions = document.createElement("span");
    actions.className = "subtask-actions";
    const moveUp = actionButton("上移子任务", "↑", () => moveSubtask(task, subtask.id, -1));
    const moveDown = actionButton("下移子任务", "↓", () => moveSubtask(task, subtask.id, 1));
    moveUp.disabled = index === 0;
    moveDown.disabled = index === subtasks.length - 1;
    actions.append(moveUp, moveDown, edit, remove);
    item.append(dragHandle, check, content, actions);
    list.append(item);
  }
  panel.append(list);

  const form = document.createElement("form");
  form.className = "subtask-add";
  const input = document.createElement("input");
  input.className = "input";
  input.placeholder = "添加一个可执行步骤…";
  input.maxLength = 300;
  input.dataset.subtaskInput = task.id;
  input.setAttribute("aria-label", "新子任务标题");
  const button = document.createElement("button");
  button.type = "submit";
  button.className = "btn btn-sm";
  button.textContent = "添加";
  form.append(input, button);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const title = input.value.trim();
    if (!title) return;
    button.disabled = true;
    try {
      const updated = await api(`/api/tasks/${encodeURIComponent(task.id)}/subtasks`, {
        method: "POST", body: JSON.stringify({ title }),
      });
      replaceTask(updated);
      renderTasks();
      setTimeout(() => document.querySelector(`[data-subtask-input="${task.id}"]`)?.focus(), 0);
    } catch (error) { toast(error.message, "error"); button.disabled = false; }
  });
  panel.append(form);
  return panel;
}

function clearSubtaskDropMarkers(list) {
  list.querySelectorAll(".is-drop-before,.is-drop-after").forEach(item => {
    item.classList.remove("is-drop-before", "is-drop-after");
  });
}

function clearSubtaskDropState(list) {
  clearSubtaskDropMarkers(list);
  list.querySelectorAll(".is-dragging").forEach(item => item.classList.remove("is-dragging"));
}

function moveSubtask(task, subtaskId, offset) {
  const orderedIds = (task.subtasks || []).map(item => item.id);
  const from = orderedIds.indexOf(subtaskId);
  const to = from + offset;
  if (from < 0 || to < 0 || to >= orderedIds.length) return;
  [orderedIds[from], orderedIds[to]] = [orderedIds[to], orderedIds[from]];
  reorderSubtasks(task, orderedIds);
}

async function reorderSubtasks(task, orderedIds) {
  try {
    const updated = await api(`/api/tasks/${encodeURIComponent(task.id)}/subtasks/reorder`, {
      method: "POST", body: JSON.stringify({ ids: orderedIds }),
    });
    replaceTask(updated);
    renderTasks();
    toast("子任务顺序已更新");
  } catch (error) { toast(error.message, "error"); await loadTasks(); }
}

function openSubtaskModal(task, subtask) {
  state.editingSubtaskId = subtask.id;
  state.editingSubtaskTaskId = task.id;
  $("#subtaskEditParent").textContent = `所属任务：${task.title}`;
  $("#subtaskEditTitle").value = subtask.title || "";
  $("#subtaskEditDescription").value = subtask.description || "";
  $("#subtaskEditModal").hidden = false;
  document.body.style.overflow = "hidden";
  setTimeout(() => $("#subtaskEditTitle").focus(), 0);
}

function closeSubtaskModal() {
  $("#subtaskEditModal").hidden = true;
  document.body.style.overflow = "";
  state.editingSubtaskId = null;
  state.editingSubtaskTaskId = null;
  $("#subtaskEditForm").reset();
}

async function saveSubtaskEdit(event) {
  event.preventDefault();
  const subtaskId = state.editingSubtaskId;
  if (!subtaskId) return;
  const title = $("#subtaskEditTitle").value.trim();
  const description = $("#subtaskEditDescription").value.trim();
  if (!title) return;
  const button = $("#saveSubtaskEdit");
  button.disabled = true;
  button.innerHTML = '<span class="spinner"></span>保存中';
  try {
    const task = await api(`/api/subtasks/${encodeURIComponent(subtaskId)}`, {
      method: "PATCH", body: JSON.stringify({ title, description }),
    });
    replaceTask(task);
    renderTasks();
    closeSubtaskModal();
    toast("子任务标题和详情已保存");
  } catch (error) {
    toast(error.message, "error");
  } finally {
    button.disabled = false;
    button.textContent = "保存修改";
  }
}

async function updateSubtaskItem(subtaskId, payload) {
  try {
    const task = await api(`/api/subtasks/${encodeURIComponent(subtaskId)}`, {
      method: "PATCH", body: JSON.stringify(payload),
    });
    replaceTask(task);
    renderTasks();
  } catch (error) { toast(error.message, "error"); await loadTasks(); }
}

async function deleteSubtaskItem(subtask) {
  if (!confirm(`删除子任务“${subtask.title}”吗？`)) return;
  try {
    const task = await api(`/api/subtasks/${encodeURIComponent(subtask.id)}`, { method: "DELETE" });
    replaceTask(task);
    renderTasks();
  } catch (error) { toast(error.message, "error"); }
}

function renderStats() {
  const workspaceTasks = state.tasks.filter(task => !isHistoricalCompletion(task));
  const count = status => workspaceTasks.filter(t => t.status === status).length;
  const done = count("done"), active = workspaceTasks.filter(t => t.status !== "archived").length;
  const today = localDay();
  const dueToday = state.tasks.filter(t => t.status !== "done" && t.due_date && localDay(t.due_date) === today).length;
  $("#allCount").textContent = workspaceTasks.length;
  $("#todoCount").textContent = count("todo");
  $("#doingCount").textContent = count("doing");
  $("#currentCount").textContent = count("current");
  $("#doneCount").textContent = state.tasks.filter(isHistoricalCompletion).length;
  $("#statTodo").textContent = count("todo");
  $("#statDoing").textContent = count("doing") + count("current");
  $("#statToday").textContent = dueToday;
  $("#statRate").textContent = `${active ? Math.round(done / active * 100) : 0}%`;
}

async function createTask(payload) {
  try {
    const task = await api("/api/tasks", { method: "POST", body: JSON.stringify(payload) });
    state.tasks.unshift(task);
    await loadTagHistory();
    renderTasks();
    locateCreatedTask(task);
    toast("任务已加入清单");
    return task;
  } catch (error) { toast(error.message, "error"); return null; }
}

async function smartCreateTask(text) {
  const button = $("#quickAddButton");
  button.disabled = true;
  button.innerHTML = '<span class="spinner"></span><span class="btn-label">识别中</span>';
  try {
    const result = await api("/api/tasks/smart", { method: "POST", body: JSON.stringify({
      text, project_id: $("#quickProject").value || null,
    }) });
    state.tasks.unshift(result.task);
    await loadTagHistory();
    renderTasks();
    locateCreatedTask(result.task);
    $("#quickTitle").value = "";
    const source = result.source === "deepseek" ? "DeepSeek 已识别并创建任务" : "已通过本地规则识别并创建任务";
    toast(source + (result.warning ? "（AI 暂不可用）" : ""));
    return result.task;
  } catch (error) { toast(error.message, "error"); return null; }
  finally {
    button.disabled = false;
    button.innerHTML = '<span>✦</span><span class="btn-label">智能添加</span>';
  }
}

async function manualQuickAdd() {
  const title = $("#quickTitle").value.trim();
  if (!title) return toast("请输入任务标题", "error");
  const typedTags = $("#quickTags").value.split(/[,，]/).map(value => value.trim().replace(/^#/, "")).filter(Boolean);
  const tags = [...new Set([...state.quickSelectedTags, ...typedTags])];
  const button = $("#quickManualButton");
  button.disabled = true;
  try {
    const task = await createTask({
      title, priority: $("#quickPriority").value, tags, project_id: $("#quickProject").value || null,
    });
    if (task) {
      $("#quickTitle").value = "";
      $("#quickTags").value = "";
      $("#quickPriority").value = "medium";
      state.quickSelectedTags.clear();
      renderQuickTagOptions();
    }
  } finally { button.disabled = false; }
}

async function updateTask(id, payload) {
  try {
    const task = await api(`/api/tasks/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(payload) });
    const index = state.tasks.findIndex(item => item.id === id);
    if (index >= 0) state.tasks[index] = task;
    if (payload.tags) await loadTagHistory();
    renderTasks();
    return task;
  } catch (error) { toast(error.message, "error"); await loadTasks(); return null; }
}

async function deleteTask(task) {
  if (!confirm(`将“${task.title}”移到回收站吗？之后可以恢复。`)) return;
  try {
    await api(`/api/tasks/${encodeURIComponent(task.id)}`, { method: "DELETE" });
    state.tasks = state.tasks.filter(item => item.id !== task.id);
    renderTasks(); await loadRecycleBin();
    toast("任务已移到回收站");
  } catch (error) { toast(error.message, "error"); }
}

function setTaskLayout(layout) {
  state.taskLayout = layout === "board" ? "board" : "list";
  localStorage.setItem("taskLayout", state.taskLayout);
  $("#listViewButton").classList.toggle("is-active", state.taskLayout === "list");
  $("#boardViewButton").classList.toggle("is-active", state.taskLayout === "board");
  renderTasks();
}

function setBatchMode(enabled) {
  state.batchMode = Boolean(enabled);
  if (!state.batchMode) state.selectedIds.clear();
  $("#batchModeButton").classList.toggle("btn-primary", state.batchMode);
  $("#batchModeButton").textContent = state.batchMode ? "退出批量" : "☑ 批量操作";
  renderTasks();
}

function updateBatchBar() {
  const bar = $("#batchBar");
  bar.hidden = !state.batchMode;
  if (!state.batchMode) return;
  $("#batchCount").textContent = `已选择 ${state.selectedIds.size} 项`;
  const visibleIds = [...document.querySelectorAll("#taskList .task-item, #kanbanBoard .task-item")].map(item => item.dataset.id);
  const allSelected = visibleIds.length > 0 && visibleIds.every(id => state.selectedIds.has(id));
  $("#batchSelectVisible").textContent = allSelected ? "取消当前选择" : "选择当前结果";
}

async function applyBatchChanges() {
  if (!state.selectedIds.size) return toast("请先选择任务", "error");
  const changes = {};
  if ($("#batchStatus").value) changes.status = $("#batchStatus").value;
  if ($("#batchPriority").value) changes.priority = $("#batchPriority").value;
  const tag = $("#batchTag").value.trim().replace(/^#/, "");
  if (tag) changes.add_tags = [tag];
  if ($("#batchDue").value) changes.due_date = new Date($("#batchDue").value).toISOString();
  if (!Object.keys(changes).length) return toast("请选择至少一项要修改的内容", "error");
  const button = $("#batchApply");
  button.disabled = true;
  try {
    const result = await api("/api/tasks/batch", {
      method: "POST", body: JSON.stringify({ ids: [...state.selectedIds], action: "update", changes }),
    });
    state.selectedIds.clear();
    $("#batchStatus").value = "";
    $("#batchPriority").value = "";
    $("#batchTag").value = "";
    $("#batchDue").value = "";
    await Promise.all([loadTasks(), loadTagHistory(), loadIssues()]);
    toast(`已更新 ${result.updated} 个任务`);
  } catch (error) { toast(error.message, "error"); }
  finally { button.disabled = false; }
}

async function deleteSelectedTasks() {
  const count = state.selectedIds.size;
  if (!count) return toast("请先选择任务", "error");
  if (!confirm(`将选中的 ${count} 个任务移到回收站吗？子任务、计时和附件都会保留。`)) return;
  try {
    const result = await api("/api/tasks/batch", {
      method: "POST", body: JSON.stringify({ ids: [...state.selectedIds], action: "delete" }),
    });
    state.selectedIds.clear();
    await Promise.all([loadTasks(), loadRecycleBin()]);
    toast(`已将 ${result.deleted} 个任务移到回收站`);
  } catch (error) { toast(error.message, "error"); }
}

async function exportBackup() {
  try {
    const backup = await api("/api/backup");
    const blob = new Blob([JSON.stringify(backup, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `序光待办备份-${localDay()}.json`;
    document.body.append(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
    toast("备份文件已导出");
  } catch (error) { toast(error.message, "error"); }
}

async function downloadReport(format, button) {
  const projectId = $("#exportProject").value;
  const query = new URLSearchParams({ format });
  if (projectId) query.set("project_id", projectId);
  const original = button.textContent;
  button.disabled = true;
  button.innerHTML = '<span class="spinner"></span>生成中';
  try {
    const response = await fetch(`/api/export?${query}`);
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.error || `导出失败（${response.status}）`);
    }
    const disposition = response.headers.get("Content-Disposition") || "";
    const match = disposition.match(/filename\*=UTF-8''([^;]+)/i);
    const filename = match ? decodeURIComponent(match[1]) : `序光待办-${localDay()}.${format === "markdown" ? "md" : format}`;
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = url; link.download = filename;
    document.body.append(link); link.click(); link.remove(); URL.revokeObjectURL(url);
    toast(`${format.toUpperCase()} 报告已导出`);
  } catch (error) { toast(error.message, "error"); }
  finally { button.disabled = false; button.textContent = original; }
}

function commandDefinitions() {
  const commands = [
    { icon: "＋", title: "新建普通任务", subtitle: "打开完整任务编辑框", keywords: "new task 新建 添加 n", run: () => openTaskModal() },
    { icon: "✦", title: "智能添加任务", subtitle: "聚焦自然语言快速输入", keywords: "ai 智能 自然语言 quick q", run: () => { showView("tasks"); $("#quickTitle").focus(); } },
    { icon: "☷", title: "前往全部任务", subtitle: "查看任务列表", keywords: "任务 tasks", run: () => showView("tasks") },
    { icon: "●", title: "前往完成记录", subtitle: "查看今天以前完成的任务", keywords: "已完成 历史 记录 completed history", run: () => showView("history") },
    { icon: "◇", title: "前往问题记录", subtitle: "查看尚未解决的问题", keywords: "问题 issues", run: () => showView("issues") },
    { icon: "◆", title: "前往项目中心", subtitle: "管理项目分组", keywords: "项目 projects", run: () => showView("projects") },
    { icon: "▣", title: "前往处理方式库", subtitle: "保存和查找可复用的技术方案", keywords: "处理方式 知识库 文档 markdown knowledge", run: () => showView("knowledge") },
    { icon: "▥", title: "前往数据仪表盘", subtitle: "查看趋势、时间和项目进度", keywords: "数据 仪表盘 dashboard 统计", run: () => showView("dashboard") },
    { icon: "♲", title: "前往回收站", subtitle: "恢复或彻底删除内容", keywords: "回收站 删除 恢复 recycle", run: () => showView("recycle") },
    { icon: "▤", title: "前往每日总结", subtitle: "生成或确认今日总结", keywords: "总结 summary", run: () => showView("summary") },
    { icon: "▧", title: "前往周期报告", subtitle: "生成周报或月报", keywords: "周报 月报 周期 报告 weekly monthly report", run: () => showView("periodReport") },
    { icon: "▦", title: "前往日历", subtitle: "查看任务与总结日历", keywords: "日历 calendar", run: () => showView("calendar") },
    { icon: "✦", title: "前往 Agent 工作台", subtitle: "使用多 Agent 智能规划", keywords: "agent 规划 ai", run: () => showView("agents") },
    { icon: "⇩", title: "导出数据报告", subtitle: "Markdown、CSV 或 PDF", keywords: "导出 export pdf csv markdown", run: () => showView("settings") },
  ];
  const activeCount = state.tasks.filter(task => task.active_timer).length;
  const pausedCount = state.timerState?.paused_tasks?.length || 0;
  if (activeCount) commands.unshift({ icon: "Ⅱ", title: "暂停全部计时", subtitle: `一次暂停 ${activeCount} 个当前进行任务`, keywords: "暂停 全部 计时 pause all", run: toggleAllTimers });
  else if (pausedCount) commands.unshift({ icon: "▶", title: "继续全部计时", subtitle: `继续上次暂停的 ${pausedCount} 个任务`, keywords: "继续 全部 计时 resume all", run: toggleAllTimers });
  for (const task of state.tasks.filter(item => item.status !== "archived").slice(0, 50)) {
    commands.push({ icon: "✎", title: `打开任务：${task.title}`, subtitle: `${priorityNames[task.priority]}优先级 · ${task.project?.name || "未分组"}`,
      keywords: `任务 编辑 ${task.title} ${task.description || ""} ${task.solution || ""} ${(task.tags || []).join(" ")}`, run: () => openTaskModal(task) });
    if (task.status !== "done") commands.push({ icon: task.active_timer ? "■" : "▶", title: `${task.active_timer ? "停止" : "开始"}计时：${task.title}`,
      subtitle: task.active_timer ? "停止后回到进行中" : "开始后设为当前进行", keywords: `计时 timer ${task.title}`,
      run: () => toggleTaskTimer(task) });
  }
  return commands;
}

function closeCommandPalette() {
  $("#commandPaletteModal").hidden = true;
}

function openCommandPalette() {
  $("#commandSearch").value = "";
  state.commandIndex = 0;
  $("#commandPaletteModal").hidden = false;
  renderCommandPalette();
  setTimeout(() => $("#commandSearch").focus(), 0);
}

function renderCommandPalette() {
  const query = $("#commandSearch").value.trim().toLocaleLowerCase();
  state.commandResults = commandDefinitions().filter(command =>
    !query || `${command.title} ${command.subtitle} ${command.keywords}`.toLocaleLowerCase().includes(query)
  ).slice(0, 40);
  if (state.commandIndex >= state.commandResults.length) state.commandIndex = Math.max(0, state.commandResults.length - 1);
  const list = $("#commandList");
  list.replaceChildren();
  state.commandResults.forEach((command, index) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = `command-item${index === state.commandIndex ? " is-selected" : ""}`;
    button.innerHTML = '<span class="command-icon"></span><span><strong></strong><small></small></span><kbd>Enter</kbd>';
    $(".command-icon", button).textContent = command.icon;
    $("strong", button).textContent = command.title;
    $("small", button).textContent = command.subtitle;
    button.addEventListener("mouseenter", () => {
      state.commandIndex = index;
      $$(".command-item", list).forEach((item, itemIndex) => item.classList.toggle("is-selected", itemIndex === index));
    });
    button.addEventListener("click", () => runCommand(command));
    list.append(button);
  });
  $("#commandEmpty").hidden = state.commandResults.length !== 0;
}

function runCommand(command = state.commandResults[state.commandIndex]) {
  if (!command) return;
  closeCommandPalette();
  command.run();
}

async function restoreBackupFile(file) {
  if (!file) return;
  if (file.size > 100_000_000) return toast("备份文件超过 100MB，无法导入", "error");
  let backup;
  try { backup = JSON.parse(await file.text()); }
  catch { return toast("无法读取该备份文件", "error"); }
  if (!confirm("恢复后，当前任务、总结和计时记录将被备份内容替换。API Key 会保留。确定继续吗？")) return;
  try {
    const result = await api("/api/backup/restore", { method: "POST", body: JSON.stringify(backup) });
    state.selectedIds.clear();
    await Promise.all([loadTasks(), loadTagHistory(), loadIssues(), loadProjects(), loadKnowledgeArticles(), loadRecycleBin()]);
    const count = result.counts?.tasks || 0;
    toast(`备份恢复完成，共 ${count} 个任务`);
  } catch (error) { toast(error.message, "error"); }
  finally { $("#backupFile").value = ""; }
}

function currentResourceTask() {
  return state.tasks.find(task => task.id === state.resourceTaskId) || null;
}

function openResourceModal(task) {
  state.resourceTaskId = task.id;
  $("#resourceTaskTitle").textContent = task.title;
  $("#resourceNotes").value = task.notes || "";
  $("#resourceSaveStatus").textContent = "";
  renderResourceAttachments(task);
  loadTaskActivities();
  $("#resourceModal").hidden = false;
  document.body.style.overflow = "hidden";
}

function closeResourceModal() {
  $("#resourceModal").hidden = true;
  state.resourceTaskId = null;
  state.taskActivities = [];
  document.body.style.overflow = "";
}

function formatFileSize(size) {
  const bytes = Number(size || 0);
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function isImageAttachment(attachment) {
  return attachment.kind === "file" && (attachment.mime_type || "").startsWith("image/");
}

function openImagePreview(url, name = "图片预览") {
  const image = $("#imagePreviewImage");
  image.classList.remove("is-zoomed");
  image.src = url;
  image.alt = name;
  $("#imagePreviewTitle").textContent = name;
  $("#imagePreviewZoom").textContent = "原始尺寸";
  $("#imagePreviewModal").hidden = false;
}

function closeImagePreview() {
  $("#imagePreviewModal").hidden = true;
  $("#imagePreviewImage").removeAttribute("src");
}

function toggleImagePreviewZoom() {
  const image = $("#imagePreviewImage");
  const zoomed = image.classList.toggle("is-zoomed");
  $("#imagePreviewZoom").textContent = zoomed ? "适应窗口" : "原始尺寸";
}

function bindImagePreviewTrigger(element, url, name) {
  element.classList.add("is-previewable");
  element.tabIndex = 0;
  element.setAttribute("role", "button");
  element.setAttribute("aria-label", `预览图片：${name}`);
  element.addEventListener("click", () => openImagePreview(url, name));
  element.addEventListener("keydown", event => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      openImagePreview(url, name);
    }
  });
}

function renderResourceAttachments(task) {
  const list = $("#attachmentList");
  list.replaceChildren();
  const attachments = task.attachments || [];
  for (const attachment of attachments) {
    const item = document.createElement("div");
    item.className = "attachment-item";
    let icon;
    const imageAttachment = isImageAttachment(attachment);
    const attachmentUrl = attachment.kind === "link" ? attachment.url : `/api/attachments/${encodeURIComponent(attachment.id)}/content`;
    if (imageAttachment) {
      icon = document.createElement("img");
      icon.className = "attachment-thumbnail";
      icon.src = attachmentUrl;
      icon.alt = "";
      icon.loading = "lazy";
      bindImagePreviewTrigger(icon, attachmentUrl, attachment.name);
    } else {
      icon = document.createElement("span");
      icon.className = "attachment-icon";
      icon.textContent = attachment.kind === "link" ? "↗" : "▤";
    }
    const details = document.createElement("div");
    details.className = "attachment-details";
    const name = document.createElement("span");
    name.className = "attachment-name";
    name.textContent = attachment.name;
    if (imageAttachment) bindImagePreviewTrigger(name, attachmentUrl, attachment.name);
    const meta = document.createElement("span");
    meta.className = "attachment-meta";
    meta.textContent = attachment.kind === "link" ? attachment.url : `${formatFileSize(attachment.size)} · ${attachment.mime_type || "文件"}`;
    details.append(name, meta);
    const actions = document.createElement("div");
    actions.className = "attachment-actions";
    const open = actionButton(attachment.kind === "link" ? "打开链接" : imageAttachment ? "预览图片" : "查看文件", imageAttachment ? "▣" : "↗", () => {
      if (imageAttachment) openImagePreview(attachmentUrl, attachment.name);
      else window.open(attachmentUrl, "_blank", "noopener,noreferrer");
    });
    const remove = actionButton("删除附件", "×", () => removeAttachment(attachment));
    remove.classList.add("btn-danger");
    actions.append(open, remove);
    item.append(icon, details, actions);
    list.append(item);
  }
  $("#attachmentEmpty").hidden = attachments.length !== 0;
  list.hidden = attachments.length === 0;
}

async function saveResourceNotes() {
  const task = currentResourceTask();
  if (!task) return;
  const button = $("#saveTaskNotes");
  button.disabled = true;
  $("#resourceSaveStatus").textContent = "保存中…";
  try {
    const updated = await api(`/api/tasks/${encodeURIComponent(task.id)}/notes`, {
      method: "PATCH", body: JSON.stringify({ content: $("#resourceNotes").value }),
    });
    replaceTask(updated);
    renderTasks();
    $("#resourceSaveStatus").textContent = "笔记已保存";
    await loadTaskActivities();
  } catch (error) { toast(error.message, "error"); $("#resourceSaveStatus").textContent = ""; }
  finally { button.disabled = false; }
}

function fileAsBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",", 2)[1] || "");
    reader.onerror = () => reject(new Error(`无法读取文件：${file.name}`));
    reader.readAsDataURL(file);
  });
}

async function uploadResourceFiles(files) {
  const task = currentResourceTask();
  if (!task || !files.length) return;
  let updated = task;
  $("#resourceSaveStatus").textContent = "上传附件中…";
  try {
    for (const file of files) {
      if (file.size > 8_000_000) throw new Error(`“${file.name}”超过 8MB`);
      updated = await api(`/api/tasks/${encodeURIComponent(task.id)}/attachments`, {
        method: "POST",
        body: JSON.stringify({ kind: "file", name: file.name, mime_type: file.type || "application/octet-stream", data_base64: await fileAsBase64(file) }),
      });
    }
    replaceTask(updated);
    renderTasks();
    renderResourceAttachments(updated);
    $("#resourceSaveStatus").textContent = `已添加 ${files.length} 个文件`;
    await loadTaskActivities();
  } catch (error) { toast(error.message, "error"); $("#resourceSaveStatus").textContent = ""; }
  finally { $("#resourceFiles").value = ""; }
}

function clipboardImageFiles(event) {
  const items = [...(event.clipboardData?.items || [])];
  const images = items
    .filter(item => item.kind === "file" && item.type.startsWith("image/"))
    .map(item => item.getAsFile())
    .filter(Boolean);
  const stamp = new Date().toLocaleString("zh-CN", {
    year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit",
  }).replace(/[\s/:]/g, "-");
  return images.map((file, index) => {
    const extension = (file.type.split("/", 2)[1] || "png").replace("jpeg", "jpg").replace(/[^a-z0-9.+-]/gi, "") || "png";
    return new File([file], `粘贴图片-${stamp}${images.length > 1 ? `-${index + 1}` : ""}.${extension}`, { type: file.type });
  });
}

async function pasteResourceImages(event) {
  if ($("#resourceModal").hidden) return;
  const files = clipboardImageFiles(event);
  if (!files.length) return;
  event.preventDefault();
  const zone = $("#imagePasteZone");
  zone.classList.add("is-pasting");
  $("#resourceSaveStatus").textContent = `正在保存 ${files.length} 张粘贴图片…`;
  try {
    await uploadResourceFiles(files);
    toast(`已粘贴 ${files.length} 张图片`);
  } finally {
    zone.classList.remove("is-pasting");
  }
}

async function addResourceLink(event) {
  event.preventDefault();
  const task = currentResourceTask();
  if (!task) return;
  try {
    const updated = await api(`/api/tasks/${encodeURIComponent(task.id)}/attachments`, {
      method: "POST", body: JSON.stringify({
        kind: "link", name: $("#resourceLinkName").value.trim(), url: $("#resourceLinkUrl").value.trim(),
      }),
    });
    replaceTask(updated);
    renderTasks();
    renderResourceAttachments(updated);
    event.target.reset();
    $("#resourceSaveStatus").textContent = "链接已添加";
    await loadTaskActivities();
  } catch (error) { toast(error.message, "error"); }
}

async function removeAttachment(attachment) {
  if (!confirm(`删除“${attachment.name}”吗？`)) return;
  try {
    const updated = await api(`/api/attachments/${encodeURIComponent(attachment.id)}`, { method: "DELETE" });
    replaceTask(updated);
    renderTasks();
    renderResourceAttachments(updated);
    $("#resourceSaveStatus").textContent = "附件已删除";
    await loadTaskActivities();
  } catch (error) { toast(error.message, "error"); }
}

function openTaskModal(task = null) {
  state.editingId = task?.id || null;
  state.modalSelectedTags = new Set(task?.tags || []);
  $("#modalTitle").textContent = task ? "编辑任务" : "新建任务";
  $("#taskTitle").value = task?.title || "";
  $("#taskDescription").value = task?.description || "";
  $("#taskSolution").value = task?.solution || "";
  $("#taskStatus").value = task?.status || "todo";
  $("#taskPriority").value = task?.priority || "medium";
  $("#taskDue").value = toDatetimeLocal(task?.due_date);
  $("#taskMinutes").value = task?.estimated_minutes || "";
  $("#taskProject").value = task?.project_id || state.project || "";
  $("#taskTags").value = "";
  renderTaskTagPicker();
  $("#taskModal").hidden = false;
  document.body.style.overflow = "hidden";
  setTimeout(() => $("#taskTitle").focus(), 0);
}

function closeTaskModal() {
  $("#taskModal").hidden = true;
  document.body.style.overflow = "";
  state.editingId = null;
  state.modalSelectedTags = new Set();
}

async function loadTagHistory() {
  try {
    state.tagHistory = await api("/api/tags");
    renderTagSuggestions();
    renderTagLibrary();
    renderTaskTagPicker();
    renderProjectAutoTags();
  } catch (error) { toast(error.message, "error"); }
}

function renderTaskTagPicker() {
  const picker = $("#taskTagPicker");
  if (!picker) return;
  const names = [...new Set([...state.tagHistory.map(item => item.name), ...state.modalSelectedTags])]
    .sort((a, b) => a.localeCompare(b, "zh-CN"));
  picker.replaceChildren();
  for (const name of names) {
    const button = document.createElement("button");
    button.type = "button";
    const selected = [...state.modalSelectedTags].some(tag => tag.toLocaleLowerCase() === name.toLocaleLowerCase());
    button.className = `task-tag-option${selected ? " is-selected" : ""}`;
    button.textContent = `${selected ? "✓ " : "#"}${name}`;
    button.setAttribute("aria-pressed", String(selected));
    button.addEventListener("click", () => {
      const existing = [...state.modalSelectedTags].find(tag => tag.toLocaleLowerCase() === name.toLocaleLowerCase());
      if (existing) state.modalSelectedTags.delete(existing);
      else state.modalSelectedTags.add(name);
      renderTaskTagPicker();
    });
    picker.append(button);
  }
  if (!names.length) {
    const empty = document.createElement("span");
    empty.className = "task-tag-picker-empty";
    empty.textContent = "暂无历史标签，可在下方输入新标签";
    picker.append(empty);
  }
}

function renderTagSuggestions() {
  const suggestions = $("#tagSuggestions");
  suggestions.replaceChildren();
  for (const tag of state.tagHistory) {
    const option = document.createElement("option");
    option.value = tag.name;
    option.label = tag.usage_count ? `${tag.usage_count} 个任务使用` : "历史标签";
    suggestions.append(option);
  }
  renderQuickTagOptions();
}

async function loadTaskActivities() {
  const task = currentResourceTask();
  if (!task) return;
  try {
    state.taskActivities = await api(`/api/tasks/${encodeURIComponent(task.id)}/activities`);
    renderTaskActivities();
  } catch (error) { toast(error.message, "error"); }
}

function renderTaskActivities() {
  const root = $("#taskActivityList");
  root.replaceChildren();
  const icons = {
    created: "＋", updated: "✎", status_changed: "◐", priority_changed: "!", notes_updated: "▤",
    attachment_added: "📎", attachment_deleted: "×", subtask_added: "☑", subtask_updated: "☑",
    subtask_reordered: "↕",
    subtask_completed: "✓", subtask_reopened: "↺", subtask_deleted: "×", timer_started: "▶",
    timer_stopped: "■", project_auto_assigned: "◆", deleted: "♲", restored: "↺",
  };
  for (const activity of state.taskActivities) {
    const item = document.createElement("article");
    item.className = `task-activity-item activity-${activity.action}`;
    const mark = document.createElement("span");
    mark.className = "task-activity-mark";
    mark.textContent = icons[activity.action] || "•";
    const body = document.createElement("div");
    const text = document.createElement("p"); text.textContent = activity.content;
    const time = document.createElement("time"); time.dateTime = activity.created_at; time.textContent = formatDate(activity.created_at);
    body.append(text, time); item.append(mark, body); root.append(item);
  }
  $("#taskActivityEmpty").hidden = state.taskActivities.length !== 0;
  root.hidden = state.taskActivities.length === 0;
}

function renderQuickTagOptions() {
  const select = $("#quickTagSelect");
  const selectedRoot = $("#quickSelectedTags");
  if (!select || !selectedRoot) return;
  select.replaceChildren(new Option("选择标签…", ""));
  for (const tag of state.tagHistory) {
    if ([...state.quickSelectedTags].some(name => name.toLocaleLowerCase() === tag.name.toLocaleLowerCase())) continue;
    select.append(new Option(tag.name, tag.name));
  }
  selectedRoot.replaceChildren();
  for (const tag of state.quickSelectedTags) {
    const chip = document.createElement("button");
    chip.type = "button";
    chip.className = "quick-selected-tag";
    chip.textContent = `#${tag} ×`;
    chip.title = `移除标签 ${tag}`;
    chip.addEventListener("click", () => {
      state.quickSelectedTags.delete(tag);
      renderQuickTagOptions();
    });
    selectedRoot.append(chip);
  }
  selectedRoot.hidden = state.quickSelectedTags.size === 0;
}

function renderTagLibrary() {
  const list = $("#tagLibraryList");
  list.replaceChildren();
  for (const tag of state.tagHistory) {
    const item = document.createElement("div");
    item.className = "tag-library-item";
    const icon = document.createElement("span");
    icon.className = "tag-library-icon";
    icon.textContent = "#";
    const details = document.createElement("div");
    const name = document.createElement("p");
    name.className = "tag-library-name";
    name.textContent = tag.name;
    const usage = document.createElement("p");
    usage.className = "tag-library-usage";
    usage.textContent = tag.usage_count ? `当前用于 ${tag.usage_count} 个任务` : "当前没有任务使用";
    details.append(name, usage);
    const remove = actionButton("删除历史记录", "⌫", () => deleteTagHistory(tag));
    remove.classList.add("btn-danger");
    item.append(icon, details, remove);
    list.append(item);
  }
  $("#tagLibraryEmpty").hidden = state.tagHistory.length !== 0;
  list.hidden = state.tagHistory.length === 0;
}

async function deleteTagHistory(tag) {
  if (!confirm(`从标签历史中删除“${tag.name}”吗？任务上已有的该标签不会被移除。`)) return;
  try {
    await api(`/api/tags/${encodeURIComponent(tag.name)}`, { method: "DELETE" });
    state.tagHistory = state.tagHistory.filter(item => item.name.toLocaleLowerCase() !== tag.name.toLocaleLowerCase());
    renderTagSuggestions();
    renderTagLibrary();
    toast(`已删除标签历史 #${tag.name}`);
  } catch (error) { toast(error.message, "error"); }
}

function openTagManager() {
  renderTagLibrary();
  $("#tagManagerModal").hidden = false;
  document.body.style.overflow = "hidden";
}

function closeTagManager() {
  $("#tagManagerModal").hidden = true;
  document.body.style.overflow = "";
}

function showView(view) {
  if (state.view === "knowledge" && view !== "knowledge" && !canLeaveKnowledgeEditor()) return false;
  state.view = view;
  for (const name of ["tasks", "history", "issues", "summary", "periodReport", "calendar", "projects", "knowledge", "dashboard", "recycle", "agents", "settings"]) $(`#${name}View`).hidden = name !== view;
  $("#searchBox").hidden = view !== "tasks";
  $("#newTaskTop").hidden = view !== "tasks";
  $$(".nav-item[data-view]").forEach(item => item.classList.toggle("is-active", item.dataset.view === view));
  if (view === "settings") loadSettings();
  if (view === "agents") loadAgents();
  if (view === "issues") loadIssues();
  if (view === "projects") renderProjects();
  if (view === "knowledge") loadKnowledgeArticles();
  if (view === "history") renderCompletionHistory();
  if (view === "summary") loadDailySummary();
  if (view === "periodReport") loadPeriodReport();
  if (view === "calendar") loadCalendarSummaries();
  if (view === "dashboard") loadDashboard();
  if (view === "recycle") loadRecycleBin();
  $("#appShell").classList.remove("is-sidebar-open");
  return true;
}

async function loadAgents() {
  try {
    state.agents = await api("/api/agents");
    const list = $("#agentList");
    list.replaceChildren();
    for (const agent of state.agents) {
      const label = document.createElement("label");
      label.className = "agent-card is-active";
      label.innerHTML = `<span class="agent-avatar"></span><span><span class="agent-name"></span><span class="agent-role"></span></span><input type="checkbox" checked>`;
      $(".agent-avatar", label).textContent = agent.icon || "✦";
      $(".agent-name", label).textContent = agent.name;
      $(".agent-role", label).textContent = agent.description;
      const checkbox = $("input", label);
      checkbox.value = agent.id;
      checkbox.addEventListener("change", () => label.classList.toggle("is-active", checkbox.checked));
      list.append(label);
    }
  } catch (error) { toast(error.message, "error"); }
}

function appendMessage(text, user = false) {
  const message = document.createElement("div");
  message.className = `message${user ? " is-user" : ""}`;
  const bubble = document.createElement("div");
  bubble.className = "message-bubble";
  bubble.textContent = text;
  message.append(bubble);
  $("#chatMessages").append(message);
  message.scrollIntoView({ behavior: "smooth", block: "end" });
  return bubble;
}

function appendPlan(result) {
  const plan = result.plan || {};
  const bubble = appendMessage("");
  const summary = document.createElement("strong");
  summary.textContent = plan.summary || "规划已完成";
  bubble.append(summary);
  if (Array.isArray(plan.insights) && plan.insights.length) {
    const ul = document.createElement("ul");
    for (const insight of plan.insights) { const li = document.createElement("li"); li.textContent = insight; ul.append(li); }
    bubble.append(ul);
  }
  if (Array.isArray(plan.assumptions) && plan.assumptions.length) {
    const assumptions = document.createElement("p");
    assumptions.textContent = `规划假设：${plan.assumptions.join("；")}`;
    bubble.append(assumptions);
  }
  if (Array.isArray(plan.tasks) && plan.tasks.length) {
    const title = document.createElement("p");
    title.textContent = `已生成 ${plan.tasks.length} 个行动任务：`;
    bubble.append(title);
    const ol = document.createElement("ol");
    for (const task of plan.tasks) {
      const li = document.createElement("li");
      const subtaskCount = Array.isArray(task.subtasks) ? task.subtasks.length : 0;
      li.textContent = `${task.title}${task.estimated_minutes ? `（${task.estimated_minutes} 分钟）` : ""}${subtaskCount ? ` · ${subtaskCount} 个子任务` : ""}`;
      ol.append(li);
    }
    bubble.append(ol);
  }
  if (result.created_tasks?.length) {
    const note = document.createElement("p");
    note.textContent = `✓ ${result.created_tasks.length} 个任务已自动加入清单。`;
    bubble.append(note);
  }
  if (result.errors && Object.keys(result.errors).length) {
    const warning = document.createElement("p");
    warning.textContent = `部分 Agent 未响应：${Object.keys(result.errors).join("、")}`;
    bubble.append(warning);
  }
}

async function planObjective(event) {
  event.preventDefault();
  const objective = $("#objective").value.trim();
  const selected = $$("#agentList input:checked").map(input => input.value);
  if (!objective) return;
  if (!selected.length) return toast("请至少选择一位 Agent", "error");
  appendMessage(objective, true);
  const constraints = [];
  const projectId = $("#planProject").value || null;
  const sharedTags = [...new Set($("#planTags").value.split(/[,，]/).map(value => value.trim().replace(/^#/, "")).filter(Boolean))];
  const selectedProject = state.projects.find(project => project.id === projectId);
  if (selectedProject) constraints.push(`所有任务统一加入项目：${selectedProject.name}`);
  if (sharedTags.length) constraints.push(`所有任务统一标签：${sharedTags.map(tag => `#${tag}`).join("、")}`);
  if ($("#planDeadline").value) constraints.push(`期望完成日期：${$("#planDeadline").value}`);
  if ($("#planDailyMinutes").value) constraints.push(`每天可投入：${$("#planDailyMinutes").value} 分钟`);
  const planningObjective = constraints.length ? `${objective}\n执行约束：${constraints.join("；")}` : objective;
  $("#objective").value = "";
  $("#planButton").disabled = true;
  $("#planButton").innerHTML = '<span class="spinner"></span>规划中';
  $("#agentStatus").textContent = "专家协作中…";
  $$("#agentList .agent-card").forEach(card => card.classList.add("is-active"));
  try {
    const result = await api("/api/ai/plan", { method: "POST", body: JSON.stringify({
      objective: planningObjective, agents: selected, create_tasks: true,
      project_id: projectId, shared_tags: sharedTags,
    }) });
    appendPlan(result);
    await loadTasks();
    if (result.created_tasks?.length) locateCreatedTask(result.created_tasks[0]);
    $("#agentStatus").textContent = "规划完成";
    toast("智能计划已生成并加入任务");
  } catch (error) {
    appendMessage(`规划失败：${error.message}`);
    $("#agentStatus").textContent = "等待重试";
    toast(error.message, "error");
  } finally {
    $("#planButton").disabled = false;
    $("#planButton").textContent = "智能生成任务";
  }
}

function calendarMonthKey() {
  const cursor = state.calendarCursor;
  return `${cursor.getFullYear()}-${String(cursor.getMonth() + 1).padStart(2, "0")}`;
}

async function loadCalendarSummaries() {
  try {
    state.calendarSummaries = await api(`/api/daily-summaries?month=${encodeURIComponent(calendarMonthKey())}`);
  } catch (error) {
    state.calendarSummaries = [];
    toast(error.message, "error");
  }
  renderCalendar();
}

function renderCalendar() {
  const cursor = state.calendarCursor;
  const year = cursor.getFullYear(), month = cursor.getMonth();
  $("#calendarMonthLabel").textContent = new Intl.DateTimeFormat("zh-CN", { year: "numeric", month: "long" }).format(cursor);
  const first = new Date(year, month, 1);
  const mondayOffset = (first.getDay() + 6) % 7;
  const gridStart = new Date(year, month, 1 - mondayOffset);
  const grid = $("#calendarGrid");
  grid.replaceChildren();
  const today = localDay();
  for (let index = 0; index < 42; index += 1) {
    const date = new Date(gridStart.getFullYear(), gridStart.getMonth(), gridStart.getDate() + index);
    const key = localDay(date);
    const dayTasks = state.tasks.filter(task => task.due_date && localDay(task.due_date) === key);
    const daySummary = state.calendarSummaries.find(summary => summary.date === key);
    const cell = document.createElement("button");
    cell.type = "button";
    cell.className = "calendar-day";
    if (date.getMonth() !== month) cell.classList.add("is-outside");
    if (key === today) cell.classList.add("is-today");
    if (key === state.calendarSelected) cell.classList.add("is-selected");
    if (daySummary) cell.classList.add("has-summary");
    cell.setAttribute("aria-label", `${key}，${dayTasks.length} 个任务${daySummary ? "，有已确认总结" : ""}`);
    const number = document.createElement("span");
    number.className = "calendar-day-number";
    number.textContent = date.getDate();
    cell.append(number);
    if (daySummary) {
      const summaryMark = document.createElement("span");
      summaryMark.className = "calendar-summary-mark";
      summaryMark.textContent = "总结";
      summaryMark.title = "已确认日总结";
      cell.append(summaryMark);
    }
    const taskBox = document.createElement("span");
    taskBox.className = "calendar-day-tasks";
    for (const task of dayTasks.slice(0, 3)) {
      const pill = document.createElement("span");
      pill.className = `calendar-task-dot priority-${task.priority}${task.status === "done" ? " is-completed" : ""}`;
      pill.textContent = task.title;
      pill.title = task.title;
      taskBox.append(pill);
    }
    if (dayTasks.length > 3) {
      const more = document.createElement("span");
      more.className = "calendar-more";
      more.textContent = `还有 ${dayTasks.length - 3} 项`;
      taskBox.append(more);
    }
    cell.append(taskBox);
    cell.addEventListener("click", () => {
      state.calendarSelected = key;
      if (date.getMonth() !== month) {
        state.calendarCursor = new Date(date.getFullYear(), date.getMonth(), 1);
        loadCalendarSummaries();
      } else {
        renderCalendar();
      }
    });
    grid.append(cell);
  }
  renderCalendarAgenda();
}

function renderCalendarAgenda() {
  const selected = new Date(`${state.calendarSelected}T12:00:00`);
  $("#calendarSelectedLabel").textContent = new Intl.DateTimeFormat("zh-CN", { month: "long", day: "numeric", weekday: "short" }).format(selected);
  const tasks = state.tasks
    .filter(task => task.due_date && localDay(task.due_date) === state.calendarSelected)
    .sort((a, b) => String(a.due_date).localeCompare(String(b.due_date)));
  const summary = state.calendarSummaries.find(item => item.date === state.calendarSelected);
  const summaryRecord = $("#calendarSummaryRecord");
  summaryRecord.hidden = !summary;
  if (summary) {
    $("#calendarSummaryConfirmedAt").textContent = `确认于 ${formatDate(summary.confirmed_at)}`;
    const outline = $("#calendarSummaryOutline");
    outline.replaceChildren();
    for (const point of (summary.ai_outline || []).slice(0, 4)) {
      const item = document.createElement("li");
      item.textContent = point;
      outline.append(item);
    }
    outline.hidden = outline.childElementCount === 0;
    const details = summary.ai_details || summary.manual_notes || "这一天已确认总结记录。";
    $("#calendarSummaryDetails").textContent = details;
  }
  const list = $("#calendarAgendaList");
  list.replaceChildren();
  for (const task of tasks) {
    const item = document.createElement("button");
    item.type = "button";
    item.className = `calendar-agenda-item priority-${task.priority}${task.status === "done" ? " is-completed" : ""}`;
    const time = document.createElement("span");
    time.className = "calendar-agenda-time";
    time.textContent = new Intl.DateTimeFormat("zh-CN", { hour: "2-digit", minute: "2-digit" }).format(new Date(task.due_date));
    const details = document.createElement("span");
    details.className = "calendar-agenda-details";
    const title = document.createElement("strong");
    title.textContent = task.title;
    const meta = document.createElement("small");
    meta.textContent = `${priorityNames[task.priority]}优先级${task.subtask_progress?.total ? ` · 子任务 ${task.subtask_progress.completed}/${task.subtask_progress.total}` : ""}`;
    details.append(title, meta);
    item.append(time, details);
    item.addEventListener("click", () => openTaskModal(task));
    list.append(item);
  }
  list.hidden = tasks.length === 0;
  $("#calendarAgendaEmpty").hidden = tasks.length !== 0;
}

function moveCalendarMonth(offset) {
  state.calendarCursor = new Date(state.calendarCursor.getFullYear(), state.calendarCursor.getMonth() + offset, 1);
  loadCalendarSummaries();
}

function addCalendarTask() {
  openTaskModal();
  $("#taskDue").value = `${state.calendarSelected}T09:00`;
}

function openCalendarSummary() {
  $("#summaryDate").value = state.calendarSelected;
  showView("summary");
}

async function loadDailySummary() {
  const date = $("#summaryDate").value || localDay();
  $("#summaryDate").value = date;
  $("#summarySaveStatus").textContent = "读取中…";
  try {
    const summary = await api(`/api/daily-summary?date=${encodeURIComponent(date)}`);
    renderDailySummary(summary);
    $("#summarySaveStatus").textContent = summary.confirmed_at
      ? `${summary.has_unconfirmed_changes ? "有未确认修改 · " : ""}已确认 ${formatDate(summary.confirmed_at)}`
      : summary.updated_at ? `草稿保存于 ${formatDate(summary.updated_at)}` : "尚未保存";
  } catch (error) {
    toast(error.message, "error");
    $("#summarySaveStatus").textContent = "读取失败";
  }
}

function renderDailySummary(summary) {
  state.dailySummary = summary;
  const completedSubtasks = Array.isArray(summary.subtasks) ? summary.subtasks : [];
  const completedItems = [
    ...summary.tasks.map(task => ({ kind: "task", ...task })),
    ...completedSubtasks.map(subtask => ({ kind: "subtask", ...subtask })),
  ].sort((a, b) => Date.parse(b.completed_at || 0) - Date.parse(a.completed_at || 0));
  $("#summaryCount").textContent = summary.stats.completed_item_count ?? completedItems.length;
  $("#summaryCountHint").textContent = `${summary.tasks.length} 个任务 · ${completedSubtasks.length} 个子任务`;
  $("#summaryMinutes").textContent = summary.stats.estimated_minutes >= 60
    ? `${Math.floor(summary.stats.estimated_minutes / 60)} 小时 ${summary.stats.estimated_minutes % 60} 分`
    : `${summary.stats.estimated_minutes} 分钟`;
  $("#summaryHigh").textContent = summary.stats.high_priority_count;
  $("#summaryTaskLabel").textContent = `${completedItems.length} 项`;
  $("#summaryNotes").value = summary.manual_notes || "";
  const list = $("#summaryTaskList");
  list.replaceChildren();
  for (const task of completedItems) {
    const item = document.createElement("li");
    item.className = `summary-task-item${task.kind === "subtask" ? " is-subtask" : ""}`;
    const mark = document.createElement("span");
    mark.className = "summary-task-mark";
    mark.textContent = "✓";
    const content = document.createElement("div");
    const title = document.createElement("p");
    title.className = "summary-task-title";
    title.textContent = task.title;
    const meta = document.createElement("p");
    meta.className = "summary-task-meta";
    const priority = task.kind === "subtask" ? task.parent_priority : task.priority;
    const tags = task.kind === "subtask" ? task.parent_tags : task.tags;
    const parts = [task.kind === "subtask" ? `子任务 · 所属任务：${task.parent_task_title}` : "主任务"];
    if (priorityNames[priority]) parts.push(`${priorityNames[priority]}优先级`);
    if (task.kind === "task" && task.estimated_minutes) parts.push(`${task.estimated_minutes} 分钟`);
    if (tags?.length) parts.push(tags.map(tag => `#${tag}`).join(" "));
    meta.textContent = parts.filter(Boolean).join(" · ");
    content.append(title, meta);
    item.append(mark, content);
    list.append(item);
  }
  list.hidden = completedItems.length === 0;
  $("#summaryEmpty").hidden = completedItems.length !== 0;
  const ai = $("#aiSummary");
  ai.replaceChildren();
  const outline = Array.isArray(summary.ai_outline) ? summary.ai_outline : [];
  const details = summary.ai_details || "";
  if (outline.length || details) {
    const outlineSection = document.createElement("section");
    outlineSection.className = "summary-ai-section summary-outline-section";
    const outlineTitle = document.createElement("h3");
    outlineTitle.textContent = "今日大纲";
    const outlineList = document.createElement("ol");
    outlineList.className = "summary-outline-list";
    for (const point of outline) {
      const item = document.createElement("li");
      item.textContent = point;
      outlineList.append(item);
    }
    outlineSection.append(outlineTitle, outlineList);
    const detailsSection = document.createElement("section");
    detailsSection.className = "summary-ai-section summary-details-section";
    const detailsTitle = document.createElement("h3");
    detailsTitle.textContent = "详细内容";
    const detailsText = document.createElement("div");
    const detailSections = parseSummaryDetailSections(details);
    if (detailSections.length) {
      detailsText.className = "summary-detail-list";
      for (const section of detailSections) {
        const block = document.createElement("article");
        block.className = "summary-detail-block";
        const heading = document.createElement("h4");
        heading.textContent = section.heading;
        const content = document.createElement("p");
        content.textContent = section.content;
        block.append(heading, content);
        detailsText.append(block);
      }
    } else {
      detailsText.className = "summary-ai-text";
      detailsText.textContent = details;
    }
    detailsSection.append(detailsTitle, detailsText);
    ai.append(outlineSection, detailsSection);
  } else {
    const text = document.createElement("p");
    text.textContent = "完成任务或子任务后，可以让 DeepSeek 生成今日大纲和详细内容。";
    ai.append(text);
  }
  $("#confirmSummary").textContent = summary.confirmed_at ? "确认更新" : "确认并加入日历";
  $("#summaryConfirmHint").textContent = summary.confirmed_at
    ? summary.has_unconfirmed_changes
      ? "当前草稿尚未更新到日历，再次确认后会覆盖当天记录"
      : "已显示在日历；再次确认会覆盖当天记录"
    : "确认后会作为正式记录显示在日历中";
  updateSummaryGenerateAvailability();
}

function parseSummaryDetailSections(details) {
  const text = String(details || "").trim();
  if (!text.includes("【")) return [];
  const sections = [];
  const pattern = /【([^】]+)】\s*([\s\S]*?)(?=\n*【[^】]+】|$)/g;
  for (const match of text.matchAll(pattern)) {
    const heading = match[1].trim();
    const content = match[2].trim();
    if (heading && content) sections.push({ heading, content });
  }
  return sections;
}

function updateSummaryGenerateAvailability() {
  const summary = state.dailySummary;
  if (!summary) return;
  const selectedDate = $("#summaryDate").value;
  const hasTodayIssue = (summary.issues || []).some(issue => issue.summary_date === selectedDate && ["open", "investigating", "waiting"].includes(issue.status));
  const hasContent = summary.tasks.length > 0 || (summary.subtasks || []).length > 0 || Boolean($("#summaryNotes").value.trim()) || hasTodayIssue || Boolean(summary.ai_details);
  $("#generateSummary").disabled = !hasContent;
  $("#confirmSummary").disabled = !hasContent;
}

function isoWeekKey(value = new Date()) {
  const date = new Date(Date.UTC(value.getFullYear(), value.getMonth(), value.getDate()));
  const day = date.getUTCDay() || 7;
  date.setUTCDate(date.getUTCDate() + 4 - day);
  const yearStart = new Date(Date.UTC(date.getUTCFullYear(), 0, 1));
  const week = Math.ceil((((date - yearStart) / 86400000) + 1) / 7);
  return `${date.getUTCFullYear()}-W${String(week).padStart(2, "0")}`;
}

function currentPeriodKey() {
  return state.periodReportType === "week" ? $("#periodWeek").value : $("#periodMonth").value;
}

async function loadPeriodReport() {
  const key = currentPeriodKey();
  if (!key) return;
  $("#periodReportUpdated").textContent = "正在读取周期数据…";
  try {
    const report = await api(`/api/period-report?type=${encodeURIComponent(state.periodReportType)}&key=${encodeURIComponent(key)}`);
    renderPeriodReport(report);
  } catch (error) {
    toast(error.message, "error");
    $("#periodReportUpdated").textContent = "读取失败";
  }
}

function appendPeriodSourceGroup(root, title, entries) {
  if (!entries.length) return;
  const section = document.createElement("section"); section.className = "period-source-group";
  const heading = document.createElement("h3"); heading.textContent = `${title} · ${entries.length}`;
  const list = document.createElement("div"); list.className = "period-source-list";
  for (const entry of entries.slice(0, 14)) {
    const item = document.createElement("article");
    const name = document.createElement("strong"); name.textContent = entry.title;
    const meta = document.createElement("span"); meta.textContent = entry.meta || "";
    item.append(name, meta); list.append(item);
  }
  if (entries.length > 14) {
    const more = document.createElement("small"); more.textContent = `另有 ${entries.length - 14} 条已纳入报告生成`; list.append(more);
  }
  section.append(heading, list); root.append(section);
}

function renderStructuredReport(root, outline, details) {
  root.replaceChildren();
  if (!outline.length && !details) {
    const empty = document.createElement("p"); empty.textContent = "当前周期尚未生成报告。"; root.append(empty); return;
  }
  if (outline.length) {
    const section = document.createElement("section"); section.className = "summary-ai-section summary-outline-section";
    const title = document.createElement("h3"); title.textContent = "阶段大纲";
    const list = document.createElement("ol"); list.className = "summary-outline-list";
    for (const point of outline) { const item = document.createElement("li"); item.textContent = point; list.append(item); }
    section.append(title, list); root.append(section);
  }
  if (details) {
    const section = document.createElement("section"); section.className = "summary-ai-section summary-details-section";
    const title = document.createElement("h3"); title.textContent = "详细报告";
    const text = document.createElement("div"); text.className = "summary-ai-text"; text.textContent = details;
    section.append(title, text); root.append(section);
  }
}

function renderPeriodReport(report) {
  state.periodReport = report;
  $("#periodCompletedCount").textContent = report.stats.completed_items;
  $("#periodCompletedHint").textContent = `${report.stats.completed_tasks} 个任务 · ${report.stats.completed_subtasks} 个子任务`;
  $("#periodTime").textContent = humanMinutes(report.stats.total_seconds);
  $("#periodIssueCount").textContent = report.stats.issue_count;
  $("#periodIssueHint").textContent = `已解决或归档 ${report.stats.resolved_issues} 条`;
  $("#periodSummaryCount").textContent = report.stats.summary_count;
  $("#periodSourceTitle").textContent = report.type === "week" ? "本周数据来源" : "本月数据来源";
  $("#periodRange").textContent = `${report.label} · ${report.start_date} 至 ${report.end_date}`;
  $("#periodReportUpdated").textContent = report.updated_at
    ? `报告更新于 ${formatDate(report.updated_at)} · 再次生成将覆盖`
    : "生成后会自动保存，重复生成将覆盖旧版本";
  const root = $("#periodSourceGroups"); root.replaceChildren();
  const completionEntries = [
    ...report.tasks.map(task => ({ title: task.title, meta: [task.project?.name, task.solution ? "含解决过程" : "", task.period_actual_seconds ? humanMinutes(task.period_actual_seconds) : ""].filter(Boolean).join(" · ") })),
    ...report.subtasks.map(item => ({ title: item.title, meta: `子任务 · ${item.parent_task_title}${item.project_name ? ` · ${item.project_name}` : ""}` })),
  ];
  appendPeriodSourceGroup(root, "完成事项", completionEntries);
  appendPeriodSourceGroup(root, "已确认每日总结", report.summaries.map(item => ({ title: item.date, meta: item.outline?.[0] || item.manual_notes || "已确认总结" })));
  appendPeriodSourceGroup(root, "问题记录", report.issues.map(issue => ({ title: issue.content.split("\n")[0], meta: `${issueStatusNames[issue.status] || issue.status}${issue.solution ? " · 含解决方案" : ""}` })));
  appendPeriodSourceGroup(root, "时间投入", report.time_entries.map(item => ({ title: item.title, meta: `${humanMinutes(item.seconds)} · ${taskStatusNames[item.status] || item.status}` })));
  $("#periodSourceEmpty").hidden = root.children.length !== 0;
  renderStructuredReport($("#periodAiReport"), report.ai_outline || [], report.ai_details || "");
  $("#generatePeriodReport").disabled = root.children.length === 0;
}

async function generatePeriodReport() {
  const key = currentPeriodKey();
  if (!key) return toast("请选择报告周期", "error");
  const button = $("#generatePeriodReport"); button.disabled = true; button.innerHTML = '<span class="spinner"></span>生成中';
  try {
    const report = await api("/api/period-report", {
      method: "POST", body: JSON.stringify({ type: state.periodReportType, key, generate_ai: true }),
    });
    renderPeriodReport(report); toast(`${report.type === "week" ? "周报" : "月报"}已生成并保存`);
  } catch (error) { toast(error.message, "error"); }
  finally { button.disabled = false; button.textContent = "✦ 生成报告"; }
}

function setPeriodReportType(type) {
  state.periodReportType = type === "month" ? "month" : "week";
  $$('[data-report-type]').forEach(button => button.classList.toggle("is-active", button.dataset.reportType === state.periodReportType));
  $("#periodWeek").hidden = state.periodReportType !== "week";
  $("#periodMonth").hidden = state.periodReportType !== "month";
  loadPeriodReport();
}

async function loadIssues() {
  try {
    state.issues = await api("/api/daily-issues");
    const newDue = state.issues.filter(issue => issue.follow_up_due && !state.issueReminderNotified.has(issue.id));
    if (newDue.length) {
      toast(`有 ${newDue.length} 个问题已到跟进时间`, "success", "问题提醒");
      newDue.forEach(issue => state.issueReminderNotified.add(issue.id));
    }
    const existing = new Set(state.issues.map(issue => issue.id));
    for (const id of [...state.issueSelectedIds]) if (!existing.has(id)) state.issueSelectedIds.delete(id);
    renderDailyIssues();
  } catch (error) { toast(error.message, "error"); }
}

function visibleIssues() {
  const query = state.issueQuery.trim().toLocaleLowerCase();
  const activeStatuses = new Set(["open", "investigating", "waiting"]);
  return state.issues.filter(issue => {
    const matchesStatus = state.issueStatus === "all"
      || (state.issueStatus === "active" ? activeStatuses.has(issue.status) : issue.status === state.issueStatus);
    const matchesSeverity = !state.issueSeverity || issue.severity === state.issueSeverity;
    const matchesTag = !state.issueTag || issue.tags?.includes(state.issueTag);
    const matchesProject = !state.issueProject || issue.project_id === state.issueProject;
    const haystack = [issue.content, issue.solution, ...(issue.tags || []),
      ...(issue.updates || []).map(entry => entry.content), ...(issue.linked_tasks || []).map(task => task.title)]
      .join(" ").toLocaleLowerCase();
    return matchesStatus && matchesSeverity && matchesTag && matchesProject && (!query || haystack.includes(query));
  });
}

function renderIssueFilters() {
  const tags = [...new Set(state.issues.flatMap(issue => issue.tags || []))].sort((a, b) => a.localeCompare(b, "zh-CN"));
  const select = $("#issueTagFilter");
  const current = state.issueTag;
  select.replaceChildren(new Option("全部标签", ""), ...tags.map(tag => new Option(tag, tag)));
  select.value = tags.includes(current) ? current : "";
  if (current && !tags.includes(current)) state.issueTag = "";
  const data = $("#issueTagSuggestions");
  data.replaceChildren(...tags.map(tag => {
    const option = document.createElement("option");
    option.value = tag;
    return option;
  }));
}

function issueAgeText(issue) {
  if (issue.age_days <= 0) return "今天记录";
  return `已持续 ${issue.age_days} 天`;
}

function issueAverageResolutionText(seconds) {
  if (!seconds.length) return "—";
  const average = seconds.reduce((sum, value) => sum + value, 0) / seconds.length;
  const hours = Math.round(average / 3600);
  if (hours < 24) return `${Math.max(1, hours)} 小时`;
  return `${(average / 86400).toFixed(1)} 天`;
}

function renderDailyIssues() {
  renderIssueFilters();
  const issues = state.issues;
  const visible = visibleIssues();
  const list = $("#dailyIssueList");
  list.replaceChildren();
  const activeStatuses = new Set(["open", "investigating", "waiting"]);
  const openCount = issues.filter(issue => activeStatuses.has(issue.status)).length;
  const blockingCount = issues.filter(issue => issue.severity === "blocking" && activeStatuses.has(issue.status)).length;
  const weekAgo = Date.now() - 7 * 86400_000;
  const newRecently = issues.filter(issue => new Date(issue.created_at).getTime() >= weekAgo).length;
  const resolvedRecently = issues.filter(issue => ["resolved", "converted"].includes(issue.status)
    && new Date(issue.resolved_at || issue.updated_at).getTime() >= weekAgo).length;
  const resolutionSeconds = issues.map(issue => issue.resolution_seconds).filter(value => Number.isFinite(value));
  const tagCounts = new Map();
  for (const tag of issues.flatMap(issue => issue.tags || [])) tagCounts.set(tag, (tagCounts.get(tag) || 0) + 1);
  const topTag = [...tagCounts].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], "zh-CN"))[0]?.[0] || "—";
  $("#issueNavCount").textContent = openCount;
  $("#issueOpenCount").textContent = openCount;
  $("#issueBlockingCount").textContent = blockingCount;
  $("#issueNewCount").textContent = newRecently;
  $("#issueResolvedCount").textContent = resolvedRecently;
  $("#issueAverageTime").textContent = issueAverageResolutionText(resolutionSeconds);
  $("#issueTopTag").textContent = topTag === "—" ? topTag : `#${topTag}`;
  $("#issueCountLabel").textContent = `${visible.length} 条记录`;
  for (const issue of visible) {
    const item = document.createElement("article");
    const isClosed = ["resolved", "converted", "archived"].includes(issue.status);
    item.className = `daily-issue-item issue-severity-${issue.severity}${isClosed ? " is-converted" : ""}${!isClosed && issue.age_days >= 7 ? " is-aging" : ""}`;
    item.dataset.id = issue.id;
    if (state.issueBatchMode) {
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.className = "issue-select-checkbox";
      checkbox.checked = state.issueSelectedIds.has(issue.id);
      checkbox.setAttribute("aria-label", `选择问题：${issue.content}`);
      checkbox.addEventListener("change", () => {
        if (checkbox.checked) state.issueSelectedIds.add(issue.id);
        else state.issueSelectedIds.delete(issue.id);
        updateIssueBatchBar();
      });
      item.append(checkbox);
    }
    const body = document.createElement("div");
    body.className = "daily-issue-body";
    const badges = document.createElement("div");
    badges.className = "daily-issue-badges";
    const severity = document.createElement("span");
    severity.className = `issue-severity-badge severity-${issue.severity}`;
    severity.textContent = issueSeverityNames[issue.severity] || issue.severity;
    const status = document.createElement("span");
    status.className = `daily-issue-status status-${issue.status}`;
    status.textContent = issueStatusNames[issue.status] || issue.status;
    badges.append(severity, status);
    if (issue.follow_up_due) {
      const due = document.createElement("span");
      due.className = "issue-due-badge";
      due.textContent = "需要跟进";
      badges.append(due);
    }
    const content = document.createElement("p");
    content.className = "daily-issue-content";
    content.textContent = issue.content;
    content.title = "点击查看问题详情";
    content.addEventListener("click", () => openIssueDetail(issue));
    let solution = null;
    if (issue.solution) {
      solution = document.createElement("button");
      solution.type = "button";
      solution.className = "daily-issue-solution";
      const solutionLabel = document.createElement("strong");
      solutionLabel.textContent = "✓ 解决方案与结论";
      const solutionText = document.createElement("span");
      solutionText.textContent = issue.solution;
      solution.append(solutionLabel, solutionText);
      solution.addEventListener("click", () => openIssueDetail(issue));
    }
    const tags = document.createElement("div");
    tags.className = "daily-issue-tags";
    for (const tag of issue.tags || []) {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "tag-chip";
      chip.textContent = `#${tag}`;
      chip.addEventListener("click", () => {
        state.issueTag = tag;
        $("#issueTagFilter").value = tag;
        renderDailyIssues();
      });
      tags.append(chip);
    }
    if (issue.project) {
      const project = document.createElement("button");
      project.type = "button";
      project.className = "project-chip";
      project.style.setProperty("--project-color", issue.project.color);
      project.textContent = `◆ ${issue.project.name}`;
      project.addEventListener("click", () => {
        state.issueProject = issue.project_id;
        $("#issueProjectFilter").value = issue.project_id;
        renderDailyIssues();
      });
      tags.prepend(project);
    }
    const meta = document.createElement("div");
    meta.className = "daily-issue-meta";
    const date = document.createElement("span");
    date.textContent = `${issue.summary_date} · ${issueAgeText(issue)}`;
    meta.append(date);
    if (issue.follow_up_at) {
      const follow = document.createElement("span");
      follow.textContent = `跟进 ${formatDate(issue.follow_up_at)}`;
      meta.append(follow);
    }
    const resources = document.createElement("span");
    resources.textContent = `进展 ${issue.updates?.length || 0} · 附件 ${issue.attachments?.length || 0} · 关联 ${issue.linked_tasks?.length || 0}`;
    meta.append(resources);
    body.append(badges, content);
    if (solution) body.append(solution);
    body.append(tags, meta);
    const actions = document.createElement("div");
    actions.className = "daily-issue-actions";
    const details = document.createElement("button");
    details.type = "button";
    details.className = "btn btn-sm";
    details.textContent = "详情";
    details.addEventListener("click", () => openIssueDetail(issue));
    const primary = document.createElement("button");
    primary.type = "button";
    primary.className = `btn btn-sm${issue.is_converted ? "" : " btn-primary"}`;
    primary.textContent = issue.is_converted ? "查看任务" : "转为任务";
    primary.addEventListener("click", () => issue.is_converted ? openIssueTask(issue.converted_task_id) : convertDailyIssue(issue, primary));
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "btn btn-sm btn-danger";
    remove.textContent = "删除";
    remove.addEventListener("click", () => removeDailyIssue(issue));
    actions.append(details, primary, remove);
    item.append(body, actions);
    list.append(item);
  }
  list.hidden = visible.length === 0;
  $("#dailyIssueEmpty").hidden = visible.length !== 0;
  $("#dailyIssueEmpty").textContent = state.issueStatus === "active" ? "目前没有待处理问题。" : "当前筛选下没有问题记录。";
  updateIssueBatchBar();
}

async function createDailyIssue(event) {
  event.preventDefault();
  const button = event.submitter || $("#issueForm button[type='submit']");
  button.disabled = true;
  try {
    await api("/api/daily-issues", {
      method: "POST",
      body: JSON.stringify({
        date: $("#issueDate").value,
        content: $("#issueContent").value,
        severity: $("#issueSeverity").value,
        tags: $("#issueTags").value,
        project_id: $("#issueProject").value || null,
        follow_up_at: $("#issueFollowUp").value || null,
      }),
    });
    event.target.reset();
    $("#issueDate").value = localDay();
    state.issueStatus = "active";
    $("#issueStatusFilter").value = "active";
    await loadIssues();
    toast("问题已记录，不会自动生成任务");
  } catch (error) { toast(error.message, "error"); }
  finally { button.disabled = false; }
}

async function convertDailyIssue(issue, button) {
  button.disabled = true;
  button.textContent = "转换中…";
  try {
    const result = await api(`/api/daily-issues/${encodeURIComponent(issue.id)}/convert`, { method: "POST" });
    replaceTask(result.task);
    renderTasks();
    await loadIssues();
    locateCreatedTask(result.task);
    toast("问题已转为待办任务");
  } catch (error) { toast(error.message, "error"); button.disabled = false; button.textContent = "转为任务"; }
}

function replaceIssue(issue) {
  const index = state.issues.findIndex(item => item.id === issue.id);
  if (index >= 0) state.issues[index] = issue;
  else state.issues.unshift(issue);
}

async function saveIssuePatch(issueId, payload, message = "问题已更新") {
  const updated = await api(`/api/daily-issues/${encodeURIComponent(issueId)}`, {
    method: "PATCH", body: JSON.stringify(payload),
  });
  replaceIssue(updated);
  renderDailyIssues();
  if (state.issueDetailId === issueId) renderIssueDetail(updated);
  if (message) toast(message);
  return updated;
}

function currentIssueDetail() {
  return state.issues.find(issue => issue.id === state.issueDetailId) || null;
}

function openIssueDetail(issue) {
  state.issueDetailId = issue.id;
  renderIssueDetail(issue);
  $("#issueDetailModal").hidden = false;
  document.body.style.overflow = "hidden";
}

function closeIssueDetail() {
  $("#issueDetailModal").hidden = true;
  state.issueDetailId = null;
  document.body.style.overflow = "";
}

function renderIssueDetail(issue) {
  $("#issueDetailTitle").textContent = issue.content.split("\n")[0].slice(0, 80);
  $("#issueDetailMeta").textContent = `${issue.summary_date} · ${issueAgeText(issue)} · ${issueStatusNames[issue.status]}`;
  $("#issueDetailContent").value = issue.content;
  $("#issueDetailStatus").value = issue.status;
  $("#issueDetailStatus").disabled = issue.status === "converted";
  $("#issueDetailSeverity").value = issue.severity;
  $("#issueDetailTags").value = (issue.tags || []).join(", ");
  $("#issueDetailProject").value = issue.project_id || "";
  $("#issueDetailFollowUp").value = toDatetimeLocal(issue.follow_up_at);
  $("#issueSolution").value = issue.solution || "";
  $("#issueDetailConvert").hidden = issue.is_converted;
  $("#issueDetailSaveStatus").textContent = issue.follow_up_due ? "跟进时间已到" : "";
  renderIssueTimeline(issue);
  renderIssueAttachments(issue);
  renderIssueTaskLinks(issue);
  renderIssueAiAnalysis(issue.ai_analysis);
}

async function saveIssueDetailsAndClose() {
  const issue = currentIssueDetail();
  if (!issue) return;
  const button = $("#issueDetailDone");
  button.disabled = true;
  button.textContent = "保存中…";
  try {
    const payload = {
      content: $("#issueDetailContent").value,
      severity: $("#issueDetailSeverity").value,
      tags: $("#issueDetailTags").value,
      project_id: $("#issueDetailProject").value || null,
      follow_up_at: $("#issueDetailFollowUp").value || null,
      solution: $("#issueSolution").value,
    };
    if (issue.status !== "converted") payload.status = $("#issueDetailStatus").value;
    await saveIssuePatch(issue.id, payload, "问题修改已保存");
    closeIssueDetail();
  } catch (error) { toast(error.message, "error"); }
  finally {
    button.disabled = false;
    button.textContent = "保存并完成";
  }
}

function renderIssueTimeline(issue) {
  const list = $("#issueTimeline");
  list.replaceChildren();
  for (const entry of issue.updates || []) {
    const item = document.createElement("div");
    item.className = "issue-timeline-item";
    const dot = document.createElement("i");
    const body = document.createElement("div");
    const time = document.createElement("time");
    time.textContent = formatDate(entry.created_at);
    const content = document.createElement("p");
    content.textContent = entry.content;
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "icon-btn icon-btn-sm btn-danger";
    remove.textContent = "×";
    remove.title = "删除进展";
    remove.addEventListener("click", () => removeIssueProgress(entry));
    body.append(time, content);
    item.append(dot, body, remove);
    list.append(item);
  }
  $("#issueTimelineEmpty").hidden = (issue.updates || []).length !== 0;
}

async function addIssueProgress(event) {
  event.preventDefault();
  const issue = currentIssueDetail();
  if (!issue) return;
  try {
    const updated = await api(`/api/daily-issues/${encodeURIComponent(issue.id)}/updates`, {
      method: "POST", body: JSON.stringify({ content: $("#issueProgressContent").value }),
    });
    $("#issueProgressContent").value = "";
    replaceIssue(updated); renderDailyIssues(); renderIssueDetail(updated);
  } catch (error) { toast(error.message, "error"); }
}

async function removeIssueProgress(entry) {
  if (!confirm("删除这条处理进展吗？")) return;
  try {
    const updated = await api(`/api/daily-issue-updates/${encodeURIComponent(entry.id)}`, { method: "DELETE" });
    replaceIssue(updated); renderDailyIssues(); renderIssueDetail(updated);
  } catch (error) { toast(error.message, "error"); }
}

function renderIssueAttachments(issue) {
  const list = $("#issueAttachmentList");
  list.replaceChildren();
  for (const attachment of issue.attachments || []) {
    const item = document.createElement("div");
    item.className = "attachment-item";
    let icon;
    const imageAttachment = isImageAttachment(attachment);
    const attachmentUrl = attachment.kind === "link" ? attachment.url : `/api/daily-issue-attachments/${encodeURIComponent(attachment.id)}/content`;
    if (imageAttachment) {
      icon = document.createElement("img");
      icon.className = "attachment-thumbnail";
      icon.src = attachmentUrl;
      icon.alt = "";
      bindImagePreviewTrigger(icon, attachmentUrl, attachment.name);
    } else {
      icon = document.createElement("span"); icon.className = "attachment-icon"; icon.textContent = attachment.kind === "link" ? "↗" : "▤";
    }
    const details = document.createElement("div"); details.className = "attachment-details";
    const name = document.createElement("span"); name.className = "attachment-name"; name.textContent = attachment.name;
    if (imageAttachment) bindImagePreviewTrigger(name, attachmentUrl, attachment.name);
    const meta = document.createElement("span"); meta.className = "attachment-meta";
    meta.textContent = attachment.kind === "link" ? attachment.url : `${formatFileSize(attachment.size)} · ${attachment.mime_type || "文件"}`;
    details.append(name, meta);
    const actions = document.createElement("div"); actions.className = "attachment-actions";
    actions.append(
      actionButton(attachment.kind === "link" ? "打开链接" : imageAttachment ? "预览图片" : "查看文件", imageAttachment ? "▣" : "↗", () => {
        if (imageAttachment) openImagePreview(attachmentUrl, attachment.name);
        else window.open(attachmentUrl, "_blank", "noopener,noreferrer");
      }),
      actionButton("删除", "×", () => removeIssueAttachment(attachment)),
    );
    item.append(icon, details, actions); list.append(item);
  }
  $("#issueAttachmentEmpty").hidden = (issue.attachments || []).length !== 0;
}

async function uploadIssueFiles(files) {
  const issue = currentIssueDetail();
  if (!issue || !files.length) return;
  let updated = issue;
  $("#issueDetailSaveStatus").textContent = "上传附件中…";
  try {
    for (const file of files) {
      if (file.size > 8_000_000) throw new Error(`“${file.name}”超过 8MB`);
      updated = await api(`/api/daily-issues/${encodeURIComponent(issue.id)}/attachments`, {
        method: "POST", body: JSON.stringify({ kind: "file", name: file.name,
          mime_type: file.type || "application/octet-stream", data_base64: await fileAsBase64(file) }),
      });
    }
    replaceIssue(updated); renderDailyIssues(); renderIssueDetail(updated);
    $("#issueDetailSaveStatus").textContent = `已添加 ${files.length} 个文件`;
  } catch (error) { toast(error.message, "error"); }
  finally { $("#issueFiles").value = ""; }
}

async function pasteIssueImages(event) {
  if ($("#issueDetailModal").hidden) return;
  const files = clipboardImageFiles(event);
  if (!files.length) return;
  event.preventDefault();
  await uploadIssueFiles(files);
  toast(`已粘贴 ${files.length} 张图片`);
}

async function addIssueAttachmentLink(event) {
  event.preventDefault();
  const issue = currentIssueDetail();
  if (!issue) return;
  try {
    const updated = await api(`/api/daily-issues/${encodeURIComponent(issue.id)}/attachments`, {
      method: "POST", body: JSON.stringify({ kind: "link", name: $("#issueLinkName").value, url: $("#issueLinkUrl").value }),
    });
    event.target.reset(); replaceIssue(updated); renderDailyIssues(); renderIssueDetail(updated);
  } catch (error) { toast(error.message, "error"); }
}

async function removeIssueAttachment(attachment) {
  if (!confirm(`删除附件“${attachment.name}”吗？`)) return;
  try {
    const updated = await api(`/api/daily-issue-attachments/${encodeURIComponent(attachment.id)}`, { method: "DELETE" });
    replaceIssue(updated); renderDailyIssues(); renderIssueDetail(updated);
  } catch (error) { toast(error.message, "error"); }
}

function renderIssueTaskLinks(issue) {
  const linkedIds = new Set((issue.linked_tasks || []).map(task => task.task_id));
  const select = $("#issueTaskLinkSelect");
  select.replaceChildren(new Option("选择现有任务", ""), ...state.tasks.filter(task => !linkedIds.has(task.id)).map(task => new Option(task.title, task.id)));
  const list = $("#issueLinkedTasks"); list.replaceChildren();
  for (const task of issue.linked_tasks || []) {
    const chip = document.createElement("div"); chip.className = "issue-linked-task";
    const open = document.createElement("button"); open.type = "button"; open.textContent = `${task.title} · ${task.status}`;
    open.addEventListener("click", () => openIssueTask(task.task_id));
    const remove = document.createElement("button"); remove.type = "button"; remove.className = "icon-btn icon-btn-sm"; remove.textContent = "×";
    remove.addEventListener("click", () => unlinkIssueTask(task.task_id));
    chip.append(open, remove); list.append(chip);
  }
  $("#issueLinkedTasksEmpty").hidden = (issue.linked_tasks || []).length !== 0;
}

async function addIssueTaskLink(event) {
  event.preventDefault();
  const issue = currentIssueDetail();
  if (!issue) return;
  try {
    const updated = await api(`/api/daily-issues/${encodeURIComponent(issue.id)}/links`, {
      method: "POST", body: JSON.stringify({ task_id: $("#issueTaskLinkSelect").value }),
    });
    replaceIssue(updated); renderDailyIssues(); renderIssueDetail(updated);
  } catch (error) { toast(error.message, "error"); }
}

async function unlinkIssueTask(taskId) {
  const issue = currentIssueDetail();
  if (!issue) return;
  try {
    const updated = await api(`/api/daily-issues/${encodeURIComponent(issue.id)}/links/${encodeURIComponent(taskId)}`, { method: "DELETE" });
    replaceIssue(updated); renderDailyIssues(); renderIssueDetail(updated);
  } catch (error) { toast(error.message, "error"); }
}

function renderIssueAiAnalysis(analysis) {
  const root = $("#issueAiResult"); root.replaceChildren();
  if (!analysis) { const p = document.createElement("p"); p.textContent = "尚未生成分析。"; root.append(p); return; }
  const sections = [["分析摘要", analysis.summary ? [analysis.summary] : []], ["可能原因", analysis.possible_causes || []],
    ["处理方向", analysis.suggestions || []], ["待补充信息", analysis.missing_info || []]];
  for (const [title, entries] of sections) {
    if (!entries.length) continue;
    const section = document.createElement("section"); const h = document.createElement("h4"); h.textContent = title;
    const ul = document.createElement("ul"); for (const entry of entries) { const li = document.createElement("li"); li.textContent = entry; ul.append(li); }
    section.append(h, ul); root.append(section);
  }
}

async function analyzeIssue() {
  const issue = currentIssueDetail(); if (!issue) return;
  const button = $("#analyzeIssue"); button.disabled = true; button.innerHTML = '<span class="spinner"></span>分析中';
  try {
    const updated = await api(`/api/daily-issues/${encodeURIComponent(issue.id)}/analyze`, { method: "POST", body: "{}" });
    replaceIssue(updated); renderDailyIssues(); renderIssueDetail(updated); toast("问题分析已生成");
  } catch (error) { toast(error.message, "error"); }
  finally { button.disabled = false; button.textContent = "重新分析"; }
}

function setIssueBatchMode(enabled) {
  state.issueBatchMode = enabled;
  if (!enabled) state.issueSelectedIds.clear();
  $("#issueBatchBar").hidden = !enabled;
  $("#issueBatchMode").classList.toggle("is-active", enabled);
  renderDailyIssues();
}

function updateIssueBatchBar() {
  $("#issueBatchCount").textContent = `已选择 ${state.issueSelectedIds.size} 项`;
}

async function runIssueBatch(action) {
  const ids = [...state.issueSelectedIds];
  if (!ids.length) return toast("请先选择问题记录", "error");
  if (action === "delete" && !confirm(`将选中的 ${ids.length} 条问题记录移到回收站吗？`)) return;
  try {
    const result = await api("/api/daily-issues/batch", { method: "POST", body: JSON.stringify({
      ids, action, changes: { status: $("#issueBatchStatus").value, severity: $("#issueBatchSeverity").value,
        add_tag: $("#issueBatchTag").value.trim() },
    }) });
    state.issueSelectedIds.clear();
    if (result.tasks?.length) {
      await loadTasks();
      locateCreatedTask(result.tasks[0]);
    }
    await Promise.all([loadIssues(), action === "delete" ? loadRecycleBin() : Promise.resolve()]);
    toast(action === "convert" ? `已转换 ${result.converted} 条问题` : action === "delete" ? `已将 ${result.deleted} 条记录移到回收站` : `已更新 ${result.updated} 条记录`);
  } catch (error) { toast(error.message, "error"); }
}

function openIssueTask(taskId) {
  const task = state.tasks.find(item => item.id === taskId);
  if (!task) return toast("对应任务可能已删除，可重新将问题转为任务", "error");
  showView("tasks");
  openTaskModal(task);
}

async function removeDailyIssue(issue) {
  const taskHint = issue.is_converted ? "\n\n已经生成的待办任务会保留。" : "";
  if (!confirm(`将这条问题记录移到回收站吗？\n\n${issue.content}${taskHint}`)) return;
  try {
    await api(`/api/daily-issues/${encodeURIComponent(issue.id)}`, { method: "DELETE" });
    await Promise.all([loadIssues(), loadRecycleBin()]);
    toast("问题记录已移到回收站");
  } catch (error) { toast(error.message, "error"); }
}

async function saveDailySummary(generateAi = false, confirmSummary = false) {
  const button = generateAi ? $("#generateSummary") : confirmSummary ? $("#confirmSummary") : null;
  if (generateAi) {
    button.disabled = true;
    button.innerHTML = '<span class="spinner"></span>总结中';
  } else if (confirmSummary) {
    button.disabled = true;
    button.innerHTML = '<span class="spinner"></span>确认中';
  }
  $("#summarySaveStatus").textContent = generateAi ? "DeepSeek 正在复盘…" : confirmSummary ? "正在确认并更新…" : "正在保存草稿…";
  try {
    const summary = await api("/api/daily-summary", {
      method: "POST",
      body: JSON.stringify({
        date: $("#summaryDate").value,
        manual_notes: $("#summaryNotes").value,
        generate_ai: generateAi,
        confirm: confirmSummary,
      }),
    });
    renderDailySummary(summary);
    $("#summarySaveStatus").textContent = summary.confirmed_at
      ? `${summary.has_unconfirmed_changes ? "有未确认修改 · " : ""}已确认 ${formatDate(summary.confirmed_at)}`
      : `草稿保存于 ${formatDate(summary.updated_at)}`;
    toast(generateAi ? "每日总结已生成，请确认后加入日历" : confirmSummary ? "每日总结已确认并更新到日历" : "总结草稿已保存");
    if (summary.date.slice(0, 7) === calendarMonthKey()) await loadCalendarSummaries();
  } catch (error) {
    toast(error.message, "error");
    $("#summarySaveStatus").textContent = "保存失败";
  } finally {
    if (generateAi) {
      button.disabled = false;
      button.textContent = "重新生成";
    } else if (confirmSummary) {
      button.disabled = false;
      button.textContent = state.dailySummary?.confirmed_at ? "确认更新" : "确认并加入日历";
    }
  }
}

async function loadSettings() {
  try {
    const settings = await api("/api/settings");
    $("#baseUrl").value = settings.base_url || "https://api.deepseek.com";
    $("#model").value = settings.model || "deepseek-v4-flash";
    $("#keyHint").textContent = settings.api_key_configured ? `已配置 ${settings.api_key_hint}` : "尚未配置";
  } catch (error) { toast(error.message, "error"); }
}

async function saveSettings(event) {
  event.preventDefault();
  const payload = { base_url: $("#baseUrl").value.trim(), model: $("#model").value };
  if ($("#apiKey").value.trim()) payload.api_key = $("#apiKey").value.trim();
  try {
    const settings = await api("/api/settings", { method: "POST", body: JSON.stringify(payload) });
    $("#apiKey").value = "";
    $("#keyHint").textContent = settings.api_key_configured ? `已配置 ${settings.api_key_hint}` : "尚未配置";
    toast("DeepSeek 配置已保存");
  } catch (error) { toast(error.message, "error"); }
}

function bindEvents() {
  $("#todayLabel").textContent = new Intl.DateTimeFormat("zh-CN", { dateStyle: "full" }).format(new Date());
  $("#quickForm").addEventListener("submit", async event => {
    event.preventDefault();
    const text = $("#quickTitle").value.trim();
    if (text) await smartCreateTask(text);
  });
  $("#quickManualButton").addEventListener("click", manualQuickAdd);
  $("#quickTagSelect").addEventListener("change", event => {
    const tag = event.target.value;
    if (tag) state.quickSelectedTags.add(tag);
    renderQuickTagOptions();
  });
  $("#quickTags").addEventListener("keydown", event => {
    if (event.key === "Enter") { event.preventDefault(); manualQuickAdd(); }
  });
  $("#taskForm").addEventListener("submit", async event => {
    event.preventDefault();
    const desiredStatus = $("#taskStatus").value;
    const editingTask = state.tasks.find(task => task.id === state.editingId);
    const payload = {
      title: $("#taskTitle").value.trim(), description: $("#taskDescription").value.trim(),
      solution: $("#taskSolution").value.trim(),
      status: desiredStatus === "current" && !editingTask?.active_timer ? "doing" : desiredStatus,
      priority: $("#taskPriority").value, due_date: $("#taskDue").value ? new Date($("#taskDue").value).toISOString() : null,
      estimated_minutes: $("#taskMinutes").value ? Number($("#taskMinutes").value) : null,
      project_id: $("#taskProject").value || null,
      tags: [...new Set([
        ...state.modalSelectedTags,
        ...$("#taskTags").value.split(/[,，]/).map(x => x.trim().replace(/^#/, "")).filter(Boolean),
      ])],
    };
    let saved = state.editingId ? await updateTask(state.editingId, payload) : await createTask(payload);
    if (saved && (desiredStatus === "current" || (saved.active_timer && desiredStatus !== "current"))) {
      saved = await setTaskStatus(saved, desiredStatus);
    }
    if (saved) {
      const wasEditing = Boolean(state.editingId);
      if (wasEditing) toast("任务已更新");
      closeTaskModal();
      if (!wasEditing) locateCreatedTask(saved);
    }
  });
  $$("[data-close]").forEach(button => button.addEventListener("click", closeTaskModal));
  $("#taskModal").addEventListener("click", event => { if (event.target === $("#taskModal")) closeTaskModal(); });
  $("#subtaskEditForm").addEventListener("submit", saveSubtaskEdit);
  $$('[data-close-subtask-edit]').forEach(button => button.addEventListener("click", closeSubtaskModal));
  $("#subtaskEditModal").addEventListener("click", event => {
    if (event.target === $("#subtaskEditModal")) closeSubtaskModal();
  });
  $$('[data-close-resources]').forEach(button => button.addEventListener("click", closeResourceModal));
  $("#resourceModal").addEventListener("click", event => { if (event.target === $("#resourceModal")) closeResourceModal(); });
  $$('[data-close-image-preview]').forEach(button => button.addEventListener("click", closeImagePreview));
  $("#imagePreviewModal").addEventListener("click", event => { if (event.target === $("#imagePreviewModal")) closeImagePreview(); });
  $("#imagePreviewZoom").addEventListener("click", toggleImagePreviewZoom);
  $("#imagePreviewImage").addEventListener("dblclick", toggleImagePreviewZoom);
  $("#saveTaskNotes").addEventListener("click", saveResourceNotes);
  $("#refreshTaskActivities").addEventListener("click", loadTaskActivities);
  $("#resourceFiles").addEventListener("change", event => uploadResourceFiles([...event.target.files]));
  $("#imagePasteZone").addEventListener("click", event => event.currentTarget.focus());
  $("#resourceModal").addEventListener("paste", pasteResourceImages);
  $("#linkAddForm").addEventListener("submit", addResourceLink);
  for (const button of [$("#newTaskTop"), $("#emptyAdd")]) button.addEventListener("click", () => openTaskModal());
  $("#openAgents").addEventListener("click", () => showView("agents"));
  $("#listViewButton").addEventListener("click", () => setTaskLayout("list"));
  $("#boardViewButton").addEventListener("click", () => setTaskLayout("board"));
  $("#batchModeButton").addEventListener("click", () => setBatchMode(!state.batchMode));
  $("#batchSelectVisible").addEventListener("click", () => {
    const ids = [...document.querySelectorAll("#taskList .task-item, #kanbanBoard .task-item")].map(item => item.dataset.id);
    const allSelected = ids.length > 0 && ids.every(id => state.selectedIds.has(id));
    for (const id of ids) {
      if (allSelected) state.selectedIds.delete(id);
      else state.selectedIds.add(id);
    }
    renderTasks();
  });
  $("#batchApply").addEventListener("click", applyBatchChanges);
  $("#batchDelete").addEventListener("click", deleteSelectedTasks);
  $$(".filter-chip").forEach(button => button.addEventListener("click", () => {
    state.status = button.dataset.status;
    $$(".filter-chip").forEach(x => x.classList.toggle("is-active", x === button));
    renderTasks();
  }));
  $("#priorityFilter").addEventListener("change", event => { state.priority = event.target.value; renderTasks(); });
  $("#tagFilter").addEventListener("change", event => { state.tag = event.target.value; renderTasks(); });
  $("#projectFilter").addEventListener("change", event => { state.project = event.target.value; renderTasks(); });
  $("#searchInput").addEventListener("input", event => { state.query = event.target.value; renderTasks(); });
  $("#historySearch").addEventListener("input", event => { state.historyQuery = event.target.value; renderCompletionHistory(); });
  $("#historyTagFilter").addEventListener("change", event => { state.historyTag = event.target.value; renderCompletionHistory(); });
  $("#historyProjectFilter").addEventListener("change", event => { state.historyProject = event.target.value; renderCompletionHistory(); });
  $("#newKnowledgeArticle").addEventListener("click", newKnowledgeArticle);
  $("#knowledgeWelcomeCreate").addEventListener("click", newKnowledgeArticle);
  $("#knowledgeForm").addEventListener("submit", saveKnowledgeArticle);
  $("#knowledgeSearch").addEventListener("input", event => {
    state.knowledgeQuery = event.target.value;
    renderKnowledgeList();
  });
  $("#clearKnowledgeTags").addEventListener("click", () => {
    state.knowledgeTags.clear();
    renderKnowledgeTagFilter();
    renderKnowledgeList();
  });
  for (const input of [$("#knowledgeTitle"), $("#knowledgeCategory"), $("#knowledgeTags"), $("#knowledgeContent")]) {
    input.addEventListener("input", () => updateKnowledgePreview(true));
  }
  $("#copyKnowledgeReader").addEventListener("click", copyKnowledgeArticle);
  $("#editKnowledgeArticle").addEventListener("click", editKnowledgeArticle);
  $("#cancelKnowledgeEdit").addEventListener("click", cancelKnowledgeEdit);
  $("#deleteKnowledgeArticle").addEventListener("click", deleteKnowledgeArticle);
  $$(".nav-item[data-view]").forEach(button => button.addEventListener("click", () => showView(button.dataset.view)));
  $$(".nav-item[data-filter]").forEach(button => button.addEventListener("click", () => {
    if (!showView("tasks")) return;
    state.status = button.dataset.filter;
    $$(".filter-chip").forEach(x => x.classList.toggle("is-active", x.dataset.status === state.status)); renderTasks();
  }));
  $("#menuButton").addEventListener("click", () => $("#appShell").classList.add("is-sidebar-open"));
  $("#scrim").addEventListener("click", () => $("#appShell").classList.remove("is-sidebar-open"));
  $("#agentForm").addEventListener("submit", planObjective);
  $("#settingsForm").addEventListener("submit", saveSettings);
  $("#projectForm").addEventListener("submit", saveProject);
  $("#cancelProjectEdit").addEventListener("click", resetProjectForm);
  $("#projectAutoAssignEnabled").addEventListener("change", updateProjectAutoSettingsState);
  $("#projectAutoTagSelect").addEventListener("change", event => addProjectAutoTag(event.target.value));
  $("#addProjectAutoTag").addEventListener("click", () => addProjectAutoTag($("#projectAutoTagInput").value));
  $("#projectAutoTagInput").addEventListener("keydown", event => {
    if (event.key === "Enter") { event.preventDefault(); addProjectAutoTag(event.currentTarget.value); }
  });
  $("#refreshDashboard").addEventListener("click", loadDashboard);
  $("#recycleFilter").addEventListener("change", event => { state.recycleFilter = event.target.value; renderRecycleBin(); });
  $("#emptyRecycleBin").addEventListener("click", emptyRecycleBin);
  $$('[data-close-project-tasks]').forEach(button => button.addEventListener("click", closeProjectTaskPicker));
  $("#projectTaskModal").addEventListener("click", event => { if (event.target === $("#projectTaskModal")) closeProjectTaskPicker(); });
  $("#projectTaskSearch").addEventListener("input", renderProjectTaskPicker);
  $("#projectTaskTag").addEventListener("change", renderProjectTaskPicker);
  $("#selectProjectTagTasks").addEventListener("click", selectVisibleProjectTasks);
  $("#clearProjectTaskSelection").addEventListener("click", () => { state.projectTaskSelectedIds.clear(); renderProjectTaskPicker(); });
  $("#assignProjectTasks").addEventListener("click", assignSelectedTasksToProject);
  $("#exportBackup").addEventListener("click", exportBackup);
  $$('[data-export-format]').forEach(button => button.addEventListener("click", () => downloadReport(button.dataset.exportFormat, button)));
  $("#importBackup").addEventListener("click", () => $("#backupFile").click());
  $("#backupFile").addEventListener("change", event => restoreBackupFile(event.target.files?.[0]));
  $("#manageTags").addEventListener("click", openTagManager);
  $("#openCommandPalette").addEventListener("click", openCommandPalette);
  $("#commandPaletteModal").addEventListener("click", event => { if (event.target === $("#commandPaletteModal")) closeCommandPalette(); });
  $("#commandSearch").addEventListener("input", () => { state.commandIndex = 0; renderCommandPalette(); });
  $("#commandSearch").addEventListener("keydown", event => {
    if (event.key === "ArrowDown") { event.preventDefault(); state.commandIndex = Math.max(0, Math.min(state.commandResults.length - 1, state.commandIndex + 1)); renderCommandPalette(); }
    if (event.key === "ArrowUp") { event.preventDefault(); state.commandIndex = Math.max(0, state.commandIndex - 1); renderCommandPalette(); }
    if (event.key === "Enter") { event.preventDefault(); runCommand(); }
  });
  $$('[data-close-tags]').forEach(button => button.addEventListener("click", closeTagManager));
  $("#tagManagerModal").addEventListener("click", event => { if (event.target === $("#tagManagerModal")) closeTagManager(); });
  $("#summaryDate").value = localDay();
  $("#summaryDate").addEventListener("change", loadDailySummary);
  $("#summaryForm").addEventListener("submit", event => { event.preventDefault(); saveDailySummary(false); });
  $("#confirmSummary").addEventListener("click", () => saveDailySummary(false, true));
  $("#summaryNotes").addEventListener("input", updateSummaryGenerateAvailability);
  $("#issueForm").addEventListener("submit", createDailyIssue);
  $("#issueSearch").addEventListener("input", event => { state.issueQuery = event.target.value; renderDailyIssues(); });
  $("#issueStatusFilter").addEventListener("change", event => { state.issueStatus = event.target.value; renderDailyIssues(); });
  $("#issueSeverityFilter").addEventListener("change", event => { state.issueSeverity = event.target.value; renderDailyIssues(); });
  $("#issueTagFilter").addEventListener("change", event => { state.issueTag = event.target.value; renderDailyIssues(); });
  $("#issueProjectFilter").addEventListener("change", event => { state.issueProject = event.target.value; renderDailyIssues(); });
  $("#issueBatchMode").addEventListener("click", () => setIssueBatchMode(!state.issueBatchMode));
  $("#issueBatchApply").addEventListener("click", () => runIssueBatch("update"));
  $("#issueBatchConvert").addEventListener("click", () => runIssueBatch("convert"));
  $("#issueBatchDelete").addEventListener("click", () => runIssueBatch("delete"));
  $$('[data-close-issue-detail]').forEach(button => button.addEventListener("click", closeIssueDetail));
  $("#issueDetailModal").addEventListener("click", event => { if (event.target === $("#issueDetailModal")) closeIssueDetail(); });
  $("#issueDetailDone").addEventListener("click", saveIssueDetailsAndClose);
  $("#issueProgressForm").addEventListener("submit", addIssueProgress);
  $("#issueFiles").addEventListener("change", event => uploadIssueFiles([...event.target.files]));
  $("#issueImagePasteZone").addEventListener("click", event => event.currentTarget.focus());
  $("#issueDetailModal").addEventListener("paste", pasteIssueImages);
  $("#issueLinkForm").addEventListener("submit", addIssueAttachmentLink);
  $("#issueTaskLinkForm").addEventListener("submit", addIssueTaskLink);
  $("#analyzeIssue").addEventListener("click", analyzeIssue);
  $("#issueDetailConvert").addEventListener("click", async event => {
    const issue = currentIssueDetail();
    if (!issue) return;
    await convertDailyIssue(issue, event.currentTarget);
    closeIssueDetail();
  });
  $("#generateSummary").addEventListener("click", () => saveDailySummary(true));
  $$('[data-report-type]').forEach(button => button.addEventListener("click", () => setPeriodReportType(button.dataset.reportType)));
  $("#periodWeek").addEventListener("change", loadPeriodReport);
  $("#periodMonth").addEventListener("change", loadPeriodReport);
  $("#generatePeriodReport").addEventListener("click", generatePeriodReport);
  $("#calendarPrev").addEventListener("click", () => moveCalendarMonth(-1));
  $("#calendarNext").addEventListener("click", () => moveCalendarMonth(1));
  $("#calendarToday").addEventListener("click", () => {
    const now = new Date();
    state.calendarCursor = new Date(now.getFullYear(), now.getMonth(), 1);
    state.calendarSelected = localDay(now);
    loadCalendarSummaries();
  });
  $("#calendarAddTask").addEventListener("click", addCalendarTask);
  $("#calendarOpenSummary").addEventListener("click", openCalendarSummary);
  $("#activeTimerBar").addEventListener("click", () => {
    const activeTasks = state.tasks.filter(item => item.active_timer);
    if (activeTasks.length === 1) return toggleTaskTimer(activeTasks[0]);
    if (activeTasks.length > 1) {
      showView("tasks");
      state.status = "current";
      $$(".filter-chip").forEach(item => item.classList.toggle("is-active", item.dataset.status === state.status));
      renderTasks();
    }
  });
  $("#timerGroupButton").addEventListener("click", toggleAllTimers);
  document.addEventListener("keydown", event => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLocaleLowerCase() === "k") { event.preventDefault(); openCommandPalette(); return; }
    if (event.key === "Escape" && !$("#imagePreviewModal").hidden) { closeImagePreview(); return; }
    if (event.key === "Escape" && !$("#commandPaletteModal").hidden) { closeCommandPalette(); return; }
    if (event.key === "Escape" && !$("#projectTaskModal").hidden) { closeProjectTaskPicker(); return; }
    if (event.key === "Escape" && !$("#subtaskEditModal").hidden) { closeSubtaskModal(); return; }
    if (event.key === "Escape" && !$("#taskModal").hidden) closeTaskModal();
    if (event.key === "Escape" && !$("#tagManagerModal").hidden) closeTagManager();
    if (event.key === "Escape" && !$("#resourceModal").hidden) closeResourceModal();
    const typing = /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName);
    if (event.key === "/" && !typing) { event.preventDefault(); $("#searchInput").focus(); }
    if (event.key.toLocaleLowerCase() === "n" && !typing) { event.preventDefault(); openTaskModal(); }
    if (event.key.toLocaleLowerCase() === "q" && !typing) { event.preventDefault(); showView("tasks"); $("#quickTitle").focus(); }
  });
  $("#themeToggle").addEventListener("click", () => {
    const dark = document.documentElement.dataset.theme !== "dark";
    document.documentElement.dataset.theme = dark ? "dark" : "";
    localStorage.setItem("theme", dark ? "dark" : "light");
    $("#themeText").textContent = dark ? "浅色模式" : "深色模式";
  });
  window.addEventListener("beforeunload", event => {
    if (!state.knowledgeDirty) return;
    event.preventDefault();
    event.returnValue = "";
  });
}

async function init() {
  const dark = localStorage.getItem("theme") === "dark" || (!localStorage.getItem("theme") && matchMedia("(prefers-color-scheme: dark)").matches);
  if (dark) document.documentElement.dataset.theme = "dark";
  $("#themeText").textContent = dark ? "浅色模式" : "深色模式";
  $("#listViewButton").classList.toggle("is-active", state.taskLayout === "list");
  $("#boardViewButton").classList.toggle("is-active", state.taskLayout === "board");
  $("#issueDate").value = localDay();
  $("#periodWeek").value = isoWeekKey();
  $("#periodMonth").value = localDay().slice(0, 7);
  bindEvents();
  await Promise.all([loadTasks(), loadAgents(), loadTagHistory(), loadIssues(), loadProjects(), loadKnowledgeArticles(), loadRecycleBin()]);
  const requestedView = new URLSearchParams(location.search).get("view");
  if (["tasks", "history", "issues", "summary", "periodReport", "calendar", "projects", "knowledge", "dashboard", "recycle", "agents", "settings"].includes(requestedView)) {
    showView(requestedView);
  }
}

init();
