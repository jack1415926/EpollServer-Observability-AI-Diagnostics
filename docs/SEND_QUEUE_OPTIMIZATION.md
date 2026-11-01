# 发送线程空队列锁交接优化

2026-11-01。用户依据[TCP热点取样](TCP_HOTSPOTS.md)授权一批发送/I/O共享锁优化。只验证一个最小机制，线程数、内存池和Redis算法不变。

## 问题与本批目标

热点取样已经确认多个入口争抢每个Worker的m_ioMutex，业务线程存在大量等待。平均约68个等待线程是旧观察点的数量，没有测单次等待持续多久；发送线程约50%的线程CPU也不代表这些CPU全部耗在锁上。

本批选择先消除空通知带来的无效取锁，实际消息处理的锁边界未改变。按这个局部目标，行为测试和小幅吞吐改善均已达到；按明显提升基础QPS、解决主要锁竞争的目标，仍然不够。下一候选应转向有消息时的持锁范围与交接，而非继续打磨空通知。

## 已保留的快路径

发送线程一次扫描可处理多条队列消息，而每次入队都会sem_post，可能留下队列已经为空的通知。原逻辑每次sem_wait返回都先拿m_ioMutex，再检查队列计数。本候选在拿锁前先读取原有原子m_iSendMsgQueueCount，为0则直接等待下一个通知；计数非0仍执行原来的持锁扫描、身份核验和发送代码，锁内原检查保留。

这是减少空队列无效锁获取，不是拆除连接保护，也没有把sendproc移到锁外。新的入队在增加计数后必有自己的sem_post；如入队发生在快路径检查之后，通知仍会唤醒发送线程。EPOLLOUT继续处理在途部分发送；若还有排队消息，队列计数非0，继续执行原扫描。停机标志检查仍在快路径之前。

## 先验证行为再测性能

新增测试链接实际O2发送线程和连接实现，仅在测试二进制中包装pthread_mutex_lock与sem_wait计数。修改前，1000个空队列通知触发I/O锁获取，断言失败；候选修改后锁获取为0。不是使用替身队列证明“调用过”。

五项原生回归包括：空通知不取I/O锁、突发完整发送、真实socketpair小发送缓冲触发部分发送并经epoll续发、陈旧连接序号消息丢弃、空通知后新任务继续被唤醒。O0/O2均构建通过；真实TCP并发/错误报文、暂停恢复/重启归零、原HTTP/诊断工具读取、Redis正常/受控延迟/异常放行/关闭及四类退出另行验证。

退出验收脚本的端口探针同时改为绑定0.0.0.0，与产品INADDR_ANY一致，避免已知的单地址可绑定、全地址冲突问题。该变更只作用于验收资源选择。

## 冻结对照

- 两个二进制都为保留-g的O2：9ceec8c对应基线，以及仅新增空队列快路径的候选。
- 4 Worker×120业务线程、MySQL池16；TCP/HTTP在CPU 0–3，客户端在CPU 4–11；用户确认宿主机可保持空闲。
- 200连接、6客户端进程、Worker各49～51连接，±2%容差；严格Ping校验、内核超时、每100次延迟抽样。同连接每条预热500次、测量10000次，每轮200万测量和10万预热。
- 既有快照、计数/计时和完整监控均开启，只按条件切换Redis限流开关；阈值1亿不以限流拒绝为目标。
- 四条件先各一轮短预检，正式各三轮共12轮、2400万测量及120万预热。顺序为基线关/候选关/基线开/候选开/候选开/基线开/候选关/基线关/基线关/候选关/基线开/候选开，不按途中数字改代码或追加轮次。
- 仅使用本批基线计算收益，不拿旧批次或gdb取样QPS作分母。没有实际收益则撤回候选，不叠加第二项优化。

## 复现入口

```bash
make -C server OPTIMIZE=2
make -C server
PYTHONPATH=testscript .venv/bin/python -m unittest test_send_queue -v
# 同目录保存两个O2二进制和忽略的私有nginx.conf，防止基线被覆盖
python3 testscript/benchmark_monitor_overhead.py --redis-limit-comparison --balanced \
  --balance-tolerance-percent 2 --binary /path/to/baseline-o2 \
  --candidate-binary /path/to/candidate-o2 --smoke --report /path/to/existing-real-report.json
python3 testscript/benchmark_monitor_overhead.py --redis-limit-comparison --balanced \
  --balance-tolerance-percent 2 --binary /path/to/baseline-o2 \
  --candidate-binary /path/to/candidate-o2 --report /path/to/existing-real-report.json
python3 testscript/summarize_redis_comparison.py /path/to/completed-formal-directory
```

压测入口新增candidate标签以区分同为O2的实现版本，原O0/O2构建对照保留原标签。基线/候选原始二进制、临时配置及日志只保存在artifacts/send-empty-lock-20261101/及本批独立测量目录，不纳入提交。


## 正式结果与保留结论

12轮连续完成，2400万测量与120万预热零失败，冻结的二进制、客户端、构建及配置输入哈希均未变化。保留候选的空队列快路径。

| Redis | 基线O2 QPS中位数 | 候选O2 QPS中位数 | QPS变化 | 客户端抽样P95：基线→候选 |
|---|---:|---:|---:|---:|
| 关闭 | 60,165.380 | 61,724.430 | +2.59% | 6.024→6.029 ms（基本持平） |
| 开启 | 38,714.662 | 40,950.863 | +5.78% | 9.035→8.463 ms（-6.33%） |

基线/候选的QPS范围：Redis关闭为57,919.640～63,808.997 / 57,520.544～62,375.262，开启为37,585.702～40,632.813 / 40,359.956～41,070.043。本批是小幅收益，基础组范围重叠；不称为主要瓶颈突破或容量上限。1000空通知场景的I/O锁获取降为0是原生测试证据，实际有消息时仍在原锁内处理，并非全部发送路径无锁。

计时窗口的P95桶上界仍为：Redis关闭排队0.25ms/线程处理5ms，开启0.5ms/10ms，Redis客户端调用2.5ms。桶粒度没有分辨出客户端抽样P95的细小变化，不做阶段分位数加减。没有重新运行gdb，不能用本轮QPS代替新的锁等待/CPU取样。

## 验收与清理

5项真实发送线程回归、27项压测/统计/进程组/数据库生命周期回归通过；端口用例在沙箱外补验。真实候选完成1200次并发Ping、错误报文、暂停恢复和重启归零，Redis正常/受控延迟/异常放行/关闭及TERM/QUIT/INT/Worker异常退出均通过。原子计数和旧协议行为保留。

四条件短预检共8万测量与4万预热零失败，真实历史报告写入/读回通过。正式批次74个进程身份、26个端口核验已退出/释放，私有MySQL目录和临时TCP配置删除；原MySQL仍监听，本机nginx.conf哈希保持。实际原始目录为artifacts/monitor-overhead-implementation_comparison_formal-qu06zqcw/，脱敏结果及来源哈希见[验收记录](../evaluation/send_empty_queue_20261101/acceptance.json)。原始二进制、配置、日志不纳入提交。

本批产品修改仅一处空队列检查。实际发包仍持有Worker级I/O锁，后续若继续，只针对真实消息处理时的临界区或交接选择一个机制；本批到此结束，不自动追加。
