# 拆锁后的业务线程数量对照

2026-11-02。用户授权执行[性能待办P1](PERFORMANCE_ROADMAP.md)：只调整每Worker业务线程数，不重写线程模型，不修改Redis连接池/限流实现或本机nginx.conf。

## 目标及固定条件

拆锁版本原配置为4 Worker×120业务线程，TCP/监控共享CPU 0～3，客户端使用4～11。线程多可以容纳同步下游等待，也可能增加调度成本；本批通过同二进制对照选择配置，不预设线程越少越好。

- 固定拆锁后的O2二进制，完整监控、200连接、6客户端进程、每Worker49～51条连接及±2%分配、同连接预热与屏障计时。
- Redis关/开分别比较，每Worker Redis池仍为10、MySQL池仍为16；阈值保持原高值，不通过拒绝请求提高成功QPS。
- TCP协议、严格校验、超时、延迟抽样和CPU允许集合不变。原120线程与新配置使用同一批结果作分母，不复用上批性能数当作新基线。

## 测试入口改动

原运行器将ProcMsgRecvWorkThreadCount及客户端结果标签固定为120。本批增加--worker-threads及--thread-counts，让私有配置、context.json、客户端元数据和逐轮结果使用同一个线程数；省略参数继续保持120。

线程对照额外读取每个Worker的/proc状态，核验总线程数为业务线程数＋5（事件、发送、回收、定时器、快照）。短预检真实核验120→125、8→13，不依赖“命令行传了参数”推断配置已生效。

筛选使用独立thread_screen标识、每条件一轮100万测量请求；正式确认使用thread_comparison_formal、四条件各三轮且每轮200万请求。统计器继续拒绝将短结果作为默认三轮正式验收。原构建/监控开销对照入口保持兼容，正式线程对照沿用既有失败续跑与资源退出流程。

## 先验证再筛选

25项线程参数、配置差异、顺序、统计兼容、报告分析和资源生命周期回归通过。其中唯一真实socket端口用例因沙箱EPERM在外部补验，其余24项不重复运行。没有改TCP源码或重新构建产品。

120/8线程×Redis关/开四条件短预检完成8万测量及4万预热零失败，核验真实线程数、已有真实报告写入/读回、计时计数及进程/端口/数据库退出。本批不重跑无关页面、AI或产品发送回归。

## 冻结筛选与选择规则

八轮顺序在执行前冻结为120关、8关、16关、32关、32开、16开、8开、120开。每轮100万测量及10万同连接预热，合计800万测量及80万预热；各组合只测一次，结果仅用于筛选。

选择规则在执行前写入artifacts/thread-counts-20261102/before.json：先要求候选两组抽样P95均不超过筛选基线的105%，再按Redis关/开两组QPS比值的几何平均排名；距最佳分数不超过2%时优先较少线程。若没有合适候选，记录结果并保留120，不为获得收益追加筛选。

只挑一个候选与120确认，冻结12轮顺序沿用原四条件三轮方法，每轮200万测量及10万预热。筛选与确认分别保存，最终结论用正式确认数字；不把挑选候选用过的单轮结果当作独立确认。

## 复现入口

```bash
PYTHONPATH=testscript .venv/bin/python -m unittest test_thread_counts test_monitor_overhead test_redis_comparison_summary test_stage3_lifecycle -v
python3 testscript/benchmark_monitor_overhead.py --redis-limit-comparison --balanced \
  --balance-tolerance-percent 2 --binary /path/to/frozen-nginx-o2 \
  --thread-counts 120 8 --smoke --report /path/to/existing-real-report.json
python3 testscript/benchmark_monitor_overhead.py --redis-limit-comparison --balanced \
  --balance-tolerance-percent 2 --binary /path/to/frozen-nginx-o2 \
  --thread-counts 120 8 16 32 --thread-screen --report /path/to/existing-real-report.json
# 将N替换为筛选选定的唯一候选
python3 testscript/benchmark_monitor_overhead.py --redis-limit-comparison --balanced \
  --balance-tolerance-percent 2 --binary /path/to/frozen-nginx-o2 \
  --thread-counts 120 N --report /path/to/existing-real-report.json
```

## 证据目录

冻结输入与筛选规则位于忽略的artifacts/thread-counts-20261102/；短预检目录为artifacts/monitor-overhead-thread_comparison_smoke-313qxw06/，筛选目录为artifacts/monitor-overhead-thread_screen-mdlegda8/。最终结果见下文。本机配置保持原样，私有配置只作用于测试实例。


## 筛选结果（每组合一轮，仅用于选候选）

| 每Worker业务线程 | Redis关QPS | Redis关P95 | Redis开QPS | Redis开P95 |
|---:|---:|---:|---:|---:|
| 120 | 120,915.096 | 3.004 ms | 60,845.596 | 5.505 ms |
| 8 | 118,546.150 | 2.826 ms | 66,694.825 | 4.229 ms |
| 16 | 108,051.270 | 3.181 ms | 65,666.549 | 5.438 ms |
| 32 | 112,340.928 | 2.924 ms | 63,657.772 | 6.495 ms |

8线程符合两组P95约束，几何平均QPS比值为1.03666；16线程关闭组P95高5.89%，32线程开启组P95高17.98%，均未通过预定筛选约束。因此只选8线程进入确认，不再增加候选。这里不是证明16/32在所有负载下更差，也不把8线程的筛选数字当成正式成绩。

## 正式确认：120与8线程

