# DTA Onsite OPC UA 接口说明

| 项目 | 内容 |
| --- | --- |
| 文档版本 | V1.0 |
| 发布日期 | 2026-12-01 |
| 适用对象 | 第三方系统开发工程师 |
| 适用系统 | Siemens Drivetrain Analyzer Onsite（DTA Onsite）Monitoring V2.2 |
| 数据来源 | 现场实测 + 系统手册第 10 章「OPC UA interface」 |

> 本文档只讲 OPC UA 一种集成方式。若需 REST / MQTT 方式，请参考对应接口说明文档。

---

## 目录

1. [概述与能力边界](#1-概述与能力边界)
2. [连接信息](#2-连接信息)
3. [地址空间结构](#3-地址空间结构)
4. [数据模型详解](#4-数据模型详解)
5. [NodeId 命名规律](#5-nodeid-命名规律)
6. [实测数据样例](#6-实测数据样例)
7. [参考实现](#7-参考实现)
8. [与 REST / MQTT 的对比](#8-与-rest--mqtt-的对比)
9. [注意事项与限制](#9-注意事项与限制)
10. [集成检查清单](#10-集成检查清单)

---

## 1. 概述与能力边界

DTA Onsite 内置一个 **只读** OPC UA 服务器，把工厂层级、KPI 数值、监测事件和节点健康状态发布到 OPC UA 地址空间。OPC UA 客户端连接后可直接浏览、读取，也可订阅数据变化。

**能拿到的三类数据：**

| 数据 | 说明 | 对应 REST 接口 |
| --- | --- | --- |
| **KPI 数值** | 各通道下 33 个 KPI 的当前值，含 `speed-rpm` 转速上下文 | `/kpi-data`、`/assets` |
| **HealthStatus** | 每个工厂节点的健康状态（如 `healthy` / `failed` / `inactive`） | `/plant-items/hierarchy` 的 `status` |
| **Events** | 监测事件，含阈值越限的 `alarm` / `warning` / `info`（恢复） | `/events` |

**拿不到的数据（重要）：**

- **智能诊断结果（轴承故障 / 不平衡 / 不对中的红黄绿灯与严重程度分数）**：现场 V2.2 实测地址空间中**没有 `Analytics` 文件夹**，诊断结果未通过 OPC UA 发布。若客户需要这部分，必须走 REST `GET /analytics/{taskId}/progress`。
- **频谱数据 `e(f)` / `v(f)`、报告**：未发布。
- **写入 / 配置**：OPC UA 服务器**只读**，客户端不能写任何值。

> 手册原文提到 `Analytics` 文件夹，但现场实测版本未发现该节点（可能因为当前诊断任务都处于 Training 状态，或版本差异）。**以实际浏览结果为准**，集成前请用客户端确认目标现场是否发布 Analytics。

---

## 2. 连接信息

| 项目 | 现场实测值 |
| --- | --- |
| 服务地址 | `opc.tcp://192.168.30.100:4840` |
| 端口 | `4840`（固定，不可改） |
| 安全模式 | `None`（无安全） |
| 安全策略 | `http://opcfoundation.org/UA/SecurityPolicy#None` |
| 认证方式 | 匿名（`open62541-anonymous-policy-none#None`） |
| 服务器实现 | open62541 OPC UA Server |
| 读写权限 | 只读 |

**命名空间（NamespaceArray）：**

| 索引 | URI | 说明 |
| --- | --- | --- |
| 0 | `http://opcfoundation.org/UA/` | OPC UA 标准 |
| 1 | `urn:open62541.unconfigured.application` | 服务器应用 |
| 2 | `http://opcfoundation.org/UA/Powertrain/` | Powertrain 配套 |
| **3** | `http://siemens.com/dtao/kpi` | **DTA 业务数据（所有节点都在此命名空间）** |

> 安全提示：现场当前是无安全 + 匿名访问，仅适用于受控的内网 OT 环境。生产环境建议按手册第 3.5 节配置「Sign & Encrypt」+ 强密码 + 证书，并把 4840 端口限制在独立 OT 网段，禁止暴露到公网。

---

## 3. 地址空间结构

```
Objects
└─ 3:DTAo                                    ← DTA 根节点（注意大小写：DTAo）
   ├─ 3:The Plant                            ← 工厂（NodeId 为全 0 UUID）
   │  ├─ 3:HealthStatus                      ← 变量：工厂健康状态
   │  └─ 3:process1                          ← 过程区
   │     ├─ 3:HealthStatus
   │     ├─ 3:Mixing 2                       ← 机器
   │     │  ├─ 3:HealthStatus
   │     │  └─ 3:M 2..1                      ← 传动链
   │     │     ├─ 3:HealthStatus
   │     │     ├─ 3:PUMP                     ← 设备（load-machine）
   │     │     │  ├─ 3:HealthStatus
   │     │     │  └─ 3:KPIs                  ← KPI 文件夹
   │     │     │     └─ 3:CH3 (AI3)          ← 通道（cmchan）
   │     │     │        └─ 3:PeakIndex       ← KPI 资产（cmcalc）
   │     │     │           ├─ 3:PeakIndex    ← 变量：KPI 当前值
   │     │     │           └─ 3:speed-rpm    ← 变量：当前转速
   │     │     └─ 3:Motor 2.1                ← 设备（motor），结构同上
   │     └─ 3:mixing1                        ← 另一台机器，结构同上
   └─ 3:Events                               ← 事件文件夹（固定 200 个槽位）
      ├─ 3:Event0
      │  ├─ 3:EventID
      │  ├─ 3:Source
      │  ├─ 3:Type
      │  ├─ 3:Level
      │  ├─ 3:Message
      │  ├─ 3:AssetID
      │  ├─ 3:PlantItemUUID
      │  └─ 3:CreatedAt
      ├─ 3:Event1
      └─ ... 3:Event199
```

**层级映射**：`plant → process-area → machine → drivetrain → motor/load-machine → KPIs → 通道 → KPI`。与 REST 的 `/plant-items/hierarchy` 一致，但 OPC UA 用文件夹层级直接表达，无需自己拼 `parent_id`。

---

## 4. 数据模型详解

### 4.1 HealthStatus（节点健康状态）

每个工厂节点下都有一个 `HealthStatus` 变量，字符串类型。

- 值与 REST `/plant-items/hierarchy` 的 `status` 字段一致：`active` / `inactive` / `healthy` / `unhealthy` / `failed`
- **这不是告警红绿灯**：它表示节点健康/启停状态，不能当故障告警用。真正的红黄绿灯见 Events 的 `Level`，诊断结论见 REST 的 `traffic_light`
- 实测：`The Plant`、`process1`、`Mixing 2`、`M 2..1`、`PUMP`、`Motor 2.1` 等 11 个节点均为 `healthy`

### 4.2 KPIs（KPI 数值）

每个设备（`motor` / `load-machine`）下有一个 `KPIs` 文件夹，结构是 `KPIs → 通道 → KPI 资产 → 值变量`：

| 层级 | 类型 | 示例 | 说明 |
| --- | --- | --- | --- |
| KPIs | Object | `KPIs` | 固定名称 |
| 通道 | Object | `CH3 (AI3)` | 对应 `cmchan` 资产 |
| KPI 资产 | Object | `PeakIndex` | 对应 `cmcalc` 资产，NodeId 即 KPI 资产 ID |
| 值变量 | Variable | `PeakIndex` | KPI 当前数值（`Double`） |
| 转速变量 | Variable | `speed-rpm` | 该 KPI 对应的当前转速（`Double`） |

实测要点：

- 现场 4 个 `KPIs` 文件夹、6 个通道、**33 个 KPI**，与 REST 的 33 个 KPI 资产一一对应
- 每个 KPI 资产下除同名值变量外，多数还有 `speed-rpm`；`ActualValue` 类型下有 `Avg` / `Max` / `Min` / `speed-rpm` 四个变量
- 数组型 KPI（如 `a(f)`、`v(f)`、`e(f)`）在 OPC UA 中**只有空的对象节点，没有发布数组值**
- 每个值变量带 `SourceTimestamp`（数据源时间戳），实测刷新周期约 **60 秒**（快照式更新，非实时事件驱动）

### 4.3 Events（监测事件）

`3:Events` 下固定 **200 个槽位** `Event0` ~ `Event199`，每个槽位是一个文件夹，含 8 个字符串变量：

| 字段 | 示例 | 说明 |
| --- | --- | --- |
| `EventID` | `53c0f6aa-8e20-4465-bb29-fc9d135a1ecb` | 事件 UUID；**空串表示该槽位无事件** |
| `Source` | `taskruntime` | 事件来源 |
| `Type` | `threshold-violation-update` | 事件类型 |
| `Level` | `alarm` / `warning` / `info` | 级别：`alarm`=红、`warning`=黄、`info`=已恢复 |
| `Message` | `1 violation(s) for Datasource[PeakIndex] by Task[record-data (...)]` | 可读描述 |
| `AssetID` | `d9f5c338-b04f-4350-9b28-3ec33459b753` | KPI 数据源资产 ID（cmcalc） |
| `PlantItemUUID` | `""` | **实测为空串**（见下方说明） |
| `CreatedAt` | `2026-12-01T02:29:10.867Z` | 事件时间（UTC） |

**关键实测发现：**

1. **事件按时间升序排列**：`Event0` 最早，越往后越新。注意这与 REST `/events`（默认时间倒序）相反。
2. **槽位是固定 200 个，只填前面几条**：实测当前仅 `Event0`、`Event1` 有效，`Event2` 及以后全是空串。客户端必须**用 `EventID` 是否为空来判断有效事件**，不能假设 200 条都有效。
3. **`PlantItemUUID` 实测为空**：手册称该字段带工厂项层级信息，但现场实测所有事件均为空串。**不要依赖它做设备定位**，应改用 `AssetID`（KPI 资产 ID）经 REST `/assets` 的 `parent_asset_id` 回溯，或直接用 KPI 所在 OPC UA 路径反查。
4. **事件滚动覆盖**：这是"最近 N 条"的快照，不是完整历史队列。历史追溯请用 REST `/events` 增量游标。

---

## 5. NodeId 命名规律

所有业务节点都在 **ns=3**，且 NodeId 均为字符串类型（`ns=3;s=...`）：

| 节点 | NodeId 格式 | 实测示例 |
| --- | --- | --- |
| 根节点 DTAo | `ns=3;s=DTAo` | `ns=3;s=DTAo` |
| 工厂节点 | `ns=3;s=<plantItemId>` | `ns=3;s=00000000-0000-0000-0000-000000000000`（The Plant 为全 0） |
| 普通工厂节点 | `ns=3;s=<plantItemId>` | `ns=3;s=144aa5a6-6fb0-4cfa-968e-81f14a928c18`（process1） |
| 健康状态 | `ns=3;s=<plantItemId>-healthstatus` | `ns=3;s=144aa5a6-...-healthstatus` |
| 通道节点 | `ns=3;s=<通道资产ID>` | `ns=3;s=c428598e-b7ea-4480-9b89-004cafa2ee1f`（CH3 AI3） |
| KPI 资产 | `ns=3;s=<KPI资产ID>` | `ns=3;s=d9f5c338-b04f-4350-9b28-3ec33459b753`（PeakIndex） |
| KPI 值 | `ns=3;s=<KPI资产ID>-<KPI名>` | `ns=3;s=d9f5c338-...-PeakIndex` |
| KPI 转速 | `ns=3;s=<KPI资产ID>-speed-rpm` | `ns=3;s=d9f5c338-...-speed-rpm` |
| 事件文件夹 | `ns=3;s=dtao-events` | `ns=3;s=dtao-events` |
| 单个事件 | `ns=3;s=dtao-events-EventN` | `ns=3;s=dtao-events-Event0` |
| 事件字段 | `ns=3;s=dtao-events-EventN-<字段名>` | `ns=3;s=dtao-events-Event0-Level` |

> **实用提示**：如果已知 KPI 资产 ID（例如从 REST `/assets` 或 MQTT topic 拿到），可以直接拼 `ns=3;s=<asset-id>-<kpi名>` 读取值，无需遍历整棵树。KPI 名就是对象在树中的 BrowseName。

---

## 6. 实测数据样例

### 6.1 KPI 值（PeakIndex）

```
节点: ns=3;s=d9f5c338-b04f-4350-9b28-3ec33459b753-PeakIndex
值:   2.075569  (Double)
质量: Good (StatusCode=0)
时间戳: 2026-12-01T07:09:53.190Z
```

同通道下的其他 KPI 实测值：

| KPI | 值 | 转速 speed-rpm |
| --- | --- | --- |
| aPeak | 0.001074 | 120.0 |
| aRMS | 0.000518 | 120.0 |
| Kurtosis | 2.09155 | 120.0 |
| aPeak2Peak | 0.001816 | 120.0 |
| PeakIndex | 2.075569 | 120.0 |
| vRMS | 0.000002 | 120.0 |

### 6.2 事件（越限告警 + 恢复）

```
Event0:
  EventID       = 53c0f6aa-8e20-4465-bb29-fc9d135a1ecb
  Source        = taskruntime
  Type          = threshold-violation-update
  Level         = alarm                      ← 越限告警（红）
  Message       = 1 violation(s) for Datasource[PeakIndex] by Task[record-data (...)]
  AssetID       = d9f5c338-b04f-4350-9b28-3ec33459b753
  PlantItemUUID = ""                          ← 实测为空
  CreatedAt     = 2026-12-01T02:29:10.867Z

Event1:
  Level     = info                            ← 告警已恢复（绿）
  CreatedAt = 2026-12-01T02:29:31.083Z
```

> `Level=info` 是恢复通知，表示告警已解除。取"当前状态"的方法与 REST 一致：按 `AssetID` 分组取**最新一条**（OPC UA 里即索引最大的那条有效事件）。

---

## 7. 参考实现

以下示例基于 Python `asyncua` 库（`pip install asyncua`），已用现场数据实测通过。

```python
# -*- coding: utf-8 -*-
"""DTA Onsite OPC UA 客户端示例（asyncua，实测验证版）"""
import asyncio
from asyncua import Client, ua

URL = "opc.tcp://192.168.30.100:4840"

async def main():
    async with Client(url=URL) as client:
        # ---------- 1. 读取单个 KPI 值（已知 asset-id 时最快） ----------
        asset_id = "d9f5c338-b04f-4350-9b28-3ec33459b753"  # PeakIndex
        node = client.get_node(f"ns=3;s={asset_id}-PeakIndex")
        dv = await node.read_data_value()
        print("KPI 值:", dv.Value.Value, "时间戳:", dv.SourceTimestamp)

        # ---------- 2. 遍历工厂树，读取所有 KPI ----------
        objects = client.nodes.objects
        dtao = None
        for c in await objects.get_children():
            if (await c.read_browse_name()).Name == "DTAo":
                dtao = c
                break

        async def walk(n, path, depth=0):
            if depth > 12:
                return
            children = await n.get_children()
            # 批量并发读取子节点属性，避免逐节点串行往返
            infos = await asyncio.gather(*[
                asyncio.gather(c.read_browse_name(), c.read_node_class())
                for c in children
            ])
            for c, (q, cls) in zip(children, infos):
                name = q.Name
                if name == "Events":
                    continue  # 跳过事件分支，单独在第 3 步处理
                if int(cls) == 2:  # Variable
                    if name not in ("speed-rpm", "HealthStatus"):
                        try:
                            print(f"  KPI {path}/{name} = {await c.read_value()}")
                        except Exception:
                            pass
                else:
                    await walk(c, f"{path}/{name}", depth + 1)

        await walk(dtao, "DTAo")

        # ---------- 3. 读取 Events（按 AssetID 取最新状态） ----------
        events = None
        for c in await dtao.get_children():
            if (await c.read_browse_name()).Name == "Events":
                events = c
                break
        FIELDS = ["EventID", "Source", "Type", "Level",
                  "Message", "AssetID", "PlantItemUUID", "CreatedAt"]
        latest = {}
        for ev in await events.get_children():
            children = await ev.get_children()
            names = await asyncio.gather(*[c.read_browse_name() for c in children])
            by_name = {q.Name: c for c, q in zip(children, names)}
            if "EventID" not in by_name:
                continue
            eid = await by_name["EventID"].read_value()
            if not eid:  # 空槽位，跳过
                continue
            vals = await asyncio.gather(*[
                by_name[f].read_value() if f in by_name else asyncio.sleep(0, result="")
                for f in FIELDS
            ])
            rec = dict(zip(FIELDS, vals))
            latest[rec["AssetID"]] = rec  # 时间升序，后面的覆盖前面的 = 最新
        for aid, rec in latest.items():
            print("事件状态:", aid, rec["Level"], rec["CreatedAt"])

        # ---------- 4. 订阅 KPI 值变化（可选） ----------
        class Handler:
            def datachange_notification(self, node, val, data):
                print("变化:", node, val, data.monitored_item.Value.SourceTimestamp)

        sub = await client.create_subscription(1000, Handler())
        try:
            await sub.subscribe_data_change(node)
            await asyncio.sleep(10)
        finally:
            await sub.delete()

asyncio.run(main())
```

UAExpert 中无需代码：连接 `opc.tcp://192.168.30.100:4840`（安全选 None、匿名），展开 `Objects → DTAo` 即可浏览；把 KPI 变量拖入 Data View 可实时看值，拖到 Subscription 可订阅变化。

---

## 8. 与 REST / MQTT 的对比

| 维度 | OPC UA | REST API | MQTT |
| --- | --- | --- | --- |
| 连接 | `opc.tcp://IP:4840` | `https://IP/dta-onsite/api` | MQTT Broker |
| 认证 | 匿名 / 用户名密码 / 证书 | JWT Token | MQTT 凭据 |
| 数据形态 | 地址空间节点，快照式 | RESTful 资源 | Topic 推送 |
| 刷新 | 60 秒快照 + 订阅变化 | 实时调用 | 事件驱动推送 |
| KPI 数值 | ✅ 支持（33 个） | ✅ 支持 | ✅ 支持 |
| HealthStatus | ✅ 支持 | ✅ 支持 | — |
| 越限告警 Events | ✅ 支持（200 槽位快照） | ✅ 支持（完整事件流 + 增量游标） | — |
| 智能诊断红黄绿灯 | ❌ **实测未发布** | ✅ `/analytics/{taskId}/progress` | — |
| 频谱 / 报告 | ❌ 不支持 | ✅ 支持 | — |
| 层级信息 | ✅ 文件夹层级直观 | 需 `parent_id` 回溯 | 需自己映射 |
| 写操作 | ❌ 只读 | ✅ 配置类接口 | — |
| 适合场景 | 工控生态（SCADA / WinCC / PLC）接入 | 灵活集成、完整功能 | 实时推送、轻量订阅 |

**选型建议：** 若客户系统已有 OPC UA 栈（SCADA / MES / WinCC），优先用 OPC UA 拿 KPI + 越限告警；若同时需要智能诊断红黄绿灯，需 OPC UA + REST 混合使用。

---

## 9. 注意事项与限制

1. **只读**：客户端不能写任何节点；配置类操作必须走 REST。
2. **60 秒快照**：KPI 值和事件都是周期性快照更新，不是毫秒级实时数据；`SourceTimestamp` 是数据源时间戳，客户端应检查其新鲜度。
3. **Events 只有 200 个固定槽位，且只填前几条**：必须按 `EventID` 非空判断有效性；这是"最近事件"快照，历史追溯请用 REST。
4. **Events 按时间升序**，与 REST `/events` 的倒序相反；取最新状态要取索引最大的有效事件。
5. **`PlantItemUUID` 实测为空**：不要依赖它定位设备；用 `AssetID` 或 OPC UA 路径反查。
6. **诊断结果未发布**：现场 V2.2 未发现 `Analytics` 节点，智能诊断红黄绿灯必须走 REST；集成前务必实际浏览目标现场确认。
7. **数组型 KPI 无值**：`a(f)` / `v(f)` / `e(f)` 等只有空对象节点，频谱曲线请用 REST `/data/timeseries` 或报告接口。
8. **根节点大小写**：实际 BrowseName 是 `DTAo`（小写 o），不是手册里写的 `DTAO`，脚本里按 `DTAo` 查找。
9. **网络安全**：现场当前无安全 + 匿名；生产环境务必启用 Sign & Encrypt + 强密码 + 证书，并限制 4840 端口仅在 OT 网段可达。
10. **服务器重启**：在 Settings → OPC-UA server 修改配置并保存后，OPC UA 网关会重启，客户端需重连。

---

## 10. 集成检查清单

- [ ] 已确认目标现场 OPC UA 服务器已启用（Settings → OPC-UA server，端口 4840）
- [ ] 已用 UAExpert 或客户端连上，确认安全模式与认证方式
- [ ] 已浏览 `Objects → DTAo` 确认节点树（注意大小写 `DTAo`）
- [ ] 已确认现场是否发布 `Analytics` 节点；若无，诊断结果改用 REST
- [ ] KPI 读取按 `ns=3;s=<asset-id>-<kpi名>` 拼接，或用树遍历
- [ ] 已检查 `SourceTimestamp` 新鲜度（快照约 60 秒）
- [ ] Events 按 `EventID` 非空判断有效槽位，按时间升序取最新
- [ ] 事件状态按 `Level` 映射：`alarm`=红、`warning`=黄、`info`=已恢复
- [ ] 未依赖 `PlantItemUUID` 做设备定位
- [ ] 生产环境已启用安全模式 + 证书，4840 端口未暴露公网
- [ ] 已实现断线重连（服务器配置变更会重启网关）
