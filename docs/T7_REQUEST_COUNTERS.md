# T7 请求与协议错误计数

2026-11-01。本批增加逐Worker请求计数和区间处理速率，贯通TCP发布、独立C++采集、HTTP、Worker页面及原诊断工具。开关沿用`WorkerSnapshotEnable`：开启快照时计数，关闭时跳过原子递增。

## 计数语义

| 字段 | 计数位置与含义 |
|---|---|
| received_total | 收到包长有效的完整协议帧，在Flood/队列准入前增加；CRC和命令合法性随后判断 |
| completed_total | 已分发的业务处理函数正常返回后增加，包含返回false及包体格式被处理函数拒绝的情况 |
| protocol_errors_total | 头部包长非法、CRC不符、未知/未实现命令、命令固定包体长度不符时增加 |

Ping包含在请求计数中，启用主动Ping时探测请求也计入。业务失败、限流、旧连接任务丢弃和队列准入失败分别沿用原行为，不额外记作协议错误。包头长度非法时没有完整帧，因此只增加错误数；固定包体错误可以同时增加处理完成和协议错误，两者不能相加当作请求总数。处理函数返回不代表业务成功或客户端收到响应。

三个计数使用独立`atomic<uint64_t>`及relaxed操作，每Worker自启动起累计。采样逐字段读取，沿用非事务快照；发布器仍在后台线程使用同目录原子替换，不在收发/业务路径写文件。

## 快照及采集契约

Worker schema_version=1增加可选`request_counters`对象，包含以上三个uint64字段。旧快照缺少对象时保持基础指标可用，请求计数为null、reason=unsupported；字段不完整、bool、负数、非整数或超范围时为invalid_counters，请求字段全部为null。

HTTP的`workers[].requests`字段如下，原`get_worker_metrics`工具原样返回：

| 字段 | 含义 |
|---|---|
| status / reason | available或unavailable，以及warming_up、ok、baseline_reset、unsupported或具体快照失败原因 |
| received_total / completed_total / protocol_errors_total | 对应Worker最近有效快照的累计数 |
| completed_per_second | 相邻有效Worker快照的完成数差值除以BOOTTIME时间差 |
| interval_ms / completed_delta | 本次速率的时间窗及完成数差值 |

速率基线绑定boot ID、Master PID/启动刻度、Worker PID/启动刻度及快照时间/序号。首次为null；同一份快照重复读取复用上次窗口，不把500ms HTTP采集周期当成新的Worker采样。新序号和时间推进后才计算差值；空闲窗口可以得到真实0。

计数回退、时间/序号异常时以当前样本重建基线，当前速率为null。缺失、过期、非法字段、进程/名单身份失败或成员移除会清除相应基线；恢复后的第一份有效快照重新预热。CLI单次读取可以返回累计数，速率为null。

首批只提供逐Worker计数/速率，基础连接与队列总量契约保持不变。Worker页面显示三项累计数、每秒处理量、窗口和预热/基线状态。缺失显示“—”，数值0正常显示。

## 验证入口

```bash
make -C server
make -C monitor
make -C monitor http
PYTHONPATH=testscript python3 -m unittest \
  test_request_counters test_worker_snapshot test_metrics_collector test_http_monitor -v
node testscript/test_diagnosis_render.js
# 真实业务MySQL已可连接；私有TCP关闭Redis限流，发送Ping/错误报文
.venv/bin/python testscript/test_request_counters_live.py --output /absolute/path/to/new-directory
```

## 本批成果与验证

TCP、CLI和HTTP构建通过。41项原子计数、快照、采集及HTTP回归通过，含8线程累计24万次递增、64位发布、旧格式/异常类型、重复样本、回退及生命周期基线。48项诊断路由、语料、固定契约和证据回归通过；新观测回答直接读取请求计数及速率，并带入对应语义契约。

最小真实预检第一轮19份完整帧、15次处理函数返回、10次协议错误；重启新Worker后11份帧、11次返回、0次错误。输出位于`artifacts/request-counters-preflight-20261101/`。

完整联调位于`artifacts/request-counters-live-20261101/`。48条连接各25次Ping，1200份并发请求的收包及完成数均精确增加1200；累计到1219/1215，错误数保持10。保留的`first/http-counts.json`显示同一窗口完成1200次、窗口1001ms，处理速率1198.8012次/秒，按原始字段离线复算一致。这是该窗口的功能观测，后续入口将等待条件明确为本轮目标完成数，避免取到前一协议测试窗口。

Worker暂停后请求计数和速率为null；恢复后的计数保持、速率为warming_up。第二个私有TCP实例从零开始，原诊断工具经真实HTTP取得一致原值。启用快照的TERM、QUIT、INT和Worker崩溃四场景停机回归通过，Worker回收和端口释放确认。

页面检查独立回放以上真实计数，验证桌面及390px窄屏、键盘横滚、首次空值/真实0、旧格式及断开清空。页面宽390px、内容宽390px，表格在316px容器内横滚至1339px。axe为0违规、1项对比度待人工核对：六个节点为短数字或横滚后被裁切的旧资源列；截图与既有CSS核对，新请求列清晰可读。原始审计结果保留。

本批私有TCP/HTTP、页面夹具和浏览器均已退出，测试端口释放，临时TCP配置删除；证据目录保留，本机nginx.conf与原业务MySQL保持。脱敏结果及来源哈希见[验收摘要](../evaluation/request_counters_20261101/acceptance.json)。

新增计数之后已交付[排队/线程处理耗时](T7_REQUEST_TIMINGS.md)；本页计数验证与既有监控开销成绩分别保留各自版本和口径。