使用同一O2二进制，按既有顺序完成四条件各三轮。独立确认2400万测量及120万预热零失败，目录为artifacts/monitor-overhead-thread_comparison_formal-0wd353lf/。

| Redis限流 | 120线程QPS中位数 | 8线程QPS中位数 | QPS变化 | 客户端抽样P95：120→8 |
|---|---:|---:|---:|---:|
| 关闭 | 131,665.307 | 120,005.453 | -8.86% | 2.760→2.876 ms（+4.20%） |
| 开启 | 64,775.760 | 68,119.735 | +5.16% | 5.120→4.063 ms（-20.64%） |

关闭组QPS范围为120线程125,169.565～133,388.139、8线程119,236.857～125,168.005；开启组为61,391.689～65,377.965与67,408.730～70,132.388。三轮没有加入筛选样本，也没有拿上一批拆锁成绩作分母。

筛选时8线程关闭组仅低1.96%，正式确认低8.86%。两阶段请求量与测量时窗不同，单轮数据也有波动；这说明筛选只能选候选，不能据此承诺共同收益。没有为缩小差异重复压测或改选择规则。

## CPU、内存与等待分布

以下每轮先选完全处于测量窗口内的资源采样，再对每条件三轮指标取中位数。CPU百分比合计100%表示一个逻辑CPU用量；CPU/请求是采样估计，RSS为四Worker各自测量窗口内峰值之和，不是同时发生的全局峰值。

| 条件 | Worker CPU合计：120→8 | 估算CPU/请求：120→8 | Worker峰值RSS之和：120→8 |
|---|---:|---:|---:|
| Redis关 | 390.89%→383.69% | 29.69→31.48 µs | 123.53→110.39 MiB |
| Redis开 | 385.13%→316.20% | 60.04→46.42 µs | 136.62→112.12 MiB |

业务线程从480个降至32个，减幅93.33%；含辅助线程的Worker线程总数从500个降至52个。Redis开启时，8线程吞吐和P95改善，同时少占约0.69个Worker CPU用量、少约24.50 MiB的上述RSS指标；Redis进程CPU从约91.46%增至98.69%。这些数据适合指导下一批Redis路径分析，但未单独取得服务端脚本/网络栈的周期分解。

窗口直方图显示，Redis开启时120线程的排队P95桶上界为250 µs，8线程为5000 µs；processing由2500～5000 µs降至1000 µs，Redis客户端调用由2500～5000 µs降至1000 µs。减少业务线程并未消除等待，而是让更多请求先在线程池队列等待，进入handler后的耗时更短；整体客户端P95以正式对照为准，不将这些桶上界相加/相减。

本批每Worker Redis池为10，而8业务线程的Ping路径最多有8个业务任务同时调用限流，减少了超过连接池容量的业务并发。计时仍包含借用连接、通信和Redis执行，未独立量出连接池等待占比，不能把全部收益归给某一个下游环节。Redis关闭时8线程每请求CPU成本反而略高，尚未对调度/批量形成的细分成本作取样，不编造唯一根因。

## 配置建议与停止边界

- **Redis开启、本批Ping/限流负载：** 8线程是经过独立确认的候选，吞吐小幅提高，延迟和Worker资源明显改善。对应私有配置为ProcMsgRecvWorkThreadCount = 8。
- **Redis关闭、侧重基础协议吞吐：** 保留120作为已测基准，8线程不是吞吐优化。
- **全局默认：** 不统一替换为8，原运行器默认120及本机nginx.conf（当前120线程、Redis开启）均保持；没有启动长期服务或部署。真实登录/数据库业务的最佳值未验证，不能直接外推。

本批没有找到同时提高两组QPS的统一线程配置，也没有证明全局最优线程数；P1按约定的筛选和一候选确认完成，不追加16/32的正式轮次或扩大候选范围。下一待办仍是P2 Redis客户端/脚本缓存优化，本批不自动实施。

## 清理与交付

短预检、筛选和正式确认的150个进程身份全部核验退出，29个去重测试端口释放；私有MySQL经管理员SHUTDOWN后删除数据目录，私有Redis退出，私有TCP配置及源配置副本删除。原MySQL仍监听3306，本机nginx.conf及产品二进制哈希保持。

脱敏逐轮结果、实际线程数、资源/计时与清理证据见[验收摘要](../evaluation/thread_counts_20261102/acceptance.json)。结果中的optimization/builds是复用旧统计格式的标签，线程对照始终使用同一二进制，不代表构建优化变化。仅测试入口和文档有修改，实验验收结束时未部署、提交/推送或重建索引；其后整理提交的授权见[实施决策](DECISIONS.md)。


## 后续追加：共同配置目标

用户随后希望找到两种模式都接近各自峰值的公共配置，并确认约5%的逐模式取舍。本批旧数据与几何平均选择规则不改写，新增独立筛选、结论及原运行器源码归档位置见[公共配置追加记录](THREAD_COMMON_CONFIGURATION.md)。场景化建议不表示必须在8/120之间切换，也不是全局最优声明。


## Git版本定位

P1运行器及对应回归的准确版本已保留在提交[fe5c3dd](https://github.com/jack1415926/EpollServer-Observability-AI-Diagnostics/commit/fe5c3dd)，其中benchmark_monitor_overhead.py与本批验收记录的SHA-256一致。后续公共配置扩展独立提交，复现P1时应使用对应版本，不能要求旧成绩匹配后续修改后的脚本哈希。
