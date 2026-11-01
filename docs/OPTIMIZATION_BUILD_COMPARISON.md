# O0与O2构建对照

2026-11-01。用户要求登记“提高基础QPS”和“提高Redis开启时QPS”两条待办，本批仅补-O2构建并比较；不调整线程数、锁、内存分配或Redis实现。

## 构建与对象隔离

```bash
make -C server                 # -O0，保留-g，server/nginx
make -C server OPTIMIZE=2      # -O2，保留-g，server/nginx-o2
```

默认构建保持O0行为，O2提供独立对象/依赖目录app/link_obj-o2、app/dep-o2及二进制nginx-o2。两种构建的Make参数只支持OPTIMIZE=0或2；切换不混用对象，common.mk/config.mk变化触发受影响对象重建。不改变既有DEBUG开关的含义，不通过去掉断言或协议检查取得收益。新增输出已忽略，不纳入Git；make clean覆盖两套生成文件。

最小真实Make测试使用编译器__OPTIMIZE__宏区分O0/O2，核对切换时原对象不变、只编译对象的目录不意外链接、配置依赖改变触发重编译。O2完整TCP构建完成后再验证错误报文、快照计数/耗时、Redis异常放行和四种退出路径。

## 冻结比较方法

沿用[Redis开关对照](REDIS_RATE_LIMIT_COMPARISON.md)的CPU、4 Worker×120线程、200连接、6客户端进程、±2%连接范围、严格协议校验及内核超时。两套二进制均启用全部现有快照/计时、完整监控及每2秒HTTP轮询；差异只为编译优化等级与Redis限流开关。监控二进制不变，业务源文件不变。

每连接同连接预热500次、正式测量10000次，每轮200万测量与10万预热。四条件各三轮，共2400万测量和120万预热，顺序冻结为：

1. O0 / Redis关
2. O2 / Redis关
3. O0 / Redis开
4. O2 / Redis开
5. O2 / Redis开
6. O0 / Redis开
7. O2 / Redis关
8. O0 / Redis关
9. O0 / Redis关
10. O2 / Redis关
11. O0 / Redis开
12. O2 / Redis开

正式前四条件各一轮短预检，共8万测量和4万预热，只检查链路与清理。不中途换序、调参、追加轮次，不直接拿上批6万/3.89万作新构建的性能分母；本批重新测O0。

```bash
PYTHONPATH=testscript python3 -m unittest test_optimization_build test_monitor_overhead test_redis_comparison_summary -v
python3 testscript/benchmark_monitor_overhead.py --redis-limit-comparison --balanced \
  --balance-tolerance-percent 2 --o2-binary server/nginx-o2 --smoke \
  --report /absolute/path/to/existing-real-report.json
python3 testscript/benchmark_monitor_overhead.py --redis-limit-comparison --balanced \
  --balance-tolerance-percent 2 --o2-binary server/nginx-o2 \
  --report /absolute/path/to/existing-real-report.json
python3 testscript/summarize_redis_comparison.py /absolute/path/to/completed-formal-directory
```

比较每条件QPS与客户端抽样P95的中位数和范围，并分别计算Redis关闭/开启时O2相对O0的变化。服务端计时只合并完整落在测量期内、按身份/序号去重的观测窗口，沿用桶上界及覆盖边界，不做阶段P95加减。所有测量要求零失败及可核验退出，资源生命周期沿用私有Redis/MySQL和独立TCP/HTTP入口。完成本批后更新A1状态；线程/锁及Redis实现优化继续只保留待办。

## 版本核验与中止记录

初次O2构建与重建的链接对象顺序不同，造成二进制哈希变化；已将LINK_OBJ排序去重，并以真实Make回归验证首次链接与重链接哈希一致。依赖生成命令同时限制为只传C++源文件，避免把新增Make配置依赖当作编译输入。

第一次正式启动前的Python哈希断言失败，但同一shell里换行排列的压测命令仍被执行。本次验收命令组织有误，已核验运行器PID24944并发送SIGINT，原退出栈清理了进程、端口、私有数据库目录和临时配置。该目录artifacts/monitor-overhead-optimization_comparison_formal-87jje_sw/保留4轮完整及1轮中断记录，全部排除正式统计，不据其中结果修改参数或顺序。

最终二进制再次通过真实协议错误/重启、Redis正常/延迟/异常放行/关闭及四种退出路径，哈希保存于artifacts/o2-final-preflight-version.json。此后不再重建，前置检查与正式启动以成功条件衔接。重新冻结的正式目录为artifacts/monitor-overhead-optimization_comparison_formal-8oup0iih/，仅统计该目录的完整12轮；编译日志和52份源文件/构建文件哈希另存build-provenance.json。

## 第7轮启动失败与按序续跑

正式目录的第1～6轮已完整完成；第7轮尚未进入负载时，TCP启动报EADDRINUSE。原端口探针只绑定127.0.0.1，而TCP监听INADDR_ANY；受控socket回归能复现“127.0.0.1可绑定，同一端口在其他本地地址已占用，INADDR_ANY绑定失败”。当次旧配置按退出流程删除，未记录冲突端口及占用者，因此不能确认具体占用进程。

验收入口改为检查0.0.0.0，并从18080～18179选择隔离测试端口，避开本机32768～60999的临时端口范围；启动前另存端口及二进制哈希。不修改服务监听、负载、CPU或协议。失败目录重命名为07-O2-redis_off-startup-failed，保留现场；第1～6轮不重测。

续跑先检查冻结的两套二进制、监控、客户端及构建输入、六轮结果和退出记录，再按原第7～12轮顺序完成。私有Redis与监控MySQL在第6/7轮之间重建，相关环境中断和依赖重建是本批限制；每个构建在Redis开/关条件中的前后段轮数一致，不将其描述为连续不中断的12轮。原manifest.json/owned-services.json及修复前测试源码保留，续跑使用独立manifest、服务身份和数据库证据目录。

