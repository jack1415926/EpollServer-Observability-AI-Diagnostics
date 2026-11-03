# Redis限流脚本缓存与客户端固定成本

2026-11-02完成并保留。用户授权实施[性能待办P2a](PERFORMANCE_ROADMAP.md)：固定线程、CPU与连接池，仅复用限流脚本/窗口参数，使用SCRIPT LOAD与EVALSHA。保持原限流与异常放行语义。功能通过；关闭游戏后独立重测的QPS基本持平，未发现明显吞吐收益。

## 实现与恢复路径

原实现逐请求构造完整Lua字符串和窗口字符串，再执行EVAL。新实现将原脚本逐字节移为静态常量，窗口参数在Worker配置读取后生成一次。

- Worker fork后、业务线程启动前预加载脚本。限流关闭时不预加载。
- 成功加载的SHA通过std::call_once发布给业务线程，正常请求只发EVALSHA。
- 启动预加载失败不使Worker启动失败；首次请求继续尝试加载，失败沿原路径放行。call_once在异常后允许重试，成功后不再修改共享SHA。
- SCRIPT FLUSH、Redis重启等引发NOSCRIPT时，重新SCRIPT LOAD后仅重试一次EVALSHA。脚本内容不变，SHA不变，多线程恢复不修改共享字符串。
- 只有ReplyError的NOSCRIPT错误前缀触发重载。WRONGTYPE、连接中断、超时等继续抛给原异常放行分支，不重试可能已经执行的计数。

原INCR、首次计数EXPIRE、超过阈值才拦截及本地黑名单联动均保持。Redis客户端计时包住本次完整计数调用，包含按需加载/失效恢复；启动预加载不计入请求直方图。连接池仍为每Worker10，网络和业务线程模型不改。

缓存脚本减少传输和客户端构造成本，正常请求仍有一次同步Redis交互；不据此预设吞吐会大幅提升。

本机Redis为8.0.5、redis-plus-plus为1.3.15。已核对安装头文件的script_load/evalsha及ReplyError接口；原脚本为197字节，SHA为5a6ad64f71b5a158dac58e12bc3410e4e3bae10b，与原EVAL脚本逐字节一致。正常命令改为传40字节SHA，不将节省的脚本字节数直接等同于吞吐收益。

## 功能与资源验证

O0/O2构建通过，7项真实O2发送/复用回归通过。原压测/离线统计/私有数据库生命周期22项回归通过；唯一真实端口检查在沙箱外补验，其余21项不重复执行。

新增test_redis_script_live.py连接真实TCP及自建Redis，验证11组行为：

1. Redis未启动时Worker可启动、请求异常放行。
2. Redis后启动时16个并发首次请求只加载一次，所有IP计数均为1。
3. 稳态10次请求只有10次EVALSHA，无EVAL或重新加载；后续请求不刷新已有TTL。
4. 单次清缓存后恰好一次失败EVALSHA、一次加载和一次重试，计数不重复。
5. 清缓存后的320次并发请求计数精确匹配。
6. WRONGTYPE放行，且只尝试一次EVALSHA、不加载脚本。
7. Redis运行中退出后请求沿原策略放行。
8. Redis重启清空缓存后能够恢复；旧池连接可能先沿原策略失败放行。
9. 正常启动预加载脚本。
10. 阈值3时前三次通过、第四次被拦截，2秒窗口到期后计数重新从1开始。
11. 关闭限流不预加载、不执行脚本、不生成限流键。

证据在忽略的artifacts/redis-script-cache-20261102/live-final/。该脚本只对自建Redis执行SCRIPT FLUSH，6379占用即拒绝开始；记录各实例PID/启动身份、端口及清理。首次新增脚本的Redis就绪等待问题与修复见[开发问题记录](DEVELOPMENT_ISSUES.md)。

既有test_redis_timing_live.py复验正常、150ms受控延迟、异常放行、关闭空值及HTTP/诊断读取通过，证据在artifacts/redis-script-cache-20261102/timing-external/。

