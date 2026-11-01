# Redis限流开关对照

2026-11-01。用户授权在Redis客户端调用计时交付后完成一次有限对照，回答同步Redis限流路径在当前负载下的吞吐与延迟成本。本批只改验收入口，不改服务实现、构建、线程数或协议，不进入自动优化循环。

## 冻结方法

- 当前提交ec88148的TCP/CLI/HTTP构建；记录实际二进制、客户端、测试入口和本机配置哈希。
- 4 Worker×120业务线程、每Worker MySQL池16，TCP/HTTP固定CPU 0–3，客户端固定CPU 4–11。私有Redis与监控MySQL沿用原入口继承运行器CPU范围。
- 两组均开启快照、请求/耗时统计和完整Drogon监控；每2秒轮询overview/workers/events。仅RedisRateLimitEnable为0/1，其余配置一致；开启时窗口60秒、阈值1亿，不以拒绝请求为负载目标。
- 200条连接，4 Worker各49～51条，容差±2%；6客户端进程，严格校验8字节Ping，每100次抽样延迟；同一连接预热500次、测量10000次，屏障计时排除建连/预热/收尾，三阶段核验连接归属及逐Worker请求量。
- 冻结六轮顺序：关、开、开、关、关、开，各三轮；每轮200万测量和10万预热，总计1200万测量和60万预热。不中途换序、调参或依据结果追加轮次。
- 两组先各一轮短预检，各2万测量和1万预热，仅验证真实报告读写、开关、计时与清理，不参与正式统计。

## 执行入口

```bash
PYTHONPATH=testscript python3 -m unittest test_monitor_overhead test_process_group test_stage3_lifecycle test_redis_comparison_summary -v
python3 testscript/benchmark_monitor_overhead.py --redis-limit-comparison --balanced \
  --balance-tolerance-percent 2 --smoke --report /absolute/path/to/existing-real-report.json
python3 testscript/benchmark_monitor_overhead.py --redis-limit-comparison --balanced \
  --balance-tolerance-percent 2 --report /absolute/path/to/existing-real-report.json
python3 testscript/summarize_redis_comparison.py /absolute/path/to/completed-formal-directory
```

私有Redis要求6379空闲，原业务MySQL只供既有连接初始化，不写业务数据。私有监控库管理员建表并执行一条既有真实报告写入/读回。退出确认后才能删除私有库数据和临时TCP配置；失败保留目录。旧均衡计时结果继续不导入旧实验schema。

## 统计口径

QPS与客户端抽样P95分别按每条件三轮报告中位数和范围。完整请求及预热数量、逐Worker分配、实际起跑差、二进制/配置哈希及资源退出独立核对。

服务端计时只汇总完整落在测量期内的Worker窗口，按实例/Worker启动身份、快照序号和阶段去重。对所观测窗口的桶计数合并后计算nearest-rank的P50/P95桶上界，不平均各窗口P95，也不将排队/线程处理/Redis调用分位数做加减。HTTP每2秒轮询并未覆盖全部请求，计时样本量另列，不能冒充全量测量请求分布。

CPU与系统资源只纳入完整落在测量期内的0.5秒采样区间，资源文件用UTC起点对齐，HTTP计时用BOOTTIME对齐。Redis关闭时该阶段为disabled/null，不填成0延迟。

这是一组固定负载的路径开关对照，不是容量爬坡或Redis服务端瓶颈证明；Redis开启组包含客户端连接池等待、通信和执行，开关同时改变其间的阻塞/调度成本。既有3.76万QPS属于10月31日构建与批次，不用于计算本次变化。

## 六轮正式结果

| 轮次 | Redis限流 | QPS | 客户端抽样P95 ms |
|---|---|---:|---:|
| 1 | 关 | 61,229.209 | 5.976 |
| 2 | 开 | 39,102.669 | 8.976 |
| 3 | 开 | 38,886.890 | 8.981 |
| 4 | 关 | 60,077.624 | 6.002 |
| 5 | 关 | 59,843.186 | 6.128 |
| 6 | 开 | 38,820.798 | 8.871 |

