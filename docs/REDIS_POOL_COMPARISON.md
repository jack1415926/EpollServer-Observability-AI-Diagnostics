# Redis连接池等待诊断与配比筛选

2026-11-02完成。用户确认此前大幅波动来自宿主机游戏负载，认可继续[性能路线P2b](PERFORMANCE_ROADMAP.md)：先区分获取连接和持有连接期间的耗时，再按证据对照少量连接池大小。业务线程固定120，不与线程数量、CPU、限流算法或异步改造混合。池20为本批Redis开启Ping负载的可选配置，默认仍为10。

## 先取证：临时连接池采样

使用原P2a O2二进制和已安装redis-plus-plus 1.3.15的动态符号，临时LD_PRELOAD探针按每业务线程每64次获取采样一次。产品和HTTP指标不增加新插桩。探针拦截实际ConnectionPool::fetch、_wait_for_connection与release，记录：

- fetch入口至返回：获取连接的总时间，包括池锁、条件等待及可能的连接创建/重连。
- _wait_for_connection：池无可借连接时的条件变量等待及醒后重新取得池锁；是fetch的一部分。
- fetch返回至release入口：持有连接期间的客户端调用，包括命令组织、通信、Redis执行及调度等待，不等于Redis服务端执行时间。
- release入口至返回：归还连接及唤醒等待者的时间。

先做2万请求短预检，证明动态接口实际被拦截、取还样本配对、真实报告写入读回及资源退出。随后一轮200万测量及10万预热零失败；诊断样本覆盖Worker生命周期，包含预热，不包装为仅测量窗口的样本。探针存在额外开销，其QPS不作为后续性能对照分母。

四Worker共32,575个样本，10,098个发生池内条件等待，占31.00%。结果如下；P50/P95均为固定桶上界。

| 区间 | 样本均值 | P50上界 | P95上界 |
|---|---:|---:|---:|
| 获取连接总时间 | 240.726 µs | 1 µs | 2,500 µs |
| 其中条件等待 | 239.968 µs | 1 µs | 2,500 µs |
| 持有连接 | 291.593 µs | 250 µs | 1,000 µs |
| 归还连接 | 4.249 µs | 1 µs | 10 µs |

按同一组样本的时间和计算，条件等待占“获取＋持有＋归还”约44.72%，支持继续检查池配比；这不是所有业务请求耗时的44.72%。不能将表中P95相加或相减，也不能从等待比例直接推导吞吐提升幅度。

## 参数化与最小验证

产品新增RedisPoolSize整数配置，缺失或非正数回退10；本机nginx.conf及产品默认保持。仅Worker启动时读取并交给原Redis客户端池，输出实际配置值，不改变原限流、缓存、降级或线程模型。

原benchmark_monitor_overhead.py增加--redis-pool-size、--pool-sizes与--pool-screen，复用原两/三配置顺序、均衡负载、报告导入、失败续跑及资源退出。线程和池同时变化、池/二进制对照混合、非法参数在启动前拒绝。每轮context和结果记录池大小；池对照还按Worker fd归属和/proc/net/tcp核验到127.0.0.1:6379的实际连接数。

30项不同的配置、CLI拒绝、连接归属、旧线程对照兼容、请求量、统计及生命周期回归通过，其中唯一真实端口用例在沙箱外补验。原29项后补1项请求量回归，受影响8项复测不重复计数。O0/O2构建通过。池20和无效值0→10各复验原11组真实限流/脚本/恢复行为通过；既有其他协议/发送/四种退出证据沿用，未重新包装为本批测试。

六条件短预检完成12万测量及6万预热零失败；池4/10/20各Worker实际连接数均匹配，关闭组均为0。短结果不作性能结论。

## 冻结筛选与停止条件

固定同一个参数化O2、4 Worker×120业务线程、服务端/监控CPU 0～3、客户端4～11、完整监控、200连接、每Worker49～51条、同连接预热、屏障计时、协议及限流阈值。Redis关/开都保留。

一次有界筛选顺序：10关、20关、4关、4开、20开、10开，每条件100万测量及10万预热；只在该批内比较。执行前冻结在忽略的artifacts/redis-pool-20261102/experiment-plan.json。

候选须同时满足：开启组QPS至少为池10的102%、P95不超过105%；关闭组QPS不低于95%、P95不超过110%。按开启组QPS排名，距最佳不超过2%时优先较小池；只选一个候选与10独立确认12轮，每轮200万测量及10万预热。没有合格候选则停止并保留10，不扩大候选、不放宽门槛或追加有利轮次。

## 结果

### 筛选结果与请求量偏差

六轮已完成，实际每条件200万测量及10万预热，共1200万测量及60万预热零失败，目录artifacts/redis-pool-20261102/monitor-overhead-pool_screen-zna3sg8p/。原计划为100万/轮；实际命令只识别thread-screen，导致池筛选走正式数量，汇总器据此拒绝。这一偏差不隐藏：原manifest/负载保留、运行器按原哈希归档，清理独立核验后只离线汇总实际2M/轮，不重跑或改写旧结果；修复及新增回归见[问题记录](DEVELOPMENT_ISSUES.md)。

