# DTA Onsite gRPC 原始数据接口说明

| 项目   | 内容                                                            |
| ---- | ------------------------------------------------------------- |
| 文档版本 | V1.0                                                          |
| 发布日期 | 2026-12-01                                                    |
| 适用对象 | 第三方系统开发工程师                                                    |
| 适用系统 | Siemens Drivetrain Analyzer Onsite（DTA Onsite）Monitoring V2.2 |
| 数据来源 | 官方 gRPC 示例包 `Protos_for_gRPC&sample_codes` + proto 定义         |
| 接口用途 | 获取设备原始/物理振动波形，供第三方自行做 FFT、频谱与 KPI 计算                          |

> 本文档只讲 gRPC 原始数据访问。若只需告警结果、KPI 当前值、事件，请优先参考 REST / MQTT / OPC UA 接口说明——那三种方式不需要 gRPC 证书，接入成本低得多。

---

## 目录

1. [先看清两条路线](#1-先看清两条路线)
2. [能力边界与前置条件](#2-能力边界与前置条件)
3. [环境与依赖](#3-环境与依赖)
4. [整体调用流程](#4-整体调用流程)
5. [步骤一：建立安全连接与认证](#5-步骤一建立安全连接与认证)
6. [步骤二：配置并启动 SBI 采集服务](#6-步骤二配置并启动-sbi-采集服务)
7. [步骤三：定位设备与通道 UUID](#7-步骤三定位设备与通道-uuid)
8. [步骤四：读取波形样本](#8-步骤四读取波形样本)
9. [数据结构详解](#9-数据结构详解)
10. [连续采集方案](#10-连续采集方案)
11. [路线 B：官方算好的 KPI 接口](#11-路线-b官方算好的-kpi-接口)
12. [客户自行做 FFT / KPI 的要点](#12-客户自行做-fft--kpi-的要点)
13. [参考实现](#13-参考实现)
14. [注意事项与限制](#14-注意事项与限制)
15. [集成检查清单](#15-集成检查清单)

---

## 1. 先看清两条路线

客户的目标是"拿到原始数据，自己做 FFT 和 KPI 计算"。gRPC 这套接口实际上提供**两条路线**，建议在开工前先确认选哪条，两者工作量和依赖差别很大：

| 路线               | 接口                         | 拿到什么                                       | 优点                             | 代价                                       |
| ---------------- | -------------------------- | ------------------------------------------ | ------------------------------ | ---------------------------------------- |
| **A · 原始波形自己算**  | `SBIDataManagementService` | 采样点的**物理值序列**（float）或原始码值（uint32），含采样率、时间戳 | 完全自主，可做任意算法（FFT、包络、阶次、自定义 KPI） | 需 gRPC 证书 + 自己实现信号处理，且结果与设备内置 KPI 可能有差异 |
| **B · 官方便捷 KPI** | `KPIManagementService`     | 设备**已经算好**的 aRMS/vRMS/峰值/频谱/峭度等 15 类 KPI   | 免证书以外的算法开发，数值与设备一致             | 只能拿设备 predefined 的 KPI，算法不可改             |

**判断建议：**

- 客户要的是"标准振动 KPI + 频谱" → **优先评估路线 B**，往往一两个 RPC 就够。
- 客户确实要自定义算法、要做包络谱/阶次分析/加权指标 → **走路线 A**，用 `Physical samples`。

> 本文重点讲路线 A（原始波形），因为这是客户明确提出的需求。路线 B 在第 11 章单独说明，可作为对比或组合方案。两条路线共用同一套连接、认证和 SBI 状态确认流程（现场 SBI 已自动运行，无需手动启动）。

---

## 2. 能力边界与前置条件

### 能拿到的

- 每个高速采样通道（AI / SPEED 等）的**原始样本**（`repeated uint32`，ADC 码值）
- 每个通道的**物理样本**（`repeated float`，已按标定转换为工程单位）——**做 FFT 用这个**
- 每个样本的元信息：采样率 `sampleRateHz`、首末时间戳（纳秒）、数据质量 `quality`、块索引范围、样本数
- 通道/设备配置参数、设备在线状态、网络统计
- （路线 B）任务配置与算好的 KPI 结果

### 拿不到的 / 要注意的

- **不是告警接口**：gRPC 这套面向设备侧原始数据采集，不含红黄绿灯、报警事件、诊断结论。告警走 REST / MQTT / OPC UA。
- **必须提供 CA 证书**：`dtao-cmsw-ca.crt`，用于验证 gRPC 服务端证书。**可在 Web UI「Settings → Certificates」直接下载 `root_ca.pem`**（即签发 `grpc_server.crt` 的根 CA，角色与官方示例里的 `dtao-cmsw-ca.crt` 等价），无需另行向厂商索取。
- **SBI 服务现场已自动运行**：前端能看到数据即说明 SBI 已在 `RUN(300)`，客户端只需读状态确认，**不要 Reset / Configure / Start**（会中断现有采集）。官方示例那套手动配置仅用于独立测试环境，见第 6 章。
- **独占控制（一般不需要）**：正常只读采集时多个客户端可并存。proto 里的 `AcquireExclusiveControl` / `ReleaseExclusiveControl` 仅在需要改动 SBI 服务配置/状态时用于协调独占，正常集成用不到。
- **客户端自行负责信号处理**：采样率换算、单位、块拼接、FFT 窗函数等全部由客户实现，DTA 不保证自算结果与内置 KPI 完全一致。

### 前置清单（开工前必须确认）

| 项                                | 说明                                                                     | 谁提供                           |
| -------------------------------- | ---------------------------------------------------------------------- | ----------------------------- |
| gRPC 服务地址与端口                     | 示例里出现 `localhost` / `192.168.0.1` / `192.168.30.1`，端口均 `50051`，以现场实际为准 | 现场工程师                         |
| CA 证书 `dtao-cmsw-ca.crt`         | 安全通道必需；可在 Web UI「Settings → Certificates」下载 `root_ca.pem` 代替 | 现场自行下载                        |
| 认证账号                             | 示例用 `admin` / `password`，以现场为准                                         | 现场工程师                         |
| SBI 服务运行状态                          | 前端能看到数据即为 RUN(300)，客户端只读状态确认即可；异常时找运维，不要自行 Reset        | 只读确认                          |
| 目标设备 MAC 与通道名                    | 用于定位 `channel_uuid`，如 `30:13:89:35:F0:95` / `SPEED AI`                 | 现场工程师                         |

---

## 3. 环境与依赖

- Python 3.7+
- `grpcio==1.68.0`
- `grpcio-tools==1.68.0`
- `numpy==2.3.4`（路线 B 需 `np.uint64`；路线 A 做 FFT 也需要）

```sh
pip install grpcio==1.68.0 grpcio-tools==1.68.0 numpy==2.3.4
```

### 从 proto 生成 Python 代码

示例包里 `Protos/` 目录有 6 个 `.proto` 文件：`auth.proto`、`sbi_management.proto`、`sbi_data_config_management.proto`、`sbi_error.proto`、`kpi_management.proto`、`system_info.proto`。

Windows：

```bat
python -m grpc_tools.protoc -I . --python_out=. --grpc_python_out=. --pyi_out=. .\Protos\*.proto
```

Linux：

```sh
python3 -m grpc_tools.protoc -I=. --python_out=. --grpc_python_out=. --pyi_out=. ./Protos/*.proto
```

生成 `*_pb2.py`、`*_pb2_grpc.py`、`*_pb2.pyi`。**这些文件不要手工修改**，proto 变更后重新生成即可。

> 注意：示例脚本里 `from protos.xxx import ...`，即生成物需放在脚本目录下的 `protos/` 包内（可加一个空的 `__init__.py`）。路径大小写要和实际目录一致，否则 `ModuleNotFoundError`。

---

## 4. 整体调用流程

```
加载 CA 证书（UI 下载的 root_ca.pem）
   ↓
AuthService.Login → session_id（写入 metadata: session_id）
   ↓   （后台线程每 5 秒 UpdateSession 保活）
SBIManagementService.GetOperatingState 确认 == RUN(300)
   ↓   （现场 SBI 通常已自动运行；前端能看到数据即已 RUN。
        不要 Reset/Configure/Start，否则会中断现有采集）
定位通道：GetDeviceMap + GetDeviceParameter("MacAddress") 得 MAC↔UUID
          GetDiscoveryFoundDevices 校验设备在线
          GetChannelMap(device_uuid) 按名字找 channel_uuid
   ↓
读取数据（三选一，可循环轮询）：
   · GetDeviceChannelPhysicalDataSamplesByTimespan   按时间区间
   · GetDeviceChannelPhysicalDataBlocksByIndex       按块号
   · GetDeviceChannelPhysicalDataBlocksByTimestamp   按时间戳
   ↓
Logout（并停掉保活线程）
```

---

## 5. 步骤一：建立安全连接与认证

```python
import grpc
from protos.auth_pb2_grpc import AuthServiceStub
from protos.auth_pb2 import LoginRequest, LoginResponse
from google.protobuf.empty_pb2 import Empty

MAX_MESSAGE_SIZE = 50 * 1024 * 1024  # 波形数据量大，必须放宽到 50MB
options = [
    ('grpc.max_receive_message_length', MAX_MESSAGE_SIZE),
    ('grpc.max_send_message_length', MAX_MESSAGE_SIZE),
]

with open('dtao-cmsw-ca.crt', 'rb') as f:
    trusted_certs = f.read()
credentials = grpc.ssl_channel_credentials(root_certificates=trusted_certs)
channel = grpc.secure_channel(f'{hostname}:{port}', credentials, options=options)

auth_service = AuthServiceStub(channel)
login_response = auth_service.Login(LoginRequest(username=username, password=password))
if login_response.cmsResult != 0 or not login_response.session_id:
    raise RuntimeError(f'登录失败 cmsResult={login_response.cmsResult}')
session_id = login_response.session_id
metadata = [('session_id', session_id)]
```

**关键提示：**

- **不要调用 `grpc.channel_ready_future(channel).result(timeout=10)`**——官方注释明确写了：通道要等 `Login` 成功后才 ready，提前等会超时。
- 所有后续 RPC 都必须带 `metadata=metadata`。
- `cmsResult == 0` 表示成功，非 0 查 `sbi_error.proto` 对应错误码。
- 会话有过期时间，官方示例用后台线程每 5 秒调一次 `UpdateSession` 保活，退出时 `Logout`。

---

## 6. 步骤二：确认 SBI 已在运行（不要手动启动）

**现场正常运行时，SBI 服务由 DTA Onsite 自动启动并维持在 `RUN(300)`——前端能看到数据，就说明它已经在跑。这一步只需要"读一下状态确认"，绝不要去 Reset / Configure / Start。**

官方示例脚本里那套 `Reset → TransmitConfigureContent → Configure → Start`，是演示"从零搭建一个独立采集环境"的完整配置流程（用于开发/测试场景）。实际集成时**照抄会有副作用**：Reset 会把正在运行的采集服务打回 READY，Configure/Start 会用示例自带的 `.chwcn` 覆盖现场配置，可能导致前端数据中断、通道丢失。

```python
from protos.sbi_management_pb2_grpc import SBIManagementServiceStub
from google.protobuf.empty_pb2 import Empty

sbi = SBIManagementServiceStub(channel)
state = sbi.GetOperatingState(Empty(), metadata=metadata)
if state.cmsResult != 0:
    raise RuntimeError(f'查询状态失败 cmsResult={state.cmsResult}')
if state.peOperatingState != 300:
    raise RuntimeError(f'SBI 服务未在运行，当前状态 {state.peOperatingState}，请检查现场服务')
# 状态为 RUN(300)，直接进入下一步定位通道
```

`eSbiSvcState` 状态枚举（取自 `sbi_management.proto`）：

| 值       | 状态      | 含义                                  |
| ------- | ------- | ----------------------------------- |
| 0       | BOOT    | 启动中                                 |
| 100     | READY   | 就绪，可配置（未运行）                        |
| 200     | STOP    | 已配置，流已停止                            |
| **300** | **RUN** | **已配置，正在 streaming —— 能正常取数的状态**      |
| 666     | ERROR   | 错误，需现场排查                              |
| 90      | NETDOWN | 网络中断                                |

> 如果现场真的处于 STOP / ERROR 等异常状态，应通知现场运维处理，**不要让第三方客户端自行 Reset/Configure/Start**——配置文件的生成需要专用 Config Tool，客户端手里那份示例配置不一定匹配现场硬件。

### 附：从零配置 SBI（仅独立测试环境需要，正常集成跳过）

如果是在独立开发环境里从零搭建 SBI 服务，才需要官方示例那套流程。伪代码如下（**正常集成不要用**）：

```python
# ⚠️ 仅用于独立测试环境，会中断现有采集
sbi.Reset(Empty(), metadata=metadata)                    # 回到 READY（12034=已是 ready）
sbi.TransmitConfigureContent(config_req, metadata=metadata)  # 下发 .chwcn 配置
sbi.Configure(Empty(), metadata=metadata)
sbi.Start(Empty(), metadata=metadata)
time.sleep(5)                                            # 等数据流稳定
state = sbi.GetOperatingState(Empty(), metadata=metadata)   # 确认 == 300
```

若确实要在这种场景下操作现场设备，先 `AcquireExclusiveControl` 取得独占，结束 `ReleaseExclusiveControl`，避免和其他客户端互相 Reset。

---

## 7. 步骤三：定位设备与通道 UUID

数据接口要用的是 `channelUUID`（64 位整数），不是通道名。定位链路是 `MAC → device_uuid → channel_uuid`：

```python
from protos.sbi_data_config_management_pb2_grpc import SBIConfigManagementServiceStub
from protos.sbi_data_config_management_pb2 import (
    DeviceParameterRequest, DeviceUUIDRequest, ChannelUUIDRequest
)
cfg = SBIConfigManagementServiceStub(channel)

# 1) 建 MAC → device_uuid 映射
device_map = cfg.GetDeviceMap(Empty(), metadata=metadata)
uuid_mac = {}
for dev_uuid, display in device_map.devices.items():
    resp = cfg.GetDeviceParameter(
        DeviceParameterRequest(deviceUUID=dev_uuid, parameterName='MacAddress'),
        metadata=metadata)
    if resp.cmsResult == 0 and resp.typeValuePair.value:
        uuid_mac[resp.typeValuePair.value] = dev_uuid

# 2) 校验设备在线（可选但推荐）
found = sbi.GetDiscoveryFoundDevices(Empty(), metadata=metadata)
# 遍历 found.foundDevices.psEntryBuffer，用 binascii.hexlify(d.auMAC, ':') 比对 device_mac

device_uuid = uuid_mac.get(device_mac)

# 3) 找 channel_uuid
channel_map = cfg.GetChannelMap(DeviceUUIDRequest(deviceUUID=device_uuid), metadata=metadata)
channel_uuid = None
for cuuid, cname in channel_map.channels.items():
    if data_channel_name in cname:   # 按名字关键字匹配，如 "SPEED AI"
        channel_uuid = cuuid
        break
if channel_uuid is None:
    raise RuntimeError(f'未找到通道 {data_channel_name}')
```

**提示：** 示例里的 `SPEED AI` 只是演示通道名。客户要振动波形，实际应是各加速度通道（AI1/AI2/AI3/AI4 之类），先用 `GetChannelMap` 把全部通道名打印出来确认，再选目标通道。也可用 `GetDetailedDeviceInfo(deviceUUID)` 拿到通道的完整参数（含采样率、量程等）。

---

## 8. 步骤四：读取波形样本

`SBIDataManagementService` 共 8 个读接口，按"原始 / 物理"和"时间 / 块号 / 时间戳"组合：

| RPC                                             | 返回                                         | 说明                                        |
| ----------------------------------------------- | ------------------------------------------ | ----------------------------------------- |
| `GetDeviceChannelDataSamplesByTimespan`         | `GetDeviceChannelDataResponseSample`       | 原始码值 `repeated uint32`，按时间区间              |
| `GetDeviceChannelPhysicalDataSamplesByTimespan` | `GetDeviceChannelDataResponsePhysical`     | **物理值 `repeated float`，按时间区间 —— 路线 A 首选** |
| `GetDeviceChannelDataBlocksByIndex`             | `...ResponseSample`                        | 原始码值，按块号                                  |
| `GetDeviceChannelPhysicalDataBlocksByIndex`     | `...ResponsePhysical`                      | 物理值，按块号                                   |
| `GetDeviceChannelDataBlocksByTimestamp`         | `...ResponseSample`                        | 原始码值，按时间戳                                 |
| `GetDeviceChannelPhysicalDataBlocksByTimestamp` | `...ResponsePhysical`                      | 物理值，按时间戳                                  |
| `GetDeviceChannelLatestTimestamp`               | `GetDeviceChannelLatestTimestampResponse`  | 取该通道最新时间戳（纳秒）                             |
| `GetDeviceChannelLatestBlockIndex`              | `GetDeviceChannelLatestBlockIndexResponse` | 取该通道最新块号                                  |

### 请求参数

```protobuf
// 按时间区间
message GetDeviceChannelDataSamplesByTimespanRequest {
  uint64 channelUUID = 1;
  int64  timestampNsec = 2;  // 起始时间戳（纳秒）
  int64  timespanNsec  = 3;  // 区间长度
}
// 按块号
message GetDeviceChannelDataBlocksByIndexRequest {
  uint64 channelUUID = 1;
  uint64 blockIndex  = 2;  // 起始块号
  int64  blockCount  = 3;  // 块数
}
// 按时间戳
message GetDeviceChannelDataBlocksByTimestampRequest {
  uint64 channelUUID = 1;
  int64  timestampNsec = 2;
  int64  blockCount = 3;
}
```

**正负号语义（官方注释，很重要）：**

- `timespanNsec`：**负数** = 从最新时间戳往回取；**正数** = 从最早时间戳往后取。
- `blockCount`：**负数** = 从最新块往回取；**正数** = 从最早块往后取。

例：`timespan_nsec = -1_000_000_000`（取最近 1 秒）、`block_count = -1`（取最新 1 块）。

### 一次典型的"取最近 1 秒波形"

```python
from protos.sbi_data_config_management_pb2_grpc import SBIDataManagementServiceStub
from protos.sbi_data_config_management_pb2 import (
    ChannelUUIDRequest, GetDeviceChannelDataSamplesByTimespanRequest
)
data = SBIDataManagementServiceStub(channel)

latest = data.GetDeviceChannelLatestTimestamp(
    ChannelUUIDRequest(channelUUID=channel_uuid), metadata=metadata)

resp = data.GetDeviceChannelPhysicalDataSamplesByTimespan(
    GetDeviceChannelDataSamplesByTimespanRequest(
        channelUUID=channel_uuid,
        timestampNsec=latest.latestTimestampNsec,
        timespanNsec=-1_000_000_000),   # 最近 1 秒
    metadata=metadata)
if resp.cmsResult != 0:
    raise RuntimeError(f'取数失败 {resp.cmsResult}')

samples = list(resp.samples)             # float 物理值序列
cv = resp.channelValues                  # 元信息
fs = cv.sampleRateHz                     # 采样率 Hz → FFT 用
t0, t1 = cv.timestampFirstNsec, cv.timestampLastNsec
n = cv.sampleCount
```

---

## 9. 数据结构详解

`SSbiApiDeviceChannelValues`（每个响应都带，元信息都在这里）：

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `channelUUID` | uint64 | 通道 UUID |
| `quality` | uint32 | 数据质量位掩码，做算法前建议检查 |
| `timestampFirstNsec` | int64 | 首样本 PTP 时间戳（纳秒，自 1970-01-01） |
| `timestampLastNsec` | int64 | 末样本 PTP 时间戳（纳秒） |
| `sampleRateHz` | uint32 | 采样率 Hz——**FFT 频率轴的关键参数** |
| `channelDataType` | uint32 | 通道数据类型 |
| `firstBlockIdx` | uint64 | 本次读取的首（最旧）块号 |
| `lastBlockIdx` | uint64 | 本次读取的末（最新）块号 |
| `blockCount` | uint32 | 本次读取的块数 |
| `bytesPerSample` | uint32 | 单样本字节宽度 |
| `sampleCount` | uint32 | 本次返回的样本总数 |

响应体：

```protobuf
message GetDeviceChannelDataResponseSample {   // 原始
  SSbiApiDeviceChannelValues channelValues = 1;
  repeated uint32 samples = 2;   // ADC 原始码值
  int64 cmsResult = 3;
}
message GetDeviceChannelDataResponsePhysical { // 物理
  SSbiApiDeviceChannelValues channelValues = 1;
  repeated float samples = 2;    // 已转工程单位，做 FFT 用
  int64 cmsResult = 3;
}
```

> `Physical samples` 已由设备按标定转换为物理单位（加速度通道通常是 m/s² 或 g，具体单位查通道参数/设备配置）。若客户需要完全掌控标定过程，才用 `Raw samples` 自己按系数换算。

---

## 10. 连续采集方案

若客户要长时间连续取数，官方给了两种轮询思路（示例脚本 `read_physical_continuous_*`）：

### 方案 A · 按块号轮询（推荐，不丢样）

循环查 `GetDeviceChannelLatestBlockIndex`，发现新块后逐块读：

```python
prev = 0
first = True
while True:
    latest = data.GetDeviceChannelLatestBlockIndex(
        ChannelUUIDRequest(channelUUID=channel_uuid), metadata=metadata)
    if latest.cmsResult != 0:
        time.sleep(0.001); continue
    cur = latest.latestBlockIndex
    if first:
        prev = cur; first = False; time.sleep(0.001); continue
    if cur > prev:
        for idx in range(prev + 1, cur + 1):
            resp = data.GetDeviceChannelPhysicalDataBlocksByIndex(
                GetDeviceChannelDataBlocksByIndexRequest(
                    channelUUID=channel_uuid, blockIndex=idx, blockCount=1),
                metadata=metadata)
            if resp.cmsResult == 0:
                handle(list(resp.samples))   # 每块送去做 FFT/KPI
        prev = cur
    time.sleep(0.001)
```

### 方案 B · 按时间戳轮询

记录 `read_timestamp`，每次取 `timestampNsec=read_timestamp, timespanNsec=latest-read_timestamp`，取完后把游标推进到 `channelValues.timestampLastNsec + 1`，避免重复。官方示例每秒轮询一次（`ONE_SECOND_NS = 1_000_000_000`）。

> 块号方案以整数游标推进，边界更清晰；时间戳方案要注意 `+1` 纳秒去重的细节。二选一即可，别混用。

---

## 11. 路线 B：官方算好的 KPI 接口

如果客户其实只是要 KPI 值（aRMS、vRMS、频谱、峭度等），`KPIManagementService` 直接给结果，省掉自己实现算法：

| RPC                         | 说明                                                  |
| --------------------------- | --------------------------------------------------- |
| `GetTaskInfoList`           | 取所有任务配置，拿到 `taskTriggerUUID`、KPI 列表、`triggerPeriod` |
| `GetTaskKPIsResult`         | 按 `taskTriggerUUID` 取某任务最近 `sampleCount` 个 KPI 结果   |
| `GetMultipleTaskKPIsResult` | 批量取多个任务的结果                                          |

```python
from protos.kpi_management_pb2_grpc import KPIManagementServiceStub
from protos.kpi_management_pb2 import (
    GetTaskKPIsResultRequest, GetMultipleTaskKPIsResultRequest
)
kpi = KPIManagementServiceStub(channel)

tasks = kpi.GetTaskInfoList(Empty(), metadata=metadata).tasks
reqs = [GetTaskKPIsResultRequest(taskTriggerUUID=t.taskTriggerUUID, sampleCount=1)
        for t in tasks]
res = kpi.GetMultipleTaskKPIsResult(
    GetMultipleTaskKPIsResultRequest(requests=reqs), metadata=metadata)
```

`KPICalculationResult` 的 `oneof value`：单值在 `doubleValue`，频谱在 `spectrumValues.values`。`base.type` 对应 KPI 类型：

| type | KPI             | type | KPI          |
| ---- | --------------- | ---- | ------------ |
| 0    | aRMS            | 8    | min          |
| 1    | vRMS            | 9    | max          |
| 2    | vRMS_ISO        | 10   | avg          |
| 3    | aPeak           | 11   | PeakIndex    |
| 4    | aPeak2Peak      | 12   | ImpulseIndex |
| 5    | A-Spectrum      | 13   | Kurtosis（峭度） |
| 6    | V-Spectrum      | 14   | Skewness（偏度） |
| 7    | E-Spectrum（包络谱） |      |              |

`base` 还带 `sampleCount`、`samplingRate`、`speedRPM`、`FTHP`/`FTLP`（高通/低通滤波）、`quality` 等上下文，便于核对算法条件。取数前建议 `time.sleep(10)` 等 KPI 计算完成（官方示例做法）。

> 路线 B 同样要先走第 5～7 章的连接、认证、SBI 状态确认和通道/任务定位流程，区别只在最后一步读什么。

---

## 12. 客户自行做 FFT / KPI 的要点

选路线 A 时，客户拿到 `samples` 后需注意：

1. **频率轴**：`fs = channelValues.sampleRateHz`，频率分辨率 `df = fs / N`（N = `sampleCount`）。ByteBuffer 用 `numpy.fft.rfft(samples)`，对应频率 `np.fft.rfftfreq(N, 1/fs)`。
2. **单位确认**：`Physical samples` 的工程单位查通道参数（`GetChannelContent` / `GetDetailedDeviceInfo`）。加速度通道需确认是 m/s² 还是 g，否则幅值差一个 `9.81`。
3. **块拼接**：连续采集时按 `firstBlockIdx`/`lastBlockIdx` 顺序拼接；用块号游标去重，避免重叠段重复计入 FFT。
4. **加窗与平均**：与设备内置 KPI 对齐需知道窗函数、重叠率、平均次数——这些设备侧不通过 gRPC 暴露，**自算结果可能与内置值有差异**，属正常现象，建议在合同中说明。
5. **转速上下文**：要做阶次分析需转速，可另取 SPEED 通道或路线 B 结果里的 `base.speedRPM`。
6. **数据质量**：算法前检查 `quality` 位掩码，剔除无效样本。
7. **数据量与性能**：采样率可能很高（kHz 级），单响应可达数十 MB，务必设置 `max_receive_message_length=50MB`，并及时消费/落盘，别在内存里堆长序列。

---

## 13. 参考实现

官方示例包里可直接参考的脚本（均在 `Protos_for_gRPC&sample_codes/`）：

| 脚本                                                     | 用途                            |
| ------------------------------------------------------ | ----------------------------- |
| `get_data_samples.py`                                  | 原始数据（uint32）按时间/块/时间戳取，存 JSON |
| `get_physical_data_samples.py`                         | **物理数据（float）取法，路线 A 主参考**    |
| `get_physical_data_samples_secure.py`                  | 同上，安全通道 + 登录版本                |
| `read_physical_continuous_datablocks_by_index.py`      | 按块号连续采集（方案 A）                 |
| `read_physical_continuous_datasamples_by_timestamp.py` | 按时间戳连续采集（方案 B）                |
| `get_task_info_list.py`                                | 路线 B：取任务配置                    |
| `get_task_kpi_result.py`                               | 路线 B：取算好的 KPI                 |
| `sbi_data_management_service.py`                       | 数据服务的封装类，可直接复用                |
| `get_system_info_secure.py`                            | 安全连接 + 登录 + 保活 + 退出的骨架        |

**落地建议：** 以 `get_physical_data_samples.py` 为主干，套用第 5～8 章各步骤的参数，把"存 JSON"换成"送入客户的 FFT/KPI 处理函数"；连续采集则整合 `read_physical_continuous_datablocks_by_index.py` 的轮询逻辑。所有示例中的 `hostname`、`username`、`password`、`device_mac`、`data_channel_name`、证书名都需替换为现场实际值。

> **重要：官方示例里的 `Reset → TransmitConfigureContent → Configure → Start` 那段要删掉**，只保留 `GetOperatingState` 只读确认。现场 SBI 已自动运行，照抄示例的初始化流程会中断采集——详见第 6 章。

---

## 14. 注意事项与限制

1. **与 REST/MQTT/OPC UA 是两套体系**：gRPC 走独立的 SBI 采集通道（端口 50051），需要证书；告警结果类集成不要用这套。
2. **不要手动 Reset/Configure/Start**：现场 SBI 服务由 DTA Onsite 自动运行，前端能看到数据即为 `RUN(300)`。客户端只做 `GetOperatingState` 只读确认。官方示例的手动配置流程仅用于独立测试环境——照抄会中断现有采集、覆盖现场配置；状态异常时找现场运维处理。
3. **证书从 UI 下载即可**：`root_ca.pem` 在 Web UI「Settings → Certificates」下载，示例包里不含真实证书文件，无需向厂商索取。配置文件 `CMS_HWConfiguration.chwcn` 仅独立测试环境才需要，正常集成用不到。
4. **会话保活**：服务端会话会过期，长时间采集必须后台 `UpdateSession`，退出时 `Logout`。
5. **消息大小**：波形数据量大，客户端和服务端都要放宽 `max_*_message_length`（示例 50MB）。
6. **不要提前等 channel ready**：`Login` 成功前通道不可用，避免 `channel_ready_future` 超时误判。
7. **示例 IP 不一致**：官方脚本里出现 `localhost`/`192.168.0.1`/`192.168.30.1` 等多种占位 IP，不可照抄，以现场为准。
8. **TLS 主机名校验**：gRPC 默认校验"连接地址必须在服务端证书 SAN 里"。gRPC 用的 `grpc_server.crt` 的 SAN 地址列表可在 Web UI「Settings → Certificates」查看（页面"Related addresses"列）。若客户要连的 IP 不在列表中，TLS 握手会报 hostname mismatch——优先改用 SAN 里包含的地址连接；仅在测试环境可临时关闭主机名校验，生产不建议。
9. **自算 KPI 与内置值可能有差异**：窗函数、滤波、平均方式不公开，需在需求阶段对齐预期。
10. **cmsResult 判错**：所有 RPC 都要检查 `cmsResult==0`，错误码查 `sbi_error.proto`。
11. **Python 版本**：示例要求 Python 3.7+，`grpcio`/`grpcio-tools` 固定 1.68.0，版本不匹配可能导致生成代码不兼容。

---

## 15. 集成检查清单

- [ ] 拿到 gRPC 服务 IP:端口（默认 50051）并确认网络可达
- [ ] 在 Web UI「Settings → Certificates」下载 `root_ca.pem`（即 gRPC 的 CA 证书）
- [ ] 确认认证账号，Login 成功拿到 `session_id`
- [ ] 配置后台 `UpdateSession` 保活
- [ ] `GetOperatingState` 只读确认为 `RUN(300)`（**不要 Reset/Configure/Start**；前端能看到数据即已 RUN）
- [ ] 用 `GetChannelMap` 列出全部通道名，选定目标振动通道
- [ ] 定位 `channel_uuid` 成功
- [ ] 设置 `max_receive_message_length=50MB`
- [ ] 用 `GetDeviceChannelPhysicalDataSamplesByTimespan` 取到最近 1 秒样本
- [ ] 校验 `sampleRateHz`、`sampleCount`、`timestampFirst/LastNsec` 合理
- [ ] （路线 A）客户 FFT/KPI 算法跑通，单位与窗口确认
- [ ] （路线 B）`GetTaskInfoList` + `GetMultipleTaskKPIsResult` 拿到算好的 KPI
- [ ] 退出时 `Logout` 并停止保活线程
