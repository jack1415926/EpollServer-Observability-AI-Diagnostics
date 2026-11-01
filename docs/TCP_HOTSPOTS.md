# O2 TCP基础路径热点取样

2026-11-01。用户授权固定O2、关闭Redis，做一轮有界负载并定位CPU、锁等待和调度热点。本批只取证和确定一个优化目标，不改线程数、锁、队列、分配器或Redis逻辑，不为约12%的历史波动重测。

## 方法与实际范围

用户确认宿主机空闲。使用冻结的server/nginx-o2（SHA-256 b161bc20…），4 Worker×120业务线程、MySQL池16；TCP固定CPU 0–3，客户端与采样器CPU 4–11。开启既有Worker快照/计数/计时，Redis限流关闭。仅启动私有TCP，沿用业务MySQL完成连接初始化，业务负载全部为8字节Ping，不写业务数据。

本机perf_event_paranoid=4，perf短探针被拒绝；sudo需要交互认证。本批不修改全局安全设置。gdb直接启动TCP并跟踪全部fork子进程，使用外部线程栈、/proc线程CPU/上下文切换计数和futex等待地址，未增加产品插桩。独立进程附加探针不可用的记录保留，没有使用它采样原服务。

200连接、6客户端进程，Worker连接范围49～51；每连接预热500次、测量10000次。实际完成200万测量和10万预热，全部成功；收发协议严格校验，调试器场景的socket超时为15秒。运行上限120秒、栈快照上限8次，没有追加轮次。

实际采集8次栈快照、106个完整测量期内的非暂停线程观察点；CPU计数仅使用不跨调试器暂停的区间，共28.090秒。调试器暂停合计1.667秒，线程CPU使用率按100%为一个逻辑CPU，角色值合计四Worker。线程CPU数据不是perf函数周期分布，futex计数是等待驻留样本，不是加锁次数或精确耗时。正常接收条件变量空闲等待单列。该轮QPS和最大延迟受外部调试影响，仅保存为诊断上下文，不纳入正式性能成绩或O2收益对照。

## 结果与热点排序

| 优先级 | 观察 | 工程判断 |
|---|---|---|
| 1 | 非暂停观察点平均67.61个业务线程在等各自Worker的m_ioMutex；业务等待样本7167，接收队列互斥锁等待仅4 | Worker级I/O共享锁竞争是明确的基础路径热点 |
| 2 | 四个发送线程占所观察Worker线程CPU的50.23%，发送线程自身CPU中96.60%为系统态 | 发送、通知及锁交接是优先检查的路径；不能把系统态全部归给某一个调用 |
| 3 | 事件循环占16.80%线程CPU，业务线程合计32.98%；大多数业务线程正常空闲 | 增加业务线程不直接解决已观察的串行入口；暂不调线程数或引入内存池 |

这里的约68个业务线程是等待数量的采样均值，不能表述为每次请求都长时间等待；未测出单次锁等待时长。发送线程约50%的线程CPU包括系统态发送、通知和同步成本，不能全部归因于锁竞争。共享锁竞争本身则由等待地址和多个入口的调用栈共同确认。

正常空闲条件变量等待共有42913个业务线程驻留样本，未算成互斥锁竞争。栈快照另外取得372个与m_ioMutex地址精确匹配的等待样本：分发入口309、msgSend入队35、发送线程6、事件循环18、统计输出4。四Worker的虚拟地址相同但属于各自进程，不是一把跨进程锁。

典型栈为：

```text
futex_wait → pthread_mutex_lock → std::recursive_mutex::lock
  → CLogicSocket::threadRecvProcFunc → CThreadPool::ThreadFunc

futex_wait → pthread_mutex_lock → std::recursive_mutex::lock
  → CSocekt::msgSend → SendNoBodyPkgToClient → _HandlePing

futex_wait → pthread_mutex_lock → std::recursive_mutex::lock
  → CSocekt::ngx_epoll_process_events
```

源码核对：msgSend在整个发送入队期间持有m_ioMutex；事件线程持锁处理整批epoll事件；发送线程持锁遍历发送队列并调用sendproc。这些入口与实际等待栈对应，见server/net/ngx_c_socket.cxx及server/logic/ngx_c_slogic.cxx。

8次取样中四个发送线程的32份栈，26份位于信号量等待、6份位于I/O锁等待。这证明存在唤醒/锁交接路径，尚未把发送线程的系统态CPU拆分到sem_wait、futex和send，也未测出哪个线程持锁时间最长。分配器没有取得同等级的热点证据，本批不把它列为优先修改项。

## 单个优化目标

下一批只围绕发送/I/O路径，减少Worker级m_ioMutex的跨线程交接与占用，优先审阅发送通知、批处理和临界区边界。不能直接删除保护：必须保留连接身份/序号核验、关闭及复用、部分发送和停机排空行为。先选一个最小机制改动，用相同O2负载验证，再观察收益是否传递到Redis开启组；不同时调线程、内存分配或Redis算法。本批未实施该优化。

## 复现与验证

```bash
# 已有O2构建；本轮不重新编译
.venv/bin/python testscript/profile_tcp_hotspots.py --preflight --output /absolute/path/to/new-preflight
.venv/bin/python testscript/profile_tcp_hotspots.py --output /absolute/path/to/new-profile
python3 testscript/summarize_tcp_hotspots.py /absolute/path/to/completed-profile
PYTHONPATH=testscript .venv/bin/python -m unittest test_tcp_hotspots -v
```

预检先验证10次Ping、5个调试目标、锁地址及退出。发现gdb在首个Worker退出后会暂停剩余目标，已补选择Master并继续全部目标；最初预检在超时后由gdb退出清理，记录保留。首个负载尝试因上下文缺tcp_port在发请求前拒绝，补齐与现有均衡客户端的契约后，完成唯一一轮实际负载；未重复已有请求测量。

最终预检及实际负载均确认Master/Worker和gdb/客户端退出，端口释放，临时TCP配置删除；证据目录保留。本机nginx.conf与O2二进制哈希保持，原MySQL继续运行。原始目录为artifacts/tcp-hotspots-final-20261101/，脱敏结论、来源与哈希见[验收记录](../evaluation/tcp_hotspots_20261101/acceptance.json)。本批无产品实现变更、部署、模型调用或知识索引重建。


## 后续小批交付

已完成并保留发送线程空队列快路径：1000个空通知的原生用例不再获取m_ioMutex，实际非空队列仍走原持锁发送。基线/候选同为O2的12轮对照完成2400万测量与120万预热零失败，Redis关闭/开启QPS中位数分别提升2.59%/5.78%。这是首个小幅改进，没有据此改写本页的旧CPU/等待样本；详细范围见[发送优化](SEND_QUEUE_OPTIMIZATION.md)。

本次空通知优化达到局部目标，但不等于解决了本页确认的主要竞争：实际发送扫描、事件处理和业务入口仍使用同一Worker锁。下一候选聚焦真实消息处理期间的持锁范围和跨线程交接，旧CPU/等待数据继续保留原取样版本。
