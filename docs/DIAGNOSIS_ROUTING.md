# 按问题路由与最小取证

后续更新：T11/T12已加入必要契约闭包、明确读取纠偏、原文实验角色绑定、普通观测回答、支持定位及复现/拒绝记录；见[当前交付](DIAGNOSIS_EVIDENCE_POLICY.md)。以下“遗漏后不能补文档”等内容描述本次路由初版；当前只补固定资料，不自动增加未选运行端点。

2026-10-26，按用户要求修复“所有问题先读健康、Worker、事件、实验，再检索文档”。原KBrag的service/tech分类用于客服与产品手册，当前实现没有导入其业务分类、产品路由、qid或会话逻辑。本批独立实现诊断领域路由，不修改检索排名参数。

## 当前流程

```text
完整问题 → Responses JSON Schema分类 → Pydantic与后端取证规则
  技术知识 → 文档查询 → 知识回答
  当前故障 → 选中的指标/事件/日志，按需文档 → 受限工具循环 → 分析报告
  实验分析 → 指定两条实验对比，或最近实验列表，按需文档 → 分析报告
  范围外   → 范围提示，不取证
  信息不足 → 请求补充信息，不取证
```

路由模型只看到用户问题，不预读监控、日志、实验或知识库。由QuestionRoute约束intent、runtime_sources、search_query、clarification、experiment_action及比较UUID。完整问题进入分类，检索query由路由保留关键条件且最多500字符，替代简单截取前500字符。

| 路由 | 允许的初始读取 | 后续执行与回答 |
|---|---|---|
| knowledge | 必须有文档query；不能选择运行来源 | 直接检索后回答，不运行取证Agent；KnowledgeAnswer不要求结论、可能原因或非空unknowns/next_steps |
| runtime | 至少一个必要来源：health/workers/events/logs；可选文档query | 只向Agent暴露本题已选来源及已选文档工具，实际派发再次检查；最多原两轮/每轮四个请求 |
| experiments | list读最近实验，compare读明确的两条UUID；可选文档 | 不读当前指标或日志，不跑额外取证循环；使用原分析契约，历史记录不表示当前状态 |
| out_of_scope | 无 | 固定范围提示，不复制电商客服业务，也不再额外生成故障报告 |
| clarify | 无 | 展示简明补充请求；错误分类schema/规则冲突也转此路径 |

路由失败不能退回全量采集。模型输出违反路由schema或规则时返回clarify、status=invalid_route；API认证/网络等失败则保持任务失败语义，不编造分类或调用全部工具。

取证采用工具列表过滤和后台派发双重限制，模型自称另一路由或请求隐藏工具都不能扩大访问。一次任务中，同工具同参数复用已有结果和E编号，避免“初始已读日志，模型又读一遍”；不延长证据时间戳，也不在任务之间共享缓存。报告陈述已取得证据时点，不能把缓存当成后续实时变化的证明。

## 实验身份和澄清

比较时baseline/candidate按用户语义由路由提取，后台核对它们与问题中的两条UUID完全一致；不能编造ID或擅自取最近两条。没有两条明确ID、路由ID不匹配时先澄清。未指明角色时按问题顺序第一条作基准、第二条作候选；用户明确“候选在前、基准在后”时保留角色，不按出现顺序颠倒。中文紧邻UUID也可识别，避免正则word boundary把中文当字母导致漏匹配。

