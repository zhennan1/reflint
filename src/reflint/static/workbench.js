"use strict";

const byId = (id) => document.getElementById(id);
const form = byId("reference-form");
const text = byId("references");
const fileInput = byId("file");
const checkButton = byId("check");
const cancelButton = byId("cancel");
const actionLabels = {search: "题名检索", resolve_doi: "DOI 核验", resolve_arxiv: "arXiv ID 核验"};
const attemptLabels = {hit: "返回记录", registered: "已注册，无元数据", miss: "未收录或无结果", not_found: "来源明确未找到", error: "查询失败", skipped: "已跳过"};
const fieldLabels = {title: "题名", authors: "作者", year: "年份", venue: "出处", doi: "DOI"};
const llmTaskLabels = {extract: "字段提取", same_work: "同一文献判断"};
const llmOutcomeLabels = {
  parsed: "已从原文提取字段", no_result: "未提取到题名或标识符", same: "是同一文献",
  different: "不是同一文献", unsure: "无法判断", error: "调用失败", skipped: "未发送",
};
let confirmedInput;
let report;
let jobId;

function node(tag, value, className) {
  const element = document.createElement(tag);
  if (value != null) element.textContent = value;
  if (className) element.className = className;
  return element;
}

function resetReport() {
  report = undefined;
  byId("report").hidden = true;
  byId("results").replaceChildren();
  byId("filters").replaceChildren();
}

function resetPreview() {
  confirmedInput = undefined;
  byId("preview").hidden = true;
  byId("preview-list").replaceChildren();
  byId("preview-llm").hidden = true;
  byId("error").hidden = true;
  byId("check-error").hidden = true;
  resetReport();
}

function updateInputMode() {
  const uploading = form.elements.mode.value === "bib";
  byId("file-input").hidden = !uploading;
  byId("text-input").hidden = uploading;
  text.disabled = uploading;
  fileInput.disabled = !uploading;
  resetPreview();
}

function inputSnapshot() {
  if (form.elements.mode.value === "text") {
    const body = text.value.trim();
    if (!body) throw new Error("请先粘贴参考文献列表。");
    return {body, type: "text/plain; charset=utf-8"};
  }
  const file = fileInput.files[0];
  if (!file) throw new Error("请先选择一个 .bib 文件。");
  if (!file.name.toLowerCase().endsWith(".bib")) throw new Error("请选择 .bib 文件。");
  if (file.size > 400003) throw new Error("文件超过大小限制，请拆分后重试。");
  return {body: file, type: "text/x-bibtex"};
}

async function request(path, options) {
  let response;
  try {
    response = await fetch((window.REFLINT_API || "") + path, {cache: "no-store", ...options});
  } catch {
    const error = new Error("无法连接核查服务，请检查连接后重试。");
    error.temporary = true;
    throw error;
  }
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) {
    const error = new Error(typeof data?.detail === "string" ? data.detail : "服务暂时无法完成请求，请稍后重试。");
    error.temporary = response.status >= 500;
    throw error;
  }
  return data;
}

function send(path, snapshot) {
  return request(path, {method: "POST", headers: {"Content-Type": snapshot.type}, body: snapshot.body});
}

function progressText(job) {
  if (job.state === "queued") return job.ahead ? "排队中，前面还有 " + job.ahead + " 个任务…" : "排队中，即将开始…";
  return "正在查询学术数据库，已完成 " + job.done + " / " + job.total + " 条…";
}

// 轮询到任务结束。偶尔一次网络中断不影响后台任务，连续失败才报错。
async function waitForJob(id) {
  let failures = 0;
  for (;;) {
    await new Promise((resolve) => setTimeout(resolve, 1500));
    if (jobId !== id) return; // 用户已取消
    let job;
    try {
      job = await request("/api/jobs/" + encodeURIComponent(id));
      failures = 0;
    } catch (error) {
      failures += 1;
      if (!error.temporary || failures >= 5) throw error;
      continue;
    }
    if (jobId !== id) return;
    if (job.state === "done") return job.report;
    if (job.state === "failed") throw new Error(job.error);
    if (job.state === "cancelled") return;
    byId("check-activity").textContent = progressText(job);
  }
}

function showError(errorId, error) {
  const element = byId(errorId);
  element.textContent = error.message;
  element.hidden = false;
  element.focus();
}

function setBusy(busy, activityId, message) {
  byId("input-controls").disabled = busy;
  checkButton.disabled = busy;
  const activity = byId(activityId);
  activity.hidden = !busy;
  activity.textContent = busy ? message : "";
}

function showSection(sectionId, headingId) {
  byId(sectionId).hidden = false;
  byId(headingId).focus({preventScroll: true});
  byId(sectionId).scrollIntoView({block: "start"});
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  resetPreview();
  try {
    const snapshot = inputSnapshot();
    setBusy(true, "activity", "正在解析参考文献…");
    const data = await send("/api/preview", snapshot);
    confirmedInput = snapshot;
    byId("preview-summary").textContent = "已识别 " + data.references.length + " 条。确认这些内容是参考文献后再开始核查。";
    const llmNote = byId("preview-llm");
    llmNote.textContent = data.llm
      ? "已启用 LLM 辅助：解析不出题名的条目、题名相近需要确认的条目，会单条发送到 " + data.llm.host + "（模型 " + data.llm.model + "）。"
      : "";
    llmNote.hidden = !data.llm;
    for (const ref of data.references) {
      const suffix = ref.title ? "" : "（未提取到题名）";
      const heading = ref.title || ref.doi || ref.arxiv_id || ref.key || "待核对条目";
      byId("preview-list").append(node("li", heading + suffix));
    }
    showSection("preview", "preview-title");
  } catch (error) {
    showError("error", error);
  } finally {
    setBusy(false, "activity");
  }
});