| 每Worker池大小 | Redis关QPS | Redis关P95 | Redis开QPS | Redis开P95 |
|---:|---:|---:|---:|---:|
| 10 | 150,808.619 | 2.261 ms | 70,570.628 | 4.624 ms |
| 20 | 150,873.120 | 2.276 ms | 72,624.673 | 4.472 ms |
| 4 | 150,374.250 | 2.276 ms | 66,957.216 | 5.178 ms |

20相对10在开启组QPS +2.91%、P95 -3.29%，关闭组QPS +0.04%、P95 +0.66%，通过原冻结门槛。4的开启组QPS -5.12%、P95 +11.98%，未通过。只选20进入独立确认，不追加候选，筛选单轮不当作稳定收益。

### 独立确认

10/20四条件各三轮独立完成2400万测量及120万预热零失败，目录artifacts/redis-pool-20261102/monitor-overhead-pool_comparison_formal-ug_84kew/。筛选样本不计入本次中位数，正式负载未加载临时探针。

| Redis限流 | 池10 QPS中位数 | 池20 QPS中位数 | 变化 | 客户端抽样P95：10→20 |
|---|---:|---:|---:|---:|
| 关闭 | 150,786.293 | 150,207.115 | -0.38% | 2.299→2.312 ms（+0.57%） |
| 开启 | 71,436.656 | 73,274.168 | +2.57% | 4.479→4.360 ms（-2.66%） |

开启组池10范围70,442.677～72,607.705、池20为72,851.972～73,732.676，三组相邻对照QPS均改善；关闭组范围146,170～151,786与147,156～151,828，基本持平。增池在本负载下有小幅收益，不将关闭组差异归给Redis路径，也不推断其他负载的最优池大小。

按测量窗口内完整资源区间计算再取三轮中位数：

| Redis限流 | Worker CPU合计：10→20 | 估算Worker CPU/请求：10→20 | Redis CPU：10→20 |
|---|---:|---:|---:|
| 关闭 | 391.70%→393.72% | 26.122→26.237 µs | 0.15%→0.08% |
| 开启 | 389.46%→391.95% | 54.531→53.234 µs | 89.76%→92.07% |

CPU百分比100%表示一个逻辑CPU用量；Worker CPU/请求为采样估计。Redis开启时Worker峰值RSS之和138.211→138.176MiB，基本持平。所有正式Worker实际总线程数均为125，开启组实际Redis连接分别为每Worker10/20，关闭组为0。

没有另跑20池的插桩诊断，因此不宣称已测出调整后条件等待下降到多少。已有诊断证明存在池内等待；本次只证明扩大到20带来约2.6%的同批小幅吞吐改善，不证明等待占比可以直接转化为吞吐收益或主瓶颈已经转移。

## 配置取舍与清理

Redis开启、120业务线程及本批Ping负载可使用RedisPoolSize = 20；配置可选能力保留，产品默认及本机nginx.conf仍为10。池4不推荐，不追加更多值；登录、注册或数据库业务最优池大小未验证，不能统一替换默认或据此评判全局最优。P2b本批完成，下一候选为P3有界异步/流水线，先定义准入、结果对应、顺序、背压与超时，不在本批直接重构。

独立核验诊断、短预检、筛选、确认及两次联调的182个进程身份、33个去重端口，五套私有MySQL退出后数据目录删除；私有Redis/TCP/HTTP及复制配置退出/清理。原MySQL PID 2120/start_ticks 1129保持并监听3306，本机配置哈希保持，原P2a诊断二进制未变，最终O2与本批实测参数化二进制一致。

完整逐轮资源、计时窗口、实际连接数、筛选偏差和源哈希见[脱敏验收摘要](../evaluation/redis_pool_20261102/acceptance.json)。[临时诊断源码](../evaluation/redis_pool_20261102/diagnostic_source/README.md)已归档；筛选原运行器按manifest哈希保存在忽略的artifacts/redis-pool-20261102/runner-screen.py。凭据、二进制、依赖和原始日志不进入提交；未部署、调用模型、重建索引或提交推送。

## 复现入口

```bash
make -C server OPTIMIZE=2
PYTHONPATH=testscript .venv/bin/python -m unittest test_redis_pool test_thread_counts \
  test_monitor_overhead test_redis_comparison_summary test_stage3_lifecycle -v
.venv/bin/python testscript/test_redis_script_live.py --binary server/nginx-o2 \
  --pool-size 20 --output /path/to/new-live-evidence
.venv/bin/python testscript/benchmark_monitor_overhead.py --redis-limit-comparison --balanced \
  --balance-tolerance-percent 2 --binary /path/to/frozen-nginx-pool-o2 \
  --worker-threads 120 --pool-sizes 10 20 4 --pool-screen \
  --report /path/to/existing-real-report.json
# 仅在筛选选出候选N后独立确认，不带--pool-screen：
.venv/bin/python testscript/benchmark_monitor_overhead.py --redis-limit-comparison --balanced \
  --balance-tolerance-percent 2 --binary /path/to/frozen-nginx-pool-o2 \
  --worker-threads 120 --pool-sizes 10 N --report /path/to/existing-real-report.json
```

冻结二进制旁应准备权限600的私有nginx.conf；全部测试进程退出后删除复制配置。正式测量不加载临时探针，诊断、筛选及确认结果独立保存；不启动P3、模型调用、索引重建或部署。