真实TERM、QUIT、INT及Worker异常退出四路径通过，日志在/tmp/epoll-shutdown-zybjo_41/；各Worker回收、监听释放、私有配置删除。

## 性能方法

冻结原O2 baseline与候选O2，两者放在同一私有配置目录；每Worker120业务线程、4 Worker、服务端/监控CPU 0～3、客户端4～11、每Worker Redis池10、完整监控、200连接及每Worker49～51条、同连接预热及屏障计时保持。Redis关/开分别比较，不将切线程或扩核收益混入本批。

复用原12轮四条件交错顺序，每条件3轮，每轮200万测量和10万预热。只用本批原实现作分母，不与旧批次成绩串接；报告QPS、抽样P95、失败及Worker/Redis CPU。

四条件短预检已完成8万测量及4万预热零失败，目录artifacts/monitor-overhead-implementation_comparison_smoke-86rdtl2x/。复用原真实round-1-experiment.json验证私有MySQL写入/读回；私有数据库管理员SHUTDOWN、等待退出、删除目录，其他测试进程和端口确认退出。

## 首次正式结果（用户后续报告存在游戏负载）

12轮按冻结顺序完成，2400万测量及120万预热零失败，目录artifacts/monitor-overhead-implementation_comparison_formal-jmhx3qlp/。

| Redis限流 | 原实现QPS中位数 | 缓存脚本QPS中位数 | 变化 | 客户端抽样P95：原→新 |
|---|---:|---:|---:|---:|
| 关闭 | 100,579.500 | 110,672.579 | +10.03% | 3.244→3.204 ms（-1.23%） |
| 开启 | 51,267.002 | 53,274.054 | +3.91% | 6.670→6.104 ms（-8.49%） |

**本批不能据此确认稳定的吞吐改善。** 关闭组不经过限流调用路径，其变化不能归因于脚本缓存。原关闭组范围98,312～147,513、新关闭组98,509～143,920；原开启组50,610～68,283、新开启组49,170～59,853，重叠较大。逐轮存在明显时间变化，尤其早期关闭组约14万、后段约10万；未进一步隔离宿主负载、调度或代码布局等影响，不确定唯一原因。保留全部原结果，不追加有利轮次、不与历史批次拼接。

按测量窗口内完整资源采样区间汇总，再取各组三轮中位数：

| 条件 | Worker CPU合计：原→新 | 估算Worker CPU/请求：原→新 | Redis CPU：原→新 |
|---|---:|---:|---:|
| Redis关 | 387.85%→388.97% | 38.516→34.783 µs | 0.20%→0.23% |
| Redis开 | 384.22%→386.67% | 73.903→72.656 µs | 93.26%→89.59% |

CPU百分比100%表示一个逻辑CPU用量，CPU/请求由每轮采样与QPS估算后取中位数。这些是本批观测，不证明脚本缓存独立节省了相应CPU。Redis客户端区间仍合并连接池等待、通信和执行；不据该表直接扩大连接池。各阶段有效窗口桶、样本量、每轮CPU和RSS见[脱敏验收摘要](../evaluation/redis_script_cache_20261102/acceptance.json)。

保留缓存实现及其正确性保护，但不把本批写成已实现稳定3.91%的性能提升。P2a实现与对照结束，下一候选为P2b借用等待/池配比的最小取证，不自动启动调参或有界异步。

## 关闭游戏后的独立重测（2026-11-02）

用户明确补充上一批期间在宿主机打游戏，现已关闭，并要求重新测试。本次按该授权重新执行原12轮；两套O2二进制、压测/采样脚本、监控、真实报告及本机配置哈希均与上一批一致，线程/CPU/池配比不变。不重新构建或重跑已通过的功能回归；游戏状态为用户提供的背景，未独立采集宿主负载。

新目录为artifacts/redis-script-cache-no-game-20261102/monitor-overhead-implementation_comparison_formal-4gytqx96/，2400万测量及120万预热零失败。下表只以本次新基线为分母，旧结果独立保留。