路由初版支持最近 100 条列表和两个 UUID 的比较。后续加入按一个 UUID 读取实验详情，当前入口见[阶段 5](STAGE_5_DIAGNOSIS.md#2026-10-29main整合入口)。时间过滤和相似检索仍未实现。跨当前故障与历史对比、缺少明确目标等请求，分类需保守澄清或明确选择一个受支持任务，不暗中查询全部资料。

## 输出与兼容性

外层报告保留schema_version=1，增加kind与routing。运行/实验分析沿用Analysis；技术回答经KnowledgeAnswer校验后组装兼容字段（conclusion=knowledge_answer、possible_causes=[]），空的未知项/步骤不强制填写。范围外与澄清结果由后端组装，不制造事实或证据。所有实际事实和假设仍核验引用存在；无证据时生成schema把facts/possible_causes上限设为0，避免空enum无效，也不允许假引用。

网页按kind展示技术资料回答、历史实验分析、需要补充信息或支持范围提示，空章节不显示；旧报告没有kind时继续使用原故障结论提示。知识题不会再出现“证据不足，无法确定根因”的固定横幅。知识、实验和无取证任务不再标成当前监控实例来源。数据库仍保存JSON，无表结构迁移；任务接纳/存储、鉴权、并发数、总期限保持不变。“不读运行来源”不表示绕过任务表持久化。

## 验证与证据

后续已补齐新版真实HTTP/模型/MySQL五类任务、重启查询和浏览器验证，并定位沙箱退出阻塞，见[验证核对](#2026-10-26-路由上线前验证)。下述记录仍对应最初路由批次，不代表后续未进行联调。

最小回归先在旧代码失败：真实diagnose→Tools→HTTP替身路径中，问“epoll原理”触发了health读取。修复后同一测试通过，且文档retriever只收到一次有针对性的query。

```bash
.venv/bin/python -m unittest testscript.test_diagnosis.AgentTests \
  testscript.test_diagnosis.ProviderTests testscript.test_diagnosis.RetrievalTests \
  testscript.test_diagnosis_evaluation testscript.test_diagnosis_structured \
  testscript.test_diagnosis_responses testscript.test_diagnosis_routing -v
node testscript/test_diagnosis_render.js
node --check monitor/web/app.js
make -C monitor http
# 真实分类模型；完整路径使用固定工具回放，不访问运行中的服务或业务库
.venv/bin/python -m diagnosis.evaluate_routing --cases evaluation/routing_v2/cases.json \
  --output artifacts/diagnosis-routing-new-run
```

31项Python针对性测试通过，包含六项路由测试（其中子场景覆盖范围外、澄清、非法分类、缺少实验ID和分类API失败），并保留真实Agent预算/引用回归。Node运行生产renderDiagnosis代码核验新/旧报告、空章节和文本渲染；这不是浏览器/可访问性认证。HTTP重新嵌入页面资源并通过原Make构建。

首轮12题分类符合预期、5条完整回放通过；补充实验角色绑定与任务内重复读取复用后，当前版本13题全部符合预期、6条完整回放通过。该题集为本项目助手编写的开发验收，没有独立保留集，不声称通用分类准确率100%。完整工具数据均为合成契约回放，不称为真实CPU/DB或故障注入。

当前回放的实际读取：K1仅search_technical_docs；R2仅read_server_logs（重复请求复用）；E1/E3仅compare_experiments且基准/候选一致；O1/C1没有工具读取、只发生分类调用。分类本身增加一次模型请求，本轮不据此承诺总体成本或延迟降低。路由可能误分、遗漏所需来源；后端只提供本题选中的工具，遗漏需要说明缺证据或新问题重新分类，不自动扩权。语义支持正确性仍需独立评测。

首轮证据在artifacts/diagnosis-routing-v1；当前结果、调用用量、代码/题集/索引哈希在artifacts/diagnosis-routing-v2。版本化题集、manifest和脱敏取证核验在evaluation/routing_v2；原始报告不纳入Git。测量时索引已归档该证据目录，文档更新后再更新当前知识索引，不把新索引算成这次测量。

同类排查覆盖diagnose唯一入口、service实际调用方、Tools派发、ReplayTools替身、所有Provider测试替身、报告schema、评测工具及网页渲染。未修改原KBrag、TCP服务、业务数据或本机nginx.conf，没有新增常驻测试实例，无目录清理需求。未重跑原24题诊断质量基线、性能负载、数据库持久化/浏览器联调或已知不稳定的服务生命周期用例；未部署、提交或推送。

## 2026-10-26 路由上线前验证

2026-10-26，针对“修改后是否实际测试”的核对。下述运行发生在上次暂停前；恢复后只核验已有证据和哈希、补齐记录，没有新增模型或Embedding调用。功能通过与诊断质量达标分开判断。

### 实际验证

| 修改或边界 | 已完成的验证 | 限制 |
|---|---|---|
| 路由、结构输出、Agent、评测和任务服务 | 37项合并Python回归，3.415秒，OK，包括原6项ServiceTests | 沙箱外运行；测试替身验证工程行为，不是37次真实故障诊断 |
| Responses兼容与分类 | 前批4次真实报告首次校验通过；13题真实分类、6条固定工具回放通过 | Chat的json_schema 400已适配；仍有服务端schema违约反例，保留后端校验；开发题集不是通用准确率 |
| 五类真实任务 | Drogon→Python→真实模型/检索→私有MySQL；逐条精确SQL读回；重启后五条报告保持一致 | knowledge只取文档，runtime只取workers，experiments只取实验列表，范围外/澄清无证据；不是仅重放已有报告 |
| 实际浏览器 | 查看五类报告，提交并完成一条新的null与0知识问题 | 知识回答不显示固定根因提示；范围外/澄清不显示空章节 |
| 宽度与自动可访问性 | 桌面1280px及窄屏390px无横向溢出；窄屏axe 4.12.1：27项通过、0违规、0待检查 | 仅本次诊断页面状态，不代表全站WCAG认证；截图和窄屏JSON已保存 |
| 生命周期 | 私有MySQL预检通过；管理员SHUTDOWN、等待退出后删除数据；测试Python/HTTP与浏览器已退出 | 原有MySQL身份核验通过，业务数据及本机nginx.conf未改 |

真实链路五条任务耗时29.9秒，不用于承诺延迟或成本降低。该次为`--smoke --routing`，未启动TCP实例，Worker数据为不可用场景；没有复测真实Worker暂停/恢复或完整故障隔离。脚本通用输出“fault isolation”不能扩大本次验收范围。

浏览器新增任务ID为`e4af84cb-01c6-426d-994d-dcad7bce7c51`。用户暂停中断后续检查，未取得它的独立API/SQL读回证据，也未在本轮重验折叠状态跨轮询保持、断开按钮清空。旧版通过结果不算新版复测。

### 服务单测退出挂起

沙箱内有界执行超时返回124。最小探针记录asyncio唤醒写入`PermissionError errno=1`，主线程停在selector与Runner.close。未修改的原6项ServiceTests在沙箱外3.196秒通过，随后包含它们的37项合并回归也正常退出。当前复现支持沙箱限制阻断跨线程唤醒，不据此认定生产服务存在已确认的取消竞态；没有给生产代码添加绕过逻辑。

此前漏测原因是未区分断言通过和运行器退出，也未保存唤醒错误。同类范围核对lifespan取消/gather、worker执行/保存和异步测试清理。一次宿主机通过不能排除所有生产退出风险；本次消除的是已复现环境下的阻塞疑点。

### 证据及复现

- `artifacts/verification-audit/combined-host.log`：37项回归；`service-tests-host.log`：原6项服务测试；`wakeup-sandbox.log`：EPERM与退出栈。
- `artifacts/stage3-live-q39lgjmv/`：私有数据库生命周期预检。
- `artifacts/stage5-live-6gv7zb5l/`：五类真实报告、manifest、服务退出日志、浏览器截图、narrow-layout.json及a11y-narrow.json。
- 联调manifest的10个源文件/二进制/索引哈希在恢复时全部匹配当前文件；文档修改不回写历史manifest。原始证据留在忽略目录。

无付费调用的回归入口（服务测试需要允许asyncio本地唤醒的执行环境）：

```bash
timeout --signal=TERM --kill-after=2s 30s .venv/bin/python -m unittest \
  testscript.test_diagnosis testscript.test_diagnosis_evaluation \
  testscript.test_diagnosis_structured testscript.test_diagnosis_responses \
  testscript.test_diagnosis_routing -v
node testscript/test_diagnosis_render.js
```

需要远端配额的真实链路入口，配额恢复后按需运行；`--hold`仅用于交互式PTY浏览器验收：

```bash
.venv/bin/python testscript/test_stage3_live.py --database-only
.venv/bin/python testscript/test_stage5_live.py --smoke --routing --hold
```
