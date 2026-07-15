"use strict";

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const state = {
  tasks: [], agents: [], tagHistory: [], status: "all", priority: "", tag: "", query: "",
  editingId: null, view: "tasks", expandedTasks: new Set(), activeTimer: null, modalSelectedTags: new Set(),
  taskLayout: localStorage.getItem("taskLayout") === "board" ? "board" : "list",
  batchMode: false, selectedIds: new Set(), resourceTaskId: null,
  calendarCursor: new Date(new Date().getFullYear(), new Date().getMonth(), 1), calendarSelected: localDay(),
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

function toDatetimeLocal(value) {
  if (!value) return "";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value).slice(0, 16);
  const offset = d.getTimezoneOffset() * 60000;
  return new Date(d.getTime() - offset).toISOString().slice(0, 16);
}

async function loadTasks() {
  try {
    state.tasks = await api("/api/tasks");
    state.activeTimer = state.tasks.find(task => task.active_timer)?.active_timer || null;
    renderTasks();
    ensureTimerTicker();
  } catch (error) { toast(error.message, "error"); }
}

function visibleTasks() {
  const q = state.query.trim().toLocaleLowerCase();
  return state.tasks.filter(task => {
    const matchesStatus = state.status === "all" || task.status === state.status;
    const matchesPriority = !state.priority || task.priority === state.priority;
    const matchesTag = !state.tag || (task.tags || []).some(tag => tag.toLocaleLowerCase() === state.tag.toLocaleLowerCase());
    const haystack = `${task.title} ${task.description || ""} ${(task.tags || []).join(" ")}`.toLocaleLowerCase();
    return matchesStatus && matchesPriority && matchesTag && (!q || haystack.includes(q));
  });
}

const priorityNames = { urgent: "紧急", high: "高", medium: "中", low: "低" };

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
  if (state.view === "calendar") renderCalendar();
}

