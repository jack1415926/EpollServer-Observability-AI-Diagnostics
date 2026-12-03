"use strict";
const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
class Element {
  constructor(tag) { this.tag = tag; this.children = []; this.textContent = ""; this.hidden = true; this.dataset = {}; }
  append(...items) { this.children.push(...items); }
  replaceChildren(...items) { this.children = items; }
  addEventListener() {}
  get childElementCount() { return this.children.length; }
}
const source = fs.readFileSync("monitor/web/app.js", "utf8");
const render = source.slice(0, source.indexOf("async function refreshDiagnoses"));
const textHelper = source.match(/function text\(tag, value, className\) \{[^\n]+\}/)[0];
function texts(element) { return [element.textContent, ...element.children.flatMap(texts)].filter(Boolean); }
for (const [kind, expected] of [["knowledge", "技术资料回答"], ["experiments", "历史实验分析"], ["clarify", "需要补充信息"], ["out_of_scope", "支持范围提示"], [undefined, "证据不足，无法确定根因。"]]) {
  const target = new Element("article");
  const context = vm.createContext({document: {createElement: tag => new Element(tag)}, generation: 0, $: () => target});
  vm.runInContext(render + textHelper + "\nglobalThis.renderTest=renderDiagnosis;", context);
  const task = {id: "test", status: "succeeded", question: "<img onerror=alert(1)>", report: {
    kind, analysis: {conclusion: "insufficient_evidence", summary: "说明", facts: [], possible_causes: [], unknowns: [], next_steps: []}, evidence: [], limits: []}};
  context.renderTest(task);
  const values = texts(target);
  assert(values.includes(expected));
  assert(values.includes(task.question));
  if (kind) assert(!values.includes("证据不足，无法确定根因。"));
  assert(!values.includes("可能原因"));
  assert(!values.includes("证据与来源"));
}
console.log("PASS: routed report labels, empty sections and legacy report rendering");
{
  const target = new Element("article");
  const context = vm.createContext({document: {createElement: tag => new Element(tag)}, generation: 0, $: () => target});
  vm.runInContext(render + textHelper + "\nglobalThis.renderTest=renderDiagnosis;", context);
  const task = {id: "supported", status: "succeeded", question: "核验", report: {
    kind: "runtime", analysis: {conclusion: "insufficient_evidence", summary: "仍未知",
      facts: [{text: "另一台机器很慢", basis: "user_statement", evidence_ids: ["E1"]}],
      excluded_causes: [{text: "单纯暂停不能解释dead", evidence_ids: ["E2"]}],
      possible_causes: [], unknowns: [], next_steps: []}, evidence: [], limits: []}};
  context.renderTest(task);
  assert(texts(target).includes("可排除的解释"));
  assert(texts(target).some(t => t.startsWith("用户陈述：")));
  task.id = "failure"; task.status = "failed"; task.report.kind = "failure";
  task.report.analysis.facts = []; task.report.analysis.excluded_causes = [];
  context.renderTest(task);
  assert(texts(target).includes("诊断未完成"));
  task.id="observation";task.status="succeeded";task.report.kind="runtime";task.report.answer_mode="observation";
  context.renderTest(task);
  assert(texts(target).includes("取证时的观测"));
  assert(!texts(target).includes("证据不足，无法确定根因。"));
}
console.log("PASS: support provenance, exclusions and failed-run record rendering");
{
  const elements = new Map();
  const document = {createElement: tag => new Element(tag), addEventListener() {},
    createTextNode: value => Object.assign(new Element("text"), {textContent: value}),
    getElementById: id => {
      if (!elements.has(id)) elements.set(id, new Element("div"));
      return elements.get(id);
    }};
  Element.prototype.replaceWith = function () {};
  const paths = [];
  let response;
  const context = vm.createContext({document, Node: Element, AbortSignal, fetch: async path => {
    paths.push(path);
    return response;
  }});
  vm.runInContext(source.slice(0, source.indexOf("function disconnect(")) + "\nglobalThis.renderLiveTest=renderLive;", context);
  const worker = {worker_index: 0, pid: 12, process_start_ticks: 34, status: "stale", metrics: {}, age_ms: 5000,
    resources: {status:"available", cpu_percent:12.5, rss_bytes:1572864, interval_ms:500, sampled_at_unix_ms:1793000000000},
    process_resources: {identity_verified:true,leader_state:"T",threads:4,cpu_user_ticks:12,cpu_system_ticks:3,clock_ticks_per_second:100}};
  const snapshot = {validity:"partial", data:{totals:{},partial_sums:{},master:{},valid_workers:0,expected_workers:1,workers:[worker]}};
  context.renderLiveTest(snapshot);
  let values = texts(elements.get("worker-rows"));
  assert(values.includes("12.5%")); assert(values.includes("1.5 MiB")); assert(values.includes("已过期"));
  assert(values.includes("T")); assert(values.includes("4"));
  assert(values.some(v => v.includes("累计 user/system 12/3 tick")));
  assert(values.some(v => v.includes("CPU 窗口 500 ms")));
  worker.resources.cpu_percent = null; worker.resources.status="partial"; worker.resources.reason="cpu_warming_up";
  context.renderLiveTest(snapshot);
  values = texts(elements.get("worker-rows"));
  assert(!values.includes("0%")); assert(values.includes("CPU 等待第二次采样"));
  worker.resources.cpu_percent = 0;
  context.renderLiveTest(snapshot);
  assert(texts(elements.get("worker-rows")).includes("0%"));
  delete worker.resources;
  context.renderLiveTest(snapshot);
  assert(texts(elements.get("worker-rows")).includes("未采集"));
  worker.requests = {status:"available",reason:"ok",received_total:120,completed_total:110,
    protocol_errors_total:0,completed_per_second:12.5,interval_ms:1000};
  context.renderLiveTest(snapshot);
  values = texts(elements.get("worker-rows"));
  assert(values.includes("120")); assert(values.includes("110")); assert(values.includes("12.5"));
  assert(values.includes("窗口 1,000 ms"));
  worker.requests.completed_per_second = null; worker.requests.reason = "warming_up";
  context.renderLiveTest(snapshot);
  assert(texts(elements.get("worker-rows")).includes("等待第二份快照"));
  worker.requests = {status:"unavailable",reason:"unsupported",received_total:null,completed_total:null};
  context.renderLiveTest(snapshot);
  assert(texts(elements.get("worker-rows")).includes("旧版本未提供"));
  assert(!texts(elements.get("worker-rows")).includes("120"));
  worker.timings = {status:"available",queue_wait:{p95_upper_bound_us:500,window_samples:100,interval_ms:1000},
    processing:{p95_upper_bound_us:null,p95_overflow:true,window_samples:10,interval_ms:1000}};
  context.renderLiveTest(snapshot);
  values = texts(elements.get("worker-rows"));
  assert(values.includes("≤ 0.5 ms"));assert(values.includes("> 1,000 ms"));
  assert(values.includes("n=100 · 1,000 ms"));
  worker.timings.processing = {p95_upper_bound_us:null,window_samples:0,interval_ms:1000};
  context.renderLiveTest(snapshot);
  assert(texts(elements.get("worker-rows")).includes("窗口无有效样本"));
  assert(!texts(elements.get("worker-rows")).includes("> 1,000 ms"));
  worker.timings.redis_rate_limit = {p95_upper_bound_us:10000,window_samples:50,interval_ms:1000};
  context.renderLiveTest(snapshot);
  assert(texts(elements.get("worker-rows")).includes("≤ 10 ms"));
  assert(texts(elements.get("worker-rows")).includes("n=50 · 1,000 ms"));
  for (const [reason,label] of [["disabled","未启用"],["unsupported","旧版本未提供"],["invalid_timings","数据无效"]]) {
    worker.timings.redis_rate_limit = {reason,p95_upper_bound_us:null};
    context.renderLiveTest(snapshot);
    assert(texts(elements.get("worker-rows")).includes(label));
    assert(!texts(elements.get("worker-rows")).includes("≤ 10 ms"));
  }
  snapshot.data.tcp_health = "reachable";
  snapshot.data.tcp_probe = {rtt_ms: 1.25, reason: "ping_ok", checked_at_unix_ms: 1793000000000};
  context.renderLiveTest(snapshot);
  assert(texts(elements.get("tcp-probe")).includes("响应正常"));
  assert(texts(elements.get("tcp-probe")).includes("1.25 ms"));
  snapshot.data.tcp_health = "unreachable";
  snapshot.data.tcp_probe = {rtt_ms: null, reason: "timeout"};
  context.renderLiveTest(snapshot);
  assert(texts(elements.get("tcp-probe")).includes("请求超时"));
  assert(!texts(elements.get("tcp-probe")).includes("1.25 ms"));
  vm.runInContext("clearLive()", context);
  assert.equal(elements.get("tcp-probe").childElementCount, 0);
  console.log("PASS: Worker CPU/RSS, warmup null, zero, stale business and legacy rendering");

  (async () => {
    response = {ok: true, status: 200, json: async () => ({
      validity: "complete", data: {totals: {connections_current: 2}, valid_workers: 1, workers: [worker]}
    })};
    await vm.runInContext('token = "fixture"; refreshLive();', context);
    assert.deepEqual(paths, ["/api/v1/snapshot"]);
    assert.equal(elements.get("connections").textContent, "2");
    assert.equal(elements.get("worker-count").textContent, "1 个 Worker");

    response = {ok: false, status: 503, json: async () => ({
      validity: "unavailable", code: "collection_timeout",
      data: {totals: {connections_current: null}, valid_workers: 0, workers: []}
    })};
    await vm.runInContext("refreshLive()", context);
    assert.deepEqual(paths, ["/api/v1/snapshot", "/api/v1/snapshot"]);
    assert.equal(elements.get("connections").textContent, "—");
    assert.equal(elements.get("worker-count").textContent, "0 个 Worker");
    assert.match(elements.get("notice").textContent, /监控已连接 · 指标不可用/);
    console.log("PASS: one snapshot per refresh, including cache expiry");

    const diagnosisRequests = [];
    context.fetch = async path => {
      diagnosisRequests.push(path);
      if (path.endsWith("/expired"))
        return {ok: false, status: 404, json: async () => ({code: "diagnosis_not_found"})};
      return {ok: true, status: 200, json: async () => ({data: {tasks: [
        {id: "new", question: "有效任务", status: "queued", created_at_unix_ms: 1}
      ]}})};
    };
    await vm.runInContext('selectedDiagnosis = "expired"; refreshDiagnoses()', context);
    assert.equal(elements.get("diagnosis-rows").childElementCount, 1);
    assert.equal(vm.runInContext("selectedDiagnosis", context), null);
    assert.match(elements.get("diagnosis-notice").textContent, /已过期/);
    await vm.runInContext("refreshDiagnoses()", context);
    assert.deepEqual(diagnosisRequests, ["/api/v1/diagnoses", "/api/v1/diagnoses/expired", "/api/v1/diagnoses"]);

    let replyToOlderRequest;
    context.fetch = () => new Promise(resolve => { replyToOlderRequest = resolve; });
    const olderRequest = vm.runInContext('selectedDiagnosis = "new"; refreshDiagnosisDetail("new", generation)', context);
    context.fetch = async () => ({ok: true, status: 200, json: async () => ({
      data: {id: "new", question: "最新任务详情", status: "succeeded", updated_at_unix_ms: 2}
    })});
    await vm.runInContext('refreshDiagnosisDetail("new", generation)', context);
    replyToOlderRequest({ok: false, status: 503, json: async () => ({code: "diagnosis_service_unavailable"})});
    await olderRequest;
    assert.equal(elements.get("diagnosis-report").hidden, false);
    assert(texts(elements.get("diagnosis-report")).includes("最新任务详情"));
  })().catch(error => { console.error(error); process.exitCode = 1; });
}
