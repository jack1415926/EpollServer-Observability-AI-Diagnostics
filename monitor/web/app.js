"use strict";
const diagnosisStates = {queued: "排队中", running: "分析中", succeeded: "已完成", failed: "失败", timed_out: "超时", interrupted: "执行中断"};
function renderDiagnosis(task) {
  const target = $("diagnosis-report"), signature = `${generation}:${task.id}:${task.status}:${task.updated_at_unix_ms}`;
  if (!target.hidden && target.childElementCount && target.dataset.signature === signature) return;
  target.dataset.signature = signature; target.hidden = false; target.replaceChildren(text("h2", task.question));
  target.append(text("p", `${diagnosisStates[task.status] || task.status}${task.error_code ? ` · ${task.error_code}` : ""}`));
  if (!task.report) return;
  const report = task.report, analysis = report.analysis;
  if (report.target?.instance) target.append(text("p", `诊断时的实例：${report.target.instance}`, "subtle"));
  const notices = {knowledge: "技术资料回答", experiments: "历史实验分析", clarify: "需要补充信息", out_of_scope: "支持范围提示", failure: "诊断未完成"};
  target.append(text("p", report.answer_mode === "observation" ? "取证时的观测" : notices[report.kind] || (analysis.conclusion === "insufficient_evidence" ? "证据不足，无法确定根因。" : "以下原因属于待验证推测。")), text("p", analysis.summary));
  if (Number.isFinite(report.generated_at_unix_ms)) target.append(text("p", `报告生成：${new Date(report.generated_at_unix_ms).toLocaleString("zh-CN")}；数据与事件时间以来源为准，事实不会随轮询自动更新。`, "subtle"));
  const basisLabels = {observation: "观测", document: "资料", historical: "历史", user_statement: "用户陈述", unverified_log: "未核验日志"};
  for (const [label, values] of [["事实与来源", analysis.facts], ["可排除的解释", analysis.excluded_causes], ["待验证的可能原因", analysis.possible_causes], ["尚未确认", analysis.unknowns], ["后续验证建议", analysis.next_steps]]) {
    if (!values?.length) continue;
    target.append(text("h3", label)); const list = document.createElement("ul");
    for (const value of values) list.append(text("li", typeof value === "string" ? value : `${basisLabels[value.basis] ? `${basisLabels[value.basis]}：` : ""}${value.text} [${value.evidence_ids.join(", ")}]`));
    target.append(list);
  }
  if (report.evidence.length) target.append(text("h3", "证据与来源"));
  for (const evidence of report.evidence) {
    const detail = document.createElement("details");
    detail.append(text("summary", `${evidence.id} · ${evidence.source} · ${evidence.scope} · ${new Date(evidence.retrieved_at_unix_ms).toLocaleString("zh-CN")}`));
    const excerpt = text("pre", evidence.excerpt); excerpt.tabIndex = 0;
    detail.append(text("p", `SHA-256 ${evidence.sha256}${evidence.truncated ? " · 内容已截断" : ""}`), excerpt); target.append(detail);
  }
  target.append(text("p", report.limits.join("；"), "subtle"));
}
async function refreshDiagnoses() {
  if (!token || diagnosesRefreshing) return;
  diagnosesRefreshing = true; const current = generation;
  try {
    const value = await api("diagnoses");
    if (current !== generation) return;
    const rows = $("diagnosis-rows"), signature = `${current}:${JSON.stringify(value.data.tasks)}`;
    if (rows.dataset.signature !== signature || (value.data.tasks.length && !rows.childElementCount)) {
      rows.dataset.signature = signature;
      rows.replaceChildren(...value.data.tasks.map(task => {
      const row = document.createElement("tr"), question = text("span", task.question);
      question.append(text("small", new Date(task.created_at_unix_ms).toLocaleString("zh-CN")));
      const button = text("button", "查看报告"); button.type = "button";
      button.addEventListener("click", () => {
        selectedDiagnosis = task.id;
        refreshDiagnosisDetail(task.id, generation);
      });
      cells(row, [question, diagnosisStates[task.status] || task.status, button]); return row;
      }));
    }
    $("diagnosis-notice").textContent = `${value.data.tasks.length} 条任务 · 结果保留 7 天，建议需人工验证。`;
    if (selectedDiagnosis) await refreshDiagnosisDetail(selectedDiagnosis, current);
  } catch (error) {
    if (current === generation) {
      $("diagnosis-rows").replaceChildren(); $("diagnosis-report").replaceChildren(); $("diagnosis-report").hidden = true;
      $("diagnosis-notice").textContent = `诊断服务不可用：${error.message}。`;
      if (error.status === 401) disconnect("令牌无效，请重新连接。");
    }
  } finally { diagnosesRefreshing = false; }
}
async function refreshDiagnosisDetail(id, current) {
  const request = ++diagnosisDetailRequest;
  const stillSelected = () => current === generation && selectedDiagnosis === id && request === diagnosisDetailRequest;
  try {
    const detail = await api(`diagnoses/${id}`);
    if (stillSelected()) renderDiagnosis(detail.data);
  } catch (error) {
    if (!stillSelected()) return;
    if (error.status === 401) { disconnect("令牌无效，请重新连接。"); return; }
    $("diagnosis-report").replaceChildren(); $("diagnosis-report").hidden = true;
    if (error.status === 404) {
      selectedDiagnosis = null;
      $("diagnosis-notice").textContent = "所选诊断已过期或不可用。";
    } else $("diagnosis-notice").textContent = `报告暂不可读：${error.message}。`;
  }
}
document.addEventListener("DOMContentLoaded", () => {
  $("diagnosis-form").addEventListener("submit", async event => {
    event.preventDefault(); const current = generation;
    if (!token) { $("diagnosis-notice").textContent = "请先连接监控服务。"; return; }
    $("diagnosis-submit").disabled = true;
    try {
      const value = await api("diagnoses", {method: "POST", body: JSON.stringify({question: $("diagnosis-question").value})});
      if (current !== generation) return;
      selectedDiagnosis = value.data.id;
      $("diagnosis-report").replaceChildren(); $("diagnosis-report").hidden = true;
      $("diagnosis-notice").textContent = "任务已提交，正在等待分析。";
      await refreshDiagnoses();
    } catch (error) { if (current === generation) $("diagnosis-notice").textContent = error.message; }
    finally { $("diagnosis-submit").disabled = false; }
  });
});
const $ = id => document.getElementById(id);
let token = "", generation = 0, timer = null, refreshing = false, experiments = [], eventsRefreshing = false, diagnosesRefreshing = false, selectedDiagnosis = null;
let diagnosisDetailRequest = 0;
const descriptions = {diagnoses: ["AI 诊断", "按问题查询技术资料、当前观测或历史实验，核对依据与未知。"], overview: ["运行总览", "观察当前实例的连接、队列与采集状态。"], workers: ["Worker 状态", "查看当前实例的进程身份、指标与数据有效性。"], experiments: ["性能实验", "保存运行证据，在明确条件下比较实验结果。"], events: ["异常事件", "查询确定性检测证据、触发时间与自动恢复记录。"]};
const labels = {complete: "采集完整", partial: "部分数据", stopping: "实例停止中", unavailable: "指标不可用", instance_changed: "实例变化", fresh: "有效", stale: "已过期", dead: "进程已退出", missing: "快照缺失", invalid_json: "快照损坏", collection_failed: "采集失败", identity_mismatch: "进程身份不符", snapshot_identity_mismatch: "快照身份不符"};
const fmt = (value, digits = 0) => value == null || !Number.isFinite(Number(value)) ? "—" : Number(value).toLocaleString("zh-CN", {maximumFractionDigits: digits});
function text(tag, value, className) { const el = document.createElement(tag); el.textContent = value; if (className) el.className = className; return el; }
function badge(status) { return text("span", labels[status] || status, `badge ${status === "complete" || status === "fresh" ? "good" : status === "partial" || status === "stopping" ? "warn" : "bad"}`); }
function cells(row, values) { for (const value of values) { const td = document.createElement("td"); td.append(value instanceof Node ? value : document.createTextNode(String(value))); row.append(td); } }
function notice(message, error = false) { $("notice").textContent = message; $("notice").className = `notice${error ? " error" : ""}`; }
async function api(path, options = {}) {
  const response = await fetch(`/api/v1/${path}`, {...options, headers: {Authorization: `Bearer ${token}`, ...(options.body ? {"Content-Type": "application/json"} : {})}, signal: AbortSignal.timeout(5000), cache: "no-store"});
  const result = await response.json();
  if (!response.ok && !(response.status === 503 && path === "snapshot" && result.data)) {
    const err = new Error(response.status === 401 ? "令牌无效，请重新连接。" : `${result.code || "http_error"}（HTTP ${response.status}）`); err.status = response.status; throw err;
  }
  return result;
}
function clearLive() {
  for (const id of ["connections", "valid-workers", "receive-queue", "send-queue"]) $(id).textContent = "—";
  $("expected-workers").textContent = "预期数量待采集"; $("instance").replaceChildren(); $("worker-rows").replaceChildren();
  $("worker-empty").hidden = false; $("worker-empty").textContent = "当前没有有效采集结果。"; $("worker-count").textContent = "暂无数据";
  $("updated").textContent = "尚未采集"; $("partial-note").textContent = "缺失指标显示「—」，不会补零。部分数据不作为实例完整总量。";
  $("tcp-probe").replaceChildren();
}
function renderLive({data, validity}) {
  const totals = data.totals || {};
  $("connections").textContent = fmt(totals.connections_current); $("receive-queue").textContent = fmt(totals.receive_queue_messages); $("send-queue").textContent = fmt(totals.send_queue_messages);
  $("valid-workers").textContent = fmt(data.valid_workers); $("expected-workers").textContent = `预期 ${fmt(data.expected_workers)} 个 Worker`;
  const entries = [["采集状态", labels[validity] || validity], ["Master PID", data.master?.master_pid ?? "—"], ["实例启动刻度", data.master?.master_start_ticks ?? "—"], ["名单状态", data.master?.state ?? "—"], ["数据年龄上限", `${data.max_age_ms} ms`], ["采集原因", data.reason]];
  $("instance").replaceChildren(...entries.map(([key, value]) => { const row = document.createElement("div"); row.append(text("dt", key), text("dd", value)); return row; }));
  const probe = data.tcp_probe || {}, probeLabels = {reachable: "响应正常", unreachable: "响应失败", unknown: "待确认", not_probed: "未启用"};
  const reasons = {ping_ok: "Ping 成功", disabled: "未配置探测端口", initializing: "等待首次探测", identity_changed: "实例变化，等待重新探测", identity_unavailable: "实例身份暂不可用", target_mismatch: "端口属于其他实例", not_listening: "目标端口未监听", timeout: "请求超时", protocol_error: "响应协议错误", connection_closed: "连接提前关闭", connect_failed: "连接失败", socket_error: "连接读写失败", target_unavailable: "目标信息不可读取", stale: "探测结果已过期", collection_error: "等待实例采集"};
  const probeEntries = [["监控服务", "可达"], ["TCP 响应", probeLabels[data.tcp_health] || "待确认"], ["往返耗时", probe.rtt_ms == null ? "—" : `${fmt(probe.rtt_ms, 2)} ms`], ["最近探测", probe.checked_at_unix_ms == null ? "—" : new Date(probe.checked_at_unix_ms).toLocaleTimeString("zh-CN")], ["探测结果", reasons[probe.reason] || probe.reason || "等待采样"]];
  $("tcp-probe").replaceChildren(...probeEntries.map(([key, value]) => { const row = document.createElement("div"); row.append(text("dt", key), text("dd", value)); return row; }));
  $("connection").replaceWith(Object.assign(badge(validity), {id: "connection"}));
  const rows = data.workers || [];
  $("worker-count").textContent = `${rows.length} 个 Worker`;
  $("worker-empty").hidden = rows.length > 0;
  $("worker-rows").replaceChildren(...rows.map(worker => {
    const row = document.createElement("tr"), name = text("span", `Worker ${worker.worker_index}`);
    name.append(text("small", `PID ${worker.pid} · ticks ${worker.process_start_ticks}`));
    const resource = worker.resources || {}, process = worker.process_resources || {}, resourceState = text("span", {available: "可用", partial: "部分可用", unavailable: "不可用"}[resource.status] || "未采集");
    if (resource.reason === "cpu_warming_up") resourceState.append(text("small", "CPU 等待第二次采样"));
    if (resource.sampled_at_unix_ms != null) resourceState.append(text("small", `${new Date(resource.sampled_at_unix_ms).toLocaleTimeString("zh-CN")} · CPU 窗口 ${fmt(resource.interval_ms)} ms`));
    const cpu = text("span", resource.cpu_percent == null ? "—" : `${fmt(resource.cpu_percent, 1)}%`);
    if (process.identity_verified) cpu.append(text("small", `累计 user/system ${fmt(process.cpu_user_ticks)}/${fmt(process.cpu_system_ticks)} tick · HZ ${fmt(process.clock_ticks_per_second)}`));
    const requests = worker.requests || {}, requestState = text("span", requests.status === "available" ? "可用" : requests.reason === "unsupported" ? "旧版本未提供" : "不可用");
    if (requests.completed_per_second == null && requests.status === "available") requestState.append(text("small", requests.reason === "baseline_reset" ? "计数或时间变化，基线重建" : "等待第二份快照"));
    if (requests.interval_ms != null) requestState.append(text("small", `窗口 ${fmt(requests.interval_ms)} ms`));
    const timings = worker.timings || {};
    const timingCell = stage => {
      const value = timings[stage] || {}, limit = value.p95_upper_bound_us;
      const cell = text("span", value.p95_overflow ? "> 1,000 ms" : limit == null ? "—" : `≤ ${fmt(limit / 1000, 3)} ms`);
      if (value.window_samples != null) cell.append(text("small", `n=${fmt(value.window_samples)} · ${fmt(value.interval_ms)} ms`));
      else cell.append(text("small", value.reason === "disabled" ? "未启用" : value.reason === "unsupported" ? "旧版本未提供" : value.reason === "invalid_timings" ? "数据无效" : timings.status === "available" ? "等待新窗口" : "未提供有效样本"));
      if (value.window_samples === 0) cell.append(text("small", "窗口无有效样本"));
      if (value.window_invalid) cell.append(text("small", `计时缺失 ${fmt(value.window_invalid)}`));
      return cell;
    };
    cells(row, [name, badge(worker.status), fmt(worker.metrics?.connections_current), fmt(worker.metrics?.receive_queue_messages), fmt(worker.metrics?.send_queue_messages), worker.age_ms == null ? "—" : `${fmt(worker.age_ms)} ms`, cpu, resource.rss_bytes == null ? "—" : `${fmt(resource.rss_bytes / 1048576, 1)} MiB`, resourceState, process.leader_state || "—", fmt(process.threads), fmt(requests.received_total), fmt(requests.completed_total), fmt(requests.protocol_errors_total), fmt(requests.completed_per_second, 1), requestState, timingCell("queue_wait"), timingCell("processing"), timingCell("redis_rate_limit")]);
    return row;
  }));
  if (validity !== "complete") $("partial-note").textContent = `完整总量不可用。有效部分：连接 ${fmt(data.partial_sums?.connections_current)}，接收队列 ${fmt(data.partial_sums?.receive_queue_messages)}，发送队列 ${fmt(data.partial_sums?.send_queue_messages)}；仅代表已采集 Worker。`;
  else $("partial-note").textContent = "当前连接与队列快照完整；CPU/RSS 按各 Worker 的资源采集状态判断。逐字段采样，不是同一瞬间的事务快照。";
  $("updated").textContent = data.collected_at_unix_ms ? `采集于 ${new Date(data.collected_at_unix_ms).toLocaleTimeString("zh-CN")} · 每 2 秒刷新` : "当前无有效采集时间";
  notice(`监控已连接 · ${labels[validity] || validity} · TCP ${probeLabels[data.tcp_health] || "待确认"} · 每 2 秒刷新`, validity !== "complete" || data.tcp_health === "unreachable");
}
async function refreshLive() {
  if (!token || refreshing) return;
  refreshing = true; const current = generation;
  try {
    const snapshot = await api("snapshot");
    if (current === generation) renderLive(snapshot);
  } catch (error) {
    if (current !== generation) return;
    clearLive(); $("connection").textContent = "连接失败"; $("connection").className = "badge bad";
    notice(`实时数据不可用：${error.message}`, true);
    if (error.status === 401) disconnect("令牌无效，请重新连接。");
  } finally { refreshing = false; }
}
function disconnect(message = "已断开。输入有效令牌后可重新连接。") {
  token = ""; generation++; clearInterval(timer); timer = null; $("token").value = ""; $("disconnect").hidden = true; $("refresh").disabled = true;
  $("connection").textContent = "未连接"; $("connection").className = "badge"; clearLive(); experiments = []; renderExperiments();
  $("comparison").hidden = true; $("comparison-rows").replaceChildren(); $("comparison-conditions").textContent = "";
  $("detail").close(); $("detail-body").textContent = ""; notice(message);
  $("event-rows").replaceChildren(); $("event-notice").textContent = "连接后读取事件记录。";
  selectedDiagnosis = null; $("diagnosis-rows").replaceChildren(); $("diagnosis-report").replaceChildren(); $("diagnosis-report").hidden = true; $("diagnosis-notice").textContent = "连接后可提交诊断。";
}
async function refreshEvents() {
  if (!token || eventsRefreshing) return;
  const current = generation;
  eventsRefreshing = true;
  const ruleNames = {collection_unavailable: "采集缺失 / 过期", worker_process_anomaly: "Worker 进程异常", receive_queue_backlog: "接收队列积压", send_queue_backlog: "发送队列积压"};
  try {
    const value = await api("events");
    if (current !== generation) return;
    const {events, detection} = value.data;
    $("event-rows").replaceChildren(...events.map(item => {
      const row = document.createElement("tr"), time = text("span", new Date(item.triggered_at_unix_ms).toLocaleString("zh-CN"));
      time.append(text("small", item.resolved_at_unix_ms == null ? "尚未观测到恢复" : `恢复于 ${new Date(item.resolved_at_unix_ms).toLocaleString("zh-CN")}`));
      const rule = text("span", ruleNames[item.rule] || item.rule);
      rule.append(text("small", `${item.instance}${item.instance === detection.instance ? " · 当前实例" : " · 历史实例"}`));
      const observed = typeof item.observed === "object" ? JSON.stringify(item.observed) : String(item.observed);
      const evidence = text("span", `${observed} / ${item.threshold}`);
      evidence.append(text("small", `触发 ${item.trigger_window_ms} ms · 恢复 ${item.recovery_window_ms} ms`));
      cells(row, [time, rule, item.worker == null ? "实例级" : `${item.worker.worker_index} / PID ${item.worker.pid} / ticks ${item.worker.process_start_ticks}`,
        text("span", item.status === "resolved" ? "已恢复" : "待恢复观测", `badge ${item.status === "resolved" ? "good" : "warn"}`), evidence]);
      return row;
    }));
    $("event-notice").textContent = `${events.length} 条已存储事件 · 检测 ${detection.status} · 存储 ${detection.store_status} · 待写 ${detection.pending_writes}/${detection.capacity}。${detection.backpressure ? "写入积压已暂停状态转换；恢复后重新计时。" : ""}`;
  } catch (error) {
    if (current !== generation) return;
    $("event-rows").replaceChildren(); $("event-notice").textContent = `事件记录不可用：${error.message}。实时监控独立运行。`;
    if (error.status === 401) disconnect("令牌无效，请重新连接。");
  } finally { eventsRefreshing = false; }
}
function renderExperiments() {
  $("experiment-rows").replaceChildren(...experiments.map(item => {
    const row = document.createElement("tr"), name = text("span", item.name);
    name.append(text("small", item.timestamp_utc));
    const detail = text("button", "查看详情"); detail.type = "button";
    detail.addEventListener("click", async () => {
      const current = generation;
      try { const result = await api(`experiments/${item.id}`); if (current !== generation) return; $("detail-title").textContent = item.name; $("detail-body").textContent = JSON.stringify(result.data.report, null, 2); $("detail").showModal(); }
      catch (error) { if (current === generation) $("experiment-notice").textContent = error.message; }
    });
    cells(row, [name, `${item.load.concurrency} / ${item.load.processes}`, fmt(item.result.qps, 2), `${fmt(item.result.latency_ms.p95, 3)}${item.load.latency_mode === "sampled" ? "（抽样）" : ""}`, fmt(item.result.failed + item.result.not_attempted), detail]);
    return row;
  }));
  for (const id of ["baseline", "candidate"]) {
    const previous = $(id).value;
    $(id).replaceChildren(new Option(id === "baseline" ? "选择基准" : "选择候选", ""), ...experiments.map(item => new Option(item.name, item.id)));
    if (experiments.some(item => item.id === previous)) $(id).value = previous;
  }
  $("experiment-notice").textContent = token ? (experiments.length ? `${experiments.length} 条实验记录；可查看详情或选择两次进行对比。` : "暂无实验。先运行压测，生成并导入实验 JSON。") : "连接后读取实验记录。";
}
async function refreshExperiments() {
  if (!token) return;
  const current = generation;
  try { const value = await api("experiments"); if (current !== generation) return; experiments = value.data.experiments; renderExperiments(); }
  catch (error) { if (current !== generation) return; experiments = []; renderExperiments(); $("experiment-notice").textContent = `实验记录不可用：${error.message}。实时监控独立运行。`; }
}
function navigate() {
  const page = Object.hasOwn(descriptions, location.hash.slice(1)) ? location.hash.slice(1) : "overview";
  for (const id of Object.keys(descriptions)) $(id).hidden = id !== page;
  for (const link of document.querySelectorAll("nav a")) { if (link.dataset.page === page) link.setAttribute("aria-current", "page"); else link.removeAttribute("aria-current"); }
  $("page-title").textContent = $("breadcrumb").textContent = descriptions[page][0]; $("page-description").textContent = descriptions[page][1];
  if (page === "experiments") refreshExperiments();
  if (page === "events") refreshEvents();
  if (page === "diagnoses") refreshDiagnoses();
}
$("auth-form").addEventListener("submit", async event => {
  event.preventDefault(); const submitted = $("token").value;
  disconnect(); token = submitted; const current = generation; $("disconnect").hidden = false; $("refresh").disabled = false;
  notice("正在连接监控服务…");
  await refreshLive();
  if (token && current === generation) {
    timer = setInterval(() => { refreshLive(); if (location.hash === "#events") refreshEvents(); if (location.hash === "#diagnoses") refreshDiagnoses(); }, 2000);
    await Promise.all([refreshExperiments(), refreshEvents()]);
  }
});
$("disconnect").addEventListener("click", () => disconnect());
$("refresh").addEventListener("click", () => { refreshLive(); refreshExperiments(); refreshEvents(); refreshDiagnoses(); });
$("compare-form").addEventListener("submit", async event => {
  event.preventDefault(); if (!token) { $("experiment-notice").textContent = "请先连接监控服务。"; return; }
  const current = generation;
  const baseline = $("baseline").value, candidate = $("candidate").value;
  try {
    const value = await api("experiments/compare", {method: "POST", body: JSON.stringify({baseline, candidate})});
    if (current !== generation || baseline !== $("baseline").value || candidate !== $("candidate").value) return;
    $("comparison").hidden = false;
    const d = value.data;
    const conditions = {"/benchmark/load": "压测负载与采样参数", "/benchmark/server": "服务端配置", "/benchmark/system": "操作系统", "/benchmark/python": "Python 版本", "/benchmark/cpu_count": "CPU 数量", "/benchmark/memory_total_mib": "总内存", "/benchmark/git_commit": "代码版本", "/benchmark/git_dirty": "工作区修改状态", "/benchmark/target/host": "目标主机", "/context/environment_id": "实验环境", "/context/binary_sha256": "服务端二进制", "/context/client_sha256": "压测脚本", "/context/server_cpus": "服务端 CPU 绑定", "/context/client_cpus": "客户端 CPU 绑定", "/context/snapshot_enabled": "快照开关", "/context/redis_window_sec": "限流时间窗口", "/context/redis_max_requests": "限流阈值"};
    $("comparison-conditions").textContent = d.same_conditions ? "已记录的运行条件一致；仍需多轮实验排除波动。" : `运行条件有差异：${d.condition_differences.map(key => conditions[key] || "其他运行条件").join("、")}。请结合实验设计解释数值变化。`;
    $("comparison-conditions").className = `notice${d.same_conditions ? "" : " error"}`;
    const names = {qps: "吞吐量 QPS", p95_ms: "P95 延迟 (ms)", mean_latency_ms: "延迟样本均值 (ms)", unsuccessful_percent: "未成功请求占比 (%)"};
    $("comparison-rows").replaceChildren(...Object.entries(names).map(([key, name]) => { const row = document.createElement("tr"), metric = d.metrics[key]; cells(row, [name, fmt(metric.baseline, 3), fmt(metric.candidate, 3), fmt(metric.delta, 3), metric.change_percent == null ? "—" : `${fmt(metric.change_percent, 2)}%`]); return row; }));
  } catch (error) { if (current === generation) { $("comparison").hidden = true; $("experiment-notice").textContent = error.message; } }
});
$("import-file").addEventListener("change", async event => {
  const file = event.target.files[0], current = generation;
  if (!file) return;
  try {
    if (!token) throw new Error("请先连接监控服务。");
    if (file.size > 65536) throw new Error("实验 JSON 不能超过 64 KiB。");
    const body = await file.text();
    JSON.parse(body);
    if (current !== generation) return;
    await api("experiments", {method: "POST", body});
    if (current === generation) await refreshExperiments();
  } catch (error) { if (current === generation) $("experiment-notice").textContent = `导入失败：${error.message}`; }
  finally { event.target.value = ""; }
});
$("close-detail").addEventListener("click", () => $("detail").close());
for (const id of ["baseline", "candidate"]) $(id).addEventListener("change", () => { $("comparison").hidden = true; });
window.addEventListener("hashchange", navigate);
clearLive(); navigate();