| 条件 | QPS中位数 | QPS范围 | 抽样P95中位数 ms | 抽样P95范围 ms |
|---|---:|---:|---:|---:|
| 关闭Redis限流 | 60,077.624 | 59,843.186～61,229.209 | 6.002 | 5.976～6.128 |
| 开启Redis限流 | 38,886.890 | 38,820.798～39,102.669 | 8.976 | 8.871～8.981 |

开启Redis限流相对关闭组的QPS中位数下降35.27%，客户端抽样P95上升49.55%。两组各三轮结果范围不重叠；关闭组约6万QPS，开启组约3.89万QPS。1200万次测量与60万次预热均零失败，每轮连接归属/49～51条范围和逐Worker请求量核验通过；客户端起跑差17.168～22.423ms。

## 分阶段耗时与解释

下表为各轮合并有效观测窗口后的P95桶上界；每轮约97万～100万份有效阶段样本，约覆盖一半测量请求，计时缺失为0。累计计数另外核对全部210万次预热加测量请求，Redis关闭时该阶段保持disabled/null。

| 轮次 | 排队P95上界 | 线程处理P95上界 | Redis限流调用P95上界 | 排队/处理观测样本 | Redis观测样本 |
|---|---:|---:|---:|---:|---:|
| 1 | 0.25 ms | 5 ms | 未启用 | 997,214 | 0 |
| 2 | 0.5 ms | 10 ms | 2.5 ms | 976,678 | 976,572 |
| 3 | 0.5 ms | 10 ms | 2.5 ms | 973,349 | 973,396 |
| 4 | 0.25 ms | 5 ms | 未启用 | 992,935 | 0 |
| 5 | 0.25 ms | 5 ms | 未启用 | 997,350 | 0 |
| 6 | 0.5 ms | 10 ms | 1 ms | 978,280 | 978,367 |

开关对照证明同步Redis限流路径在当前配置下有显著吞吐成本。开启后排队P95桶上界由0.25ms变为0.5ms，处理由5ms变为10ms；Redis客户端调用P95上界为1～2.5ms。它是处理区间的子集，不能把两个P95相减得到“剩余时间”，35.27%也是吞吐差异而非Redis耗时占比。

Redis测量期CPU均值约64.48%～64.72%（100%表示一个逻辑CPU），没有据此证明Redis服务端CPU已经满载；差异还包含连接池等待、同步往返和调度。四Worker CPU均值之和约关闭276%～278%、开启308%，服务端限于CPU 0–3；这些是配套资源观测，不另行认定锁、连接池或发送路径为首要瓶颈。固定200连接的闭环客户端也没有测出服务器容量上限。

结论止于：当前3.89万QPS包含Redis同步限流和全部现有监控，关闭该路径后同条件约6万QPS。未改代码取得的开关差异不能表述为已完成代码优化，也不能从旧3.76万与本批3.89万的差额推导版本优化收益。本批不继续调线程、编译参数、限流算法或扩展插桩。

## 验收与资源清理

23项开关/统计/进程组/数据库生命周期回归及2项离线统计正反例通过；两条件短预检共4万测量与2万预热零失败，真实历史报告写入/读回通过。六轮正式执行完成后再次核对冻结输入哈希，TCP/HTTP二进制、压测客户端和本机配置均未变化。

私有Redis、监控MySQL、TCP/Master/Worker、HTTP和客户端均退出；各TCP/HTTP端口、6379及私有MySQL端口60449释放，私有库数据目录和临时TCP配置已删除。原MySQL仍为PID2310、3306监听，本机nginx.conf哈希保持。原始日志和结果保留，不是活动服务资源。

短预检目录为artifacts/monitor-overhead-redis_comparison_smoke-jeblgj_i/，正式目录为artifacts/monitor-overhead-redis_comparison_formal-4juju_4b/；原始产物不入Git。脱敏逐轮结果、来源和哈希见[本批验收记录](../evaluation/redis_rate_limit_comparison_20261101/acceptance.json)。本批仅增加测试入口和离线分析，不修改产品实现，不部署、调用模型或重建索引；本轮测量已结束。