| Redis限流 | 原实现QPS中位数 | 缓存脚本QPS中位数 | 变化 | 客户端抽样P95：原→新 |
|---|---:|---:|---:|---:|
| 关闭 | 146,552.185 | 145,534.953 | -0.69% | 2.297→2.282 ms（-0.65%） |
| 开启 | 70,922.456 | 70,920.864 | -0.002% | 4.678→4.560 ms（-2.52%） |

**本次吞吐基本持平，脚本缓存没有带来明显QPS收益。** 开启组的三组相邻对照分别为+1.19%、+0.46%、-1.73%，方向不一致。P95中位数略降，但三组中也有一组上升；不能宣称所有轮次都改善。

波动较上一批明显收敛。以各配置三轮的(max−min)/min定义范围跨度：

| 条件 | 上一批跨度 | 本次QPS范围 | 本次跨度 |
|---|---:|---:|---:|
| 原版Redis关 | 50.05% | 143,977～148,976 | 3.47% |
| 新版Redis关 | 46.10% | 143,333～150,132 | 4.74% |
| 原版Redis开 | 34.92% | 70,492～72,167 | 2.38% |
| 新版Redis开 | 21.73% | 70,819～71,769 | 1.34% |

结合用户提供的游戏背景，这支持上一批存在宿主负载干扰的解释；没有宿主侧负载/频率记录，不能据两批差异量化游戏的贡献，也不把跨批回升当作代码收益。

本次Redis开启时，Worker CPU合计中位数387.99%→390.91%、估算CPU/请求54.783→55.020 µs、Redis CPU 92.54%→89.94%。这些是同批窗口采样，未隔离借用等待、通信与执行，不能据Redis CPU的小幅变化认定主瓶颈已转移。逐轮资源、桶窗口、相邻对照及旧/新范围见[独立重测摘要](../evaluation/redis_script_cache_retest_20261102/acceptance.json)。

新批独立核验74个测试进程身份、15个去重端口及私有MySQL目录清理；复制源配置已删除，本机配置/冻结输入哈希保持。原业务MySQL PID 2120/start_ticks 1129前后一致、仍监听3306。原29项回归、11组真实行为及四种退出证据沿用原版本，未表述为本次重新执行。

缓存实现继续保留，不再为脚本缓存追加性能轮次。本批当时的下一候选P2b随后已按用户授权完成，见[连接池对照](REDIS_POOL_COMPARISON.md)；用户进一步确认上批大幅波动确实来自宿主游戏负载。本次重测没有产品改动、部署、模型调用或提交推送。

## 清理与交付

独立核验短预检、正式对照及新增/复用联调的123个进程身份、24个去重端口；两套私有MySQL退出后数据目录已删除，私有Redis/TCP/HTTP退出，复制的源配置已删除。本机nginx.conf哈希和两套冻结二进制哈希保持，原业务MySQL仍监听3306；最早联调前未单独记录原MySQL PID，不宣称前后PID比对已完成。

O2最终构建与实测候选逐字节一致，默认O0也已构建。凭据、二进制、依赖及原始日志继续保留在忽略目录，不进入交付文件。本批未部署、重建知识索引、调用模型或重跑无关页面；尚未提交/推送。

## 复现入口

```bash
make -C server
make -C server OPTIMIZE=2
PYTHONPATH=testscript .venv/bin/python -m unittest test_send_queue -v
.venv/bin/python testscript/test_redis_script_live.py --binary server/nginx-o2 --output /path/to/new-evidence
PYTHONPATH=. .venv/bin/python testscript/test_redis_timing_live.py --binary server/nginx-o2 --output /path/to/new-timing-evidence
python3 testscript/test_shutdown.py --binary server/nginx-o2
# 两个冻结二进制放在同一配置目录，含私有nginx.conf；报告参数为已有真实实验结果。
.venv/bin/python testscript/benchmark_monitor_overhead.py --redis-limit-comparison --balanced \
  --balance-tolerance-percent 2 --worker-threads 120 --binary /path/to/baseline \
  --candidate-binary /path/to/candidate --report /path/to/existing-real-report.json
```

只验收本批调用路径，不新增页面、事件规则或诊断优化。P2b连接池、P3异步和其他路线保持独立待办。