续跑首个启动尝试曾因原database证据目录已存在，在负载前退出；已改用resume-database，不覆盖已有数据库证据，也未重复已完成请求测量。


续跑时原入口还复用了批次redis.log，前段Redis生命周期日志被覆盖，不能恢复；按轮负载、HTTP、资源、上下文及原服务身份记录完整保留。当前续跑日志已单独归档为resume-redis.log，入口已改为续跑专用追加日志，并拒绝覆盖已有续跑服务身份记录。该缺口不改变12轮请求结果，但属于本批日志追溯限制。


## 正式结果

仅以下12轮进入统计：

| 轮次 | 构建 | Redis | QPS | 客户端抽样P95 ms |
|---|---|---|---:|---:|
| 1 | O0 | 关 | 54,040.086 | 6.711 |
| 2 | O2 | 关 | 57,661.722 | 6.312 |
| 3 | O0 | 开 | 34,467.690 | 10.105 |
| 4 | O2 | 开 | 37,588.454 | 9.315 |
| 5 | O2 | 开 | 36,909.057 | 9.407 |
| 6 | O0 | 开 | 33,500.234 | 10.441 |
| 7 | O2 | 关 | 57,526.162 | 6.375 |
| 8 | O0 | 关 | 53,112.566 | 6.877 |
| 9 | O0 | 关 | 52,302.883 | 6.957 |
| 10 | O2 | 关 | 57,713.761 | 6.298 |
| 11 | O0 | 开 | 34,227.526 | 10.159 |
| 12 | O2 | 开 | 36,826.281 | 9.345 |

| 构建 | Redis | QPS中位数 | QPS范围 | 抽样P95中位数 ms |
|---|---|---:|---:|---:|
| O0 | 关 | 53,112.566 | 52,302.883～54,040.086 | 6.877 |
| O0 | 开 | 34,227.526 | 33,500.234～34,467.690 | 10.159 |
| O2 | 关 | 57,661.722 | 57,526.162～57,713.761 | 6.312 |
| O2 | 开 | 36,909.057 | 36,826.281～37,588.454 | 9.345 |

O2相对本批O0：Redis关闭时QPS中位数提升8.57%、抽样P95下降8.22%；Redis开启时QPS提升7.83%、抽样P95下降8.01%。两条件各构建的三轮QPS范围均不重叠。这是保留-g、现有断言、完整监控与严格协议校验下的实测收益，未调整线程或Redis逻辑。

现有固定桶在本批仍显示：Redis关闭时排队P95上界0.25ms、处理5ms；开启时为0.5ms、10ms，Redis调用2.5ms。桶上界未变化不代表区间内没有改善，不能据此分解8%左右的吞吐收益来源。客户端抽样延迟和完整QPS统计给出了更细变化。

两条性能待办中的A1已完成，O2对Redis开启组的收益也已验证；这不是数量级提升，Redis路径相对成本仍约36%。线程数、锁/调度、分配及Redis连接池/脚本/异步等继续保留候选，不自动实施。上批O0的6万/3.89万属于不同时间批次，不与本批O2直接作收益计算；本批采用同时段交错重测的O0分母。第6/7轮之间发生私有依赖重建，分段和日志追溯限制如上保留，不宣称连续无中断验收或50万QPS容量。

## 本批交付与验证

新增-O2可选构建及独立产物，默认server/nginx仍为O0。最终构建/端口/压测/统计回归及语料/固定契约检查通过；O2真实协议、错误报文、Redis延迟/异常/关闭、四种退出路径通过。正式2400万请求和120万预热零失败；本批与中止批次均按PID/启动身份核对退出，正式批次及续跑共76个进程身份、28个端口核验通过，私有MySQL数据目录及临时配置已清理。原MySQL PID2310和本机nginx.conf保持；原始数据不入Git。

结果、构建来源、原始产物摘要和哈希见[验收记录](../evaluation/optimization_build_comparison_20261101/acceptance.json)。本批不默认切换运行实例，不部署、不调用模型或重建知识索引；A1完成后停止。


## 当前判断与下一批

用户要求直接说明问题和影响：O2约8%的收益值得保留，但没有显著改变吞吐规模，主要限制尚未解决。另一个更大的问题是O0基线跨批回落：Redis关闭从60,077.624降至53,112.566（-11.59%），开启从38,886.890降至34,227.526（-11.98%）。两种条件同方向、相近幅度地变化，优先排查共同因素；这不是已经确认的环境噪声。

已核对两批O0二进制SHA-256分别为57b85303b8a6835edb8ec90510be9a1c7eb60341780e693f1fc5ed7f4c837faf、d9d87f025e69436be5d23325be9a97be26aaf318089e98521ba03bf1b72e168a。两份验收入口分别为[Redis开关批次](../evaluation/redis_rate_limit_comparison_20261101/acceptance.json)与[O2批次](../evaluation/optimization_build_comparison_20261101/acceptance.json)。构建产物已变化，需要把编译/链接、测试方法和环境逐项核对；哈希不同本身不证明性能回落原因。

下一批只做这项定位：先离线复核已有产物，再按证据选择一个因素、最多两条件各三轮的固定O2对照。先解决构建和前置校验，避免用整批压测调试脚本；同时记录两端资源及可取得的调度、频率和背景负载。报告明确影响因素或具体证据缺口，结果不明显也结束，不不断追加测试。详细边界统一见[当前状态](CURRENT_STATUS.md#当前结论与下一批)。本次仅登记，不改写此前成绩或启动新负载。