checkButton.addEventListener("click", async () => {
  if (!confirmedInput) return;
  resetReport();
  byId("check-error").hidden = true;
  setBusy(true, "check-activity", "正在提交…");
  try {
    jobId = (await send("/api/jobs", confirmedInput)).id;
    cancelButton.disabled = false;
    cancelButton.hidden = false;
    report = await waitForJob(jobId);
    if (report) {
      renderReport();
      showSection("report", "report-title");
    }
  } catch (error) {
    showError("check-error", error);
  } finally {
    jobId = undefined;
    cancelButton.hidden = true;
    setBusy(false, "check-activity");
  }
});

cancelButton.addEventListener("click", () => {
  if (!jobId) return;
  const id = jobId;
  jobId = undefined;
  cancelButton.disabled = true;
  byId("check-activity").textContent = "正在取消…";
  // 已发出的查询会在后台结束，不用等。请求没送到也不影响页面，任务跑完后报告到期删除
  request("/api/jobs/" + encodeURIComponent(id), {method: "DELETE"}).catch(() => {});
});

form.querySelectorAll("[name=mode]").forEach((radio) => radio.addEventListener("change", updateInputMode));
text.addEventListener("input", resetPreview);
fileInput.addEventListener("change", resetPreview);

function addList(parent, label, values) {
  parent.append(node("h3", label));
  const list = node("ul");
  for (const value of values) list.append(node("li", value));
  parent.append(list);
}

function evidenceUrl(candidate) {
  if (!candidate) return;
  const value = candidate.url || (candidate.doi && "https://doi.org/" + candidate.doi);
  if (!value) return;
  try {
    const url = new URL(value);
    if (["https:", "http:"].includes(url.protocol) && !url.username && !url.password) return url.href;
  } catch {
    return;
  }
}

function resultRow(result, position) {
  const row = node("details", null, "result");
  row.dataset.resultStatus = result.status;
  const summary = node("summary");
  const badge = node("span", result.status_label, "badge");
  badge.dataset.status = result.status;
  const ref = result.reference;
  summary.append(badge, node("span", position + ". " + (ref.title || ref.doi || ref.arxiv_id || "未提取到题名"), "result-title"));
  const detail = node("div", null, "detail");
  detail.append(node("h3", "原始引用"), node("pre", ref.raw));
  if (result.reasons.length) addList(detail, "判定依据", result.reasons);
  if (result.best) {
    detail.append(node("h3", "数据库证据"));
    const evidence = evidenceUrl(result.best);
    const label = result.best.source + " · " + result.best.title;
    if (evidence) {
      const link = node("a", label);
      link.href = evidence;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      detail.append(link);
    } else {
      detail.append(node("p", label));
    }
  }
  if (result.diffs.length) {
    addList(detail, "字段差异", result.diffs.map((diff) =>
      (fieldLabels[diff.field] || diff.field) + "：填写值 " + (diff.ours ?? "—") + " → 记录值 " + (diff.theirs ?? "—")
    ));
  }
  if (result.coverage_note) detail.append(node("p", result.coverage_note, "hint"));
  if (result.llm && result.llm.length) {
    addList(detail, "LLM 参与", result.llm.map((use) =>
      (llmTaskLabels[use.task] || use.task) + "（" + use.model + "）：" +
      (llmOutcomeLabels[use.outcome] || use.outcome) + (use.note ? "，" + use.note : "")
    ));
  }
  const attempts = result.attempts.map((attempt) =>
    [attempt.source, actionLabels[attempt.action] || attempt.action, attemptLabels[attempt.status] || attempt.status, attempt.note]
      .filter(Boolean).join(" · ")
  );
  addList(detail, "查询来源", attempts.length ? attempts : ["没有发起数据库查询。"]);
  row.append(summary, detail);
  return row;
}

function renderReport() {
  byId("notice").textContent = report.notice;
  const filterList = byId("filters");
  const rows = report.results.map((result, index) => resultRow(result, index + 1));
  byId("results").replaceChildren(...rows);
  const options = [{value: "", label: "全部", count: rows.length}, ...report.statuses];
  for (const option of options) {
    const button = node("button", option.label + " " + option.count);
    button.type = "button";
    button.dataset.status = option.value;
    button.setAttribute("aria-pressed", String(!option.value));
    button.addEventListener("click", () => {
      for (const item of filterList.children) item.setAttribute("aria-pressed", String(item === button));
      for (const row of rows) row.hidden = Boolean(option.value && row.dataset.resultStatus !== option.value);
      byId("filter-summary").textContent = option.count ? "显示 " + option.count + " 条" : "当前筛选项没有条目。";
    });
    filterList.append(button);
  }
  byId("filter-summary").textContent = "显示 " + rows.length + " 条";
}

function download(contents, type, filename) {
  const href = URL.createObjectURL(new Blob([contents], {type}));
  const link = node("a");
  link.href = href;
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(href), 1000);
}

byId("download-md").addEventListener("click", () => {
  if (report) download(report.markdown, "text/markdown;charset=utf-8", "reflint-report.md");
});
byId("download-json").addEventListener("click", () => {
  if (report) download(report.json_report, "application/json;charset=utf-8", "reflint-report.json");
});

updateInputMode();