const boardStatuses = [
  ["todo", "○ 待处理"], ["doing", "◐ 进行中"], ["current", "▶ 当前进行"], ["done", "✓ 已完成"],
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

function taskElement(task) {
  const li = document.createElement("li");
  li.className = `task-item priority-${task.priority}${task.status === "done" ? " is-completed" : ""}`;
  li.dataset.id = task.id;
  if (state.selectedIds.has(task.id)) li.classList.add("is-selected");
  if (state.taskLayout === "board" && !state.batchMode) {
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
  if (state.batchMode) {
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
  const meta = document.createElement("div");
  meta.className = "task-meta";
  const badge = document.createElement("span");
  badge.className = `badge badge-${task.priority}`;
  badge.textContent = priorityNames[task.priority] || task.priority;
  meta.append(badge);
  meta.append(inlineStatusEditor(task));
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
    progress.title = "展开子任务";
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
  const subtasks = actionButton("管理子任务", "☷", () => toggleSubtasks(task.id));
  const resources = actionButton("笔记与附件", "📎", () => openResourceModal(task));
  const edit = actionButton("编辑", "✎", () => openTaskModal(task));
  const remove = actionButton("删除", "⌫", () => deleteTask(task));
  actions.append(timer, subtasks, resources, edit, remove);
  li.append(check, body, actions);
  if (state.expandedTasks.has(task.id)) li.append(subtaskPanel(task));
  return li;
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

function ensureTimerTicker() {
  if (ensureTimerTicker.timer) return;
  ensureTimerTicker.timer = setInterval(() => {
    const activeTasks = state.tasks.filter(task => task.active_timer);
    for (const task of activeTasks) {
      const label = document.querySelector(`[data-timer-task="${task.id}"]`);
      if (label) label.textContent = `◷ ${formatDuration(taskElapsedSeconds(task))}`;
    }
    if (activeTasks.length === 1 && !$("#activeTimerBar").hidden) {
      $("#activeTimerClock").textContent = formatDuration(taskElapsedSeconds(activeTasks[0]));
    }
  }, 1000);
}

function renderActiveTimerBar() {
  const activeTasks = state.tasks.filter(item => item.active_timer);
  const bar = $("#activeTimerBar");
  bar.hidden = activeTasks.length === 0;
  if (!activeTasks.length) return;
  const task = activeTasks[0];
  const isSingle = activeTasks.length === 1;
  bar.dataset.taskId = isSingle ? task.id : "";
  $("#activeTimerTitle").textContent = isSingle ? task.title : `${activeTasks.length} 个任务计时中`;
  $("#activeTimerClock").textContent = isSingle ? formatDuration(taskElapsedSeconds(task)) : "查看";
  bar.title = isSingle ? `停止“${task.title}”的计时` : "查看所有当前进行的任务";
}

async function toggleTaskTimer(task, quiet = false) {
  const action = task.active_timer ? "stop" : "start";
  try {
    const result = await api(`/api/tasks/${encodeURIComponent(task.id)}/timer/${action}`, { method: "POST" });
    replaceTask(result.task);
    state.activeTimer = result.timer;
    renderTasks();
    ensureTimerTicker();
    if (!quiet) toast(action === "start" ? `已开始为“${task.title}”计时` : `计时已保存：${formatDuration(result.task.actual_seconds)}`);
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

function toggleSubtasks(taskId) {
  if (state.expandedTasks.has(taskId)) state.expandedTasks.delete(taskId);
  else state.expandedTasks.add(taskId);
  renderTasks();
  if (state.expandedTasks.has(taskId)) {
    setTimeout(() => document.querySelector(`[data-subtask-input="${taskId}"]`)?.focus(), 0);
  }
}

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
  for (const subtask of task.subtasks || []) {
    const item = document.createElement("li");
    item.className = `subtask-item${subtask.is_completed ? " is-completed" : ""}`;
    const check = document.createElement("input");
    check.type = "checkbox";
    check.className = "subtask-check";
    check.checked = subtask.is_completed;
    check.setAttribute("aria-label", `完成子任务：${subtask.title}`);
    check.addEventListener("change", () => updateSubtaskItem(subtask.id, { is_completed: check.checked }));
    const title = document.createElement("span");
    title.className = "subtask-title";
    title.textContent = subtask.title;
    const edit = actionButton("编辑子任务", "✎", async () => {
      const next = prompt("修改子任务", subtask.title)?.trim();
      if (next && next !== subtask.title) await updateSubtaskItem(subtask.id, { title: next });
    });
    const remove = actionButton("删除子任务", "×", () => deleteSubtaskItem(subtask));
    item.append(check, title, edit, remove);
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
  const count = status => state.tasks.filter(t => t.status === status).length;
  const done = count("done"), active = state.tasks.filter(t => t.status !== "archived").length;
  const today = localDay();
  const dueToday = state.tasks.filter(t => t.status !== "done" && t.due_date && localDay(t.due_date) === today).length;
  $("#allCount").textContent = state.tasks.length;
  $("#todoCount").textContent = count("todo");
  $("#doingCount").textContent = count("doing");
  $("#currentCount").textContent = count("current");
  $("#doneCount").textContent = done;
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
    toast("任务已加入清单");
    return task;
  } catch (error) { toast(error.message, "error"); return null; }
}

async function smartCreateTask(text) {
  const button = $("#quickAddButton");
  button.disabled = true;
  button.innerHTML = '<span class="spinner"></span><span class="btn-label">识别中</span>';
  try {
    const result = await api("/api/tasks/smart", { method: "POST", body: JSON.stringify({ text }) });
    state.tasks.unshift(result.task);
    await loadTagHistory();
    renderTasks();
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
  const button = $("#quickManualButton");
  button.disabled = true;
  try {
    const task = await createTask({ title, priority: "medium" });
    if (task) $("#quickTitle").value = "";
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
  if (!confirm(`确定删除“${task.title}”吗？此操作无法撤销。`)) return;
  try {
    await api(`/api/tasks/${encodeURIComponent(task.id)}`, { method: "DELETE" });
    state.tasks = state.tasks.filter(item => item.id !== task.id);
    renderTasks();
    toast("任务已删除");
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
    await Promise.all([loadTasks(), loadTagHistory()]);
    toast(`已更新 ${result.updated} 个任务`);
  } catch (error) { toast(error.message, "error"); }
  finally { button.disabled = false; }
}

async function deleteSelectedTasks() {
  const count = state.selectedIds.size;
  if (!count) return toast("请先选择任务", "error");
  if (!confirm(`确定删除选中的 ${count} 个任务吗？相关子任务和计时记录也会删除。`)) return;
  try {
    const result = await api("/api/tasks/batch", {
      method: "POST", body: JSON.stringify({ ids: [...state.selectedIds], action: "delete" }),
    });
    state.selectedIds.clear();
    await loadTasks();
    toast(`已删除 ${result.deleted} 个任务`);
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
    await Promise.all([loadTasks(), loadTagHistory()]);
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
  $("#resourceModal").hidden = false;
  document.body.style.overflow = "hidden";
}

function closeResourceModal() {
  $("#resourceModal").hidden = true;
  state.resourceTaskId = null;
  document.body.style.overflow = "";
}

function formatFileSize(size) {
  const bytes = Number(size || 0);
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function renderResourceAttachments(task) {
  const list = $("#attachmentList");
  list.replaceChildren();
  const attachments = task.attachments || [];
  for (const attachment of attachments) {
    const item = document.createElement("div");
    item.className = "attachment-item";
    const icon = document.createElement("span");
    icon.className = "attachment-icon";
    icon.textContent = attachment.kind === "link" ? "↗" : (attachment.mime_type || "").startsWith("image/") ? "▧" : "▤";
    const details = document.createElement("div");
    details.className = "attachment-details";
    const name = document.createElement("span");
    name.className = "attachment-name";
    name.textContent = attachment.name;
    const meta = document.createElement("span");
    meta.className = "attachment-meta";
    meta.textContent = attachment.kind === "link" ? attachment.url : `${formatFileSize(attachment.size)} · ${attachment.mime_type || "文件"}`;
    details.append(name, meta);
    const actions = document.createElement("div");
    actions.className = "attachment-actions";
    const open = actionButton(attachment.kind === "link" ? "打开链接" : "查看文件", "↗", () => {
      const url = attachment.kind === "link" ? attachment.url : `/api/attachments/${encodeURIComponent(attachment.id)}/content`;
      window.open(url, "_blank", "noopener,noreferrer");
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
  } catch (error) { toast(error.message, "error"); $("#resourceSaveStatus").textContent = ""; }
  finally { $("#resourceFiles").value = ""; }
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
  } catch (error) { toast(error.message, "error"); }
}

function openTaskModal(task = null) {
  state.editingId = task?.id || null;
  state.modalSelectedTags = new Set(task?.tags || []);
  $("#modalTitle").textContent = task ? "编辑任务" : "新建任务";
  $("#taskTitle").value = task?.title || "";
  $("#taskDescription").value = task?.description || "";
  $("#taskStatus").value = task?.status || "todo";
  $("#taskPriority").value = task?.priority || "medium";
  $("#taskDue").value = toDatetimeLocal(task?.due_date);
  $("#taskMinutes").value = task?.estimated_minutes || "";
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
  state.view = view;
  for (const name of ["tasks", "summary", "calendar", "agents", "settings"]) $(`#${name}View`).hidden = name !== view;
  $("#searchBox").hidden = view !== "tasks";
  $("#newTaskTop").hidden = view !== "tasks";
  $$(".nav-item[data-view]").forEach(item => item.classList.toggle("is-active", item.dataset.view === view));
  if (view === "settings") loadSettings();
  if (view === "agents") loadAgents();
  if (view === "summary") loadDailySummary();
  if (view === "calendar") renderCalendar();
  $("#appShell").classList.remove("is-sidebar-open");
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
  if ($("#planDeadline").value) constraints.push(`期望完成日期：${$("#planDeadline").value}`);
  if ($("#planDailyMinutes").value) constraints.push(`每天可投入：${$("#planDailyMinutes").value} 分钟`);
  const planningObjective = constraints.length ? `${objective}\n执行约束：${constraints.join("；")}` : objective;
  $("#objective").value = "";
  $("#planButton").disabled = true;
  $("#planButton").innerHTML = '<span class="spinner"></span>规划中';
  $("#agentStatus").textContent = "专家协作中…";
  $$("#agentList .agent-card").forEach(card => card.classList.add("is-active"));
  try {
    const result = await api("/api/ai/plan", { method: "POST", body: JSON.stringify({ objective: planningObjective, agents: selected, create_tasks: true }) });
    appendPlan(result);
    await loadTasks();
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
    const cell = document.createElement("button");
    cell.type = "button";
    cell.className = "calendar-day";
    if (date.getMonth() !== month) cell.classList.add("is-outside");
    if (key === today) cell.classList.add("is-today");
    if (key === state.calendarSelected) cell.classList.add("is-selected");
    cell.setAttribute("aria-label", `${key}，${dayTasks.length} 个任务`);
    const number = document.createElement("span");
    number.className = "calendar-day-number";
    number.textContent = date.getDate();
    cell.append(number);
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
      if (date.getMonth() !== month) state.calendarCursor = new Date(date.getFullYear(), date.getMonth(), 1);
      renderCalendar();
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
  renderCalendar();
}

function addCalendarTask() {
  openTaskModal();
  $("#taskDue").value = `${state.calendarSelected}T09:00`;
}

async function loadDailySummary() {
  const date = $("#summaryDate").value || localDay();
  $("#summaryDate").value = date;
  $("#summarySaveStatus").textContent = "读取中…";
  try {
    const summary = await api(`/api/daily-summary?date=${encodeURIComponent(date)}`);
    renderDailySummary(summary);
    $("#summarySaveStatus").textContent = summary.updated_at ? `上次保存 ${formatDate(summary.updated_at)}` : "尚未保存";
  } catch (error) {
    toast(error.message, "error");
    $("#summarySaveStatus").textContent = "读取失败";
  }
}

function renderDailySummary(summary) {
  $("#summaryCount").textContent = summary.stats.completed_count;
  $("#summaryMinutes").textContent = summary.stats.estimated_minutes >= 60
    ? `${Math.floor(summary.stats.estimated_minutes / 60)} 小时 ${summary.stats.estimated_minutes % 60} 分`
    : `${summary.stats.estimated_minutes} 分钟`;
  $("#summaryHigh").textContent = summary.stats.high_priority_count;
  $("#summaryTaskLabel").textContent = `${summary.tasks.length} 项`;
  $("#summaryNotes").value = summary.manual_notes || "";
  $("#tomorrowPlan").value = summary.tomorrow_plan || "";
  const list = $("#summaryTaskList");
  list.replaceChildren();
  for (const task of summary.tasks) {
    const item = document.createElement("li");
    item.className = "summary-task-item";
    const mark = document.createElement("span");
    mark.className = "summary-task-mark";
    mark.textContent = "✓";
    const content = document.createElement("div");
    const title = document.createElement("p");
    title.className = "summary-task-title";
    title.textContent = task.title;
    const meta = document.createElement("p");
    meta.className = "summary-task-meta";
    const parts = [priorityNames[task.priority] ? `${priorityNames[task.priority]}优先级` : ""];
    if (task.estimated_minutes) parts.push(`${task.estimated_minutes} 分钟`);
    if (task.tags?.length) parts.push(task.tags.map(tag => `#${tag}`).join(" "));
    meta.textContent = parts.filter(Boolean).join(" · ");
    content.append(title, meta);
    item.append(mark, content);
    list.append(item);
  }
  list.hidden = summary.tasks.length === 0;
  $("#summaryEmpty").hidden = summary.tasks.length !== 0;
  const ai = $("#aiSummary");
  ai.replaceChildren();
  const text = document.createElement("p");
  text.textContent = summary.ai_summary || "完成任务后，可以让 DeepSeek 帮你提炼成果和明日建议。";
  if (summary.ai_summary) text.className = "summary-ai-text";
  ai.append(text);
  $("#generateSummary").disabled = summary.tasks.length === 0;
}

async function saveDailySummary(generateAi = false) {
  const button = $("#generateSummary");
  if (generateAi) {
    button.disabled = true;
    button.innerHTML = '<span class="spinner"></span>总结中';
  }
  $("#summarySaveStatus").textContent = generateAi ? "DeepSeek 正在复盘…" : "保存中…";
  try {
    const summary = await api("/api/daily-summary", {
      method: "POST",
      body: JSON.stringify({
        date: $("#summaryDate").value,
        manual_notes: $("#summaryNotes").value,
        tomorrow_plan: $("#tomorrowPlan").value,
        generate_ai: generateAi,
      }),
    });
    renderDailySummary(summary);
    $("#summarySaveStatus").textContent = `已保存 ${formatDate(summary.updated_at)}`;
    toast(generateAi ? "每日总结已生成" : "复盘记录已保存");
  } catch (error) {
    toast(error.message, "error");
    $("#summarySaveStatus").textContent = "保存失败";
  } finally {
    if (generateAi) {
      button.disabled = false;
      button.textContent = "重新生成";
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
  $("#taskForm").addEventListener("submit", async event => {
    event.preventDefault();
    const desiredStatus = $("#taskStatus").value;
    const editingTask = state.tasks.find(task => task.id === state.editingId);
    const payload = {
      title: $("#taskTitle").value.trim(), description: $("#taskDescription").value.trim(),
      status: desiredStatus === "current" && !editingTask?.active_timer ? "doing" : desiredStatus,
      priority: $("#taskPriority").value, due_date: $("#taskDue").value ? new Date($("#taskDue").value).toISOString() : null,
      estimated_minutes: $("#taskMinutes").value ? Number($("#taskMinutes").value) : null,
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
      if (state.editingId) toast("任务已更新");
      closeTaskModal();
    }
  });
  $$("[data-close]").forEach(button => button.addEventListener("click", closeTaskModal));
  $("#taskModal").addEventListener("click", event => { if (event.target === $("#taskModal")) closeTaskModal(); });
  $$('[data-close-resources]').forEach(button => button.addEventListener("click", closeResourceModal));
  $("#resourceModal").addEventListener("click", event => { if (event.target === $("#resourceModal")) closeResourceModal(); });
  $("#saveTaskNotes").addEventListener("click", saveResourceNotes);
  $("#resourceFiles").addEventListener("change", event => uploadResourceFiles([...event.target.files]));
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
  $("#searchInput").addEventListener("input", event => { state.query = event.target.value; renderTasks(); });
  $$(".nav-item[data-view]").forEach(button => button.addEventListener("click", () => showView(button.dataset.view)));
  $$(".nav-item[data-filter]").forEach(button => button.addEventListener("click", () => {
    showView("tasks"); state.status = button.dataset.filter;
    $$(".filter-chip").forEach(x => x.classList.toggle("is-active", x.dataset.status === state.status)); renderTasks();
  }));
  $("#menuButton").addEventListener("click", () => $("#appShell").classList.add("is-sidebar-open"));
  $("#scrim").addEventListener("click", () => $("#appShell").classList.remove("is-sidebar-open"));
  $("#agentForm").addEventListener("submit", planObjective);
  $("#settingsForm").addEventListener("submit", saveSettings);
  $("#exportBackup").addEventListener("click", exportBackup);
  $("#importBackup").addEventListener("click", () => $("#backupFile").click());
  $("#backupFile").addEventListener("change", event => restoreBackupFile(event.target.files?.[0]));
  $("#manageTags").addEventListener("click", openTagManager);
  $$('[data-close-tags]').forEach(button => button.addEventListener("click", closeTagManager));
  $("#tagManagerModal").addEventListener("click", event => { if (event.target === $("#tagManagerModal")) closeTagManager(); });
  $("#summaryDate").value = localDay();
  $("#summaryDate").addEventListener("change", loadDailySummary);
  $("#summaryForm").addEventListener("submit", event => { event.preventDefault(); saveDailySummary(false); });
  $("#generateSummary").addEventListener("click", () => saveDailySummary(true));
  $("#calendarPrev").addEventListener("click", () => moveCalendarMonth(-1));
  $("#calendarNext").addEventListener("click", () => moveCalendarMonth(1));
  $("#calendarToday").addEventListener("click", () => {
    const now = new Date();
    state.calendarCursor = new Date(now.getFullYear(), now.getMonth(), 1);
    state.calendarSelected = localDay(now);
    renderCalendar();
  });
  $("#calendarAddTask").addEventListener("click", addCalendarTask);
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
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && !$("#taskModal").hidden) closeTaskModal();
    if (event.key === "Escape" && !$("#tagManagerModal").hidden) closeTagManager();
    if (event.key === "Escape" && !$("#resourceModal").hidden) closeResourceModal();
    if (event.key === "/" && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) { event.preventDefault(); $("#searchInput").focus(); }
  });
  $("#themeToggle").addEventListener("click", () => {
    const dark = document.documentElement.dataset.theme !== "dark";
    document.documentElement.dataset.theme = dark ? "dark" : "";
    localStorage.setItem("theme", dark ? "dark" : "light");
    $("#themeText").textContent = dark ? "浅色模式" : "深色模式";
  });
}

async function init() {
  const dark = localStorage.getItem("theme") === "dark" || (!localStorage.getItem("theme") && matchMedia("(prefers-color-scheme: dark)").matches);
  if (dark) document.documentElement.dataset.theme = "dark";
  $("#themeText").textContent = dark ? "浅色模式" : "深色模式";
  $("#listViewButton").classList.toggle("is-active", state.taskLayout === "list");
  $("#boardViewButton").classList.toggle("is-active", state.taskLayout === "board");
  bindEvents();
  await Promise.all([loadTasks(), loadAgents(), loadTagHistory()]);
}

init();
