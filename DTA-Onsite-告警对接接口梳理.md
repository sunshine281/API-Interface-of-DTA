# DTA Onsite 告警对接第三方系统 — 接口梳理

> 依据：现场设备实测（`https://192.168.30.100`，API 版本 2.2.0）+《DTA Onsite Monitoring System Manual》V2.2 09/2026
> 实测时间：2026-11-27　API 规范：`/dta-onsite/api/openapi.yaml`（80 个端点）

---

## 0. 结论先行

DTA Onsite 提供三条通道把告警送出去，各自定位不同：

| 路线 | 协议 / 端口 | 适合场景 | 实时性 | 推荐度 |
|---|---|---|---|---|
| **A. REST 事件轮询** | HTTPS 443，`/events` | 大多数第三方系统（MES / 自研平台 / 数据库落库） | 轮询间隔决定（建议 30–60 s） | ⭐⭐⭐⭐⭐ 首选 |
| **B. MQTT 订阅** | 8883（TLS）/ 1883 | 已有 Kafka/MQTT 中台，要高实时 | 秒级 | ⭐⭐⭐⭐ 有中台就用 |
| **C. OPC UA 浏览** | 4840（默认关闭） | 工厂 SCADA / WinCC / 已有 OPC UA 栈 | 60 s 快照 | ⭐⭐⭐ 工控生态内用 |

**核心结论**：告警主体走 `GET /events`（配合 `GET /events/has-newer` 做增量），智能分析的"红黄绿"结论走 `GET /analytics/{taskId}/progress` 或 `/data/timeseries`。

**两个必须先知道的事实**（第 6 节详述）：
1. 事件里**没有工厂层级 ID**，必须靠 `/bindings` + `/assets` + `/plant-items` 自己拼映射；
2. KPI 级告警挂在 `cmcalc` 子资产上，绑定却在上级 `cmchan`，**必须沿 `parent_asset_id` 向上爬**——不爬链定位率为 0。

---

## 1. 接入准备

### 1.1 认证（JWT Bearer）

```http
POST /dta-onsite/api/login
Content-Type: application/json

{ "username": "<账号>", "password": "<安装时生成的 DTAOnsite Web UI 密码>" }
```

返回：

```json
{ "token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9..." }
```

后续所有请求加头：`Authorization: Bearer <token>`

- Token 是 JWT，有效期约 **1 年**（实测 payload 里 `exp`），但**不要依赖这个**，按会话管理，401 就重登。
- `/login` 和 `/openapi` 是仅有的两个免认证端点。
- Token 失效：`POST /auth/logout`；改密码：`PUT /auth/change-password`；查历史密码：`GET /auth/latest-passwords/{username}`。
- 建议为第三方系统建**独立账号**，不要共用 `dtaoclient`。

### 1.2 TLS 证书

设备是**自签证书**。第三方系统二选一：

- 生产环境：从 `GET /system/certificates` 拿到证书链，导入调用方的信任库；
- 调试环境：临时跳过校验（Python `verify=False` / curl `-k`），**不要带到生产**。

### 1.3 授权检查

振动参数和频谱数据需要许可证，原始数据免费。接之前先确认：

```http
GET /system/license
```

---

## 2. 三条路线怎么选

### 路线 A：REST 事件（推荐）

优点：无需额外中间件、支持过滤/分页/全文搜索、有稳定游标、能回溯历史（实测设备已存 13,413 条事件）。
缺点：本质是轮询，实时性取决于频率。

### 路线 B：MQTT

DTA Onsite 内部就是 MQTT 总线（Databus）。第三方作为 MQTT client 连上去订阅即可。

| 用途 | Topic | 说明 |
|---|---|---|
| 事件/告警 | `dtao/events` | 告警实时推送主通道 |
| 适配器健康 | `dtao/adapters/cmsw/status` | retained 消息，5 分钟更新一次 |
| 实时采集数据 | `dtao/adapters/<cmsw\|cmiot\|opcua>/assets/<asset-id>/data` | 按资产取瞬时数据 |

- 端口：**8883**（TLS）/ **1883**（CM IOT 内置 broker 默认口）
- 资产订阅模型：先注册父资产 → 发现子资产 → 注册目标资产 → 订阅
- 注意：`CMCHAN`（通道原始数据）周期 15/60 分钟，`CMCALC`（计算 KPI）周期 10 秒

> ⚠️ 以上 topic 与端口来自手册第 7 章，**未在本机实测**（需要 MQTT 客户端凭据）。落地前请用 MQTTX 之类的工具验证一次。

### 路线 C：OPC UA

- 端口 **4840**，**默认关闭**，需在「Settings → OPC-UA server」打开
- **只读**（客户端不能写）
- 地址空间根节点 `DTAO`，下挂工厂层级
- 刷新周期 **60 秒**（快照式，不是事件驱动）
- 可发布：`HealthStatus` / `KPIs` / `Analytics` / `Events`
- Events 字段：`EventID`、`Source`、`Type`、`Level`、`Message`、`AssetID`、`PlantItemUUID`、`CreatedAt`
  → **注意：OPC UA 的 Events 带 `PlantItemUUID`，比 REST 的 `/events` 多了层级信息**，如果层级映射是硬需求，OPC UA 反而省事

---

## 3. 路线 A 详解：事件接口

### 3.1 `GET /events` 参数全表

| 参数 | 类型 | 说明 |
|---|---|---|
| `severityTypes` | array | **级别过滤，真正有效的参数**。值：`info` / `warning` / `alarm` |
| `eventTypes` | array | 事件类型过滤，见 3.3 枚举 |
| `assetIds` | array | 按资产 ID 过滤（可重复传或逗号分隔） |
| `plantItemIds` | array | 按工厂项 ID 过滤 |
| `from` / `to` | string | RFC3339 时间窗，**必须成对使用** |
| `page` | int | 页码，1 起 |
| `pageSize` | int | 默认 **200**，最大 **1000** |
| `snapshotCreatedAt` / `snapshotId` | string | 翻页锚点，翻到第 2 页起必传，否则结果不稳定 |
| `searchTerm` | string | 全文搜索（message 和属性值） |
| `matchMissingAssetName` | bool | 包含资产名缺失的事件 |

> 🔴 **坑 1**：OpenAPI 里没定义 `level` 参数，但传了不报错、也**不生效**（实测传 `level=alarm` 仍返回 `info` 事件）。**必须用 `severityTypes`**。

> 🔴 **坑 2**：`assetIds` / `sourceIds` 这类数组参数，逗号分隔在部分端点上会被当成一个整体字符串。**统一用重复参数**（`?sourceIds=a&sourceIds=b`）最稳。

### 3.2 返回结构

```json
{
  "events": [ /* ... */ ],
  "hasNewer": false,
  "statistics": {
    "total": 13413,
    "warnings": 0,
    "errors": 1568,
    "info": 11845
  },
  "snapshot": {
    "createdAt": "2026-11-27T07:23:33.000Z",
    "id": "ead2f19e-03fa-3f30-90c4-38700a30c0a3"
  }
}
```

- `statistics.errors` 对应的就是 `alarm` 级别（命名不一致，注意）
- `snapshot` 是本次结果的游标锚点，**增量同步全靠它**

### 3.3 事件对象

```json
{
  "id": "ead2f19e-03fa-3f30-90c4-38700a30c0a3",
  "source": "adaptercmsw",
  "level": "info",
  "type": "asset-change",
  "message": "Asset[cmcalc#ActualValue] state : inuse -> inuse",
  "created_at": "2026-11-27T07:23:33.000Z",
  "propertyList": [
    { "key": "asset-id",   "value": "58d7bc41-ad67-4d47-8f06-00d2d6d4a056", "type": "string" },
    { "key": "asset-name", "value": "ActualValue", "type": "string" },
    { "key": "asset-type", "value": "cmcalc", "type": "string" },
    { "key": "from-state", "value": "inuse", "type": "string" },
    { "key": "to-state",   "value": "inuse", "type": "string" },
    { "key": "translation-key", "value": "TRANSLATION_KEY_ASSET_STATE_CHANGE", "type": "string" }
  ]
}
```

**枚举值：**

| 字段 | 取值 |
|---|---|
| `source` | `adaptercmsw`（CM VIB/FPP 适配器）、`adaptercmiot`、`adapteropcua`、`taskruntime`（监测任务，告警主要来源）、`apigateway` |
| `level` | `info` / `warning` / `alarm` |
| `type` | `common`、`asset-change`、`entity-update-failure`、`threshold-violation-update`、`databus-response`、`health-status`、`system-failure` |

> 🔑 **真正关注的告警**：`level=alarm|warning` 且 `type=threshold-violation-update`（KPI 超阈值）。这台设备还在调试期，1000 条样本里只有 `entity-update-failure` 和通信类 `databus-response` 告警，阈值类暂无样本。

**propertyList 实测字段字典**（1000 条样本统计）：

| key | 出现次数 | 含义 |
|---|---|---|
| `translation-key` | 1000 | 消息的 i18n 键，**第三方做多语言映射用这个，别解析 message** |
| `correlation-id` | 579 | 命令关联 ID |
| `response-code` | 579 | `success` / `failure` |
| `asset-id` | 431 | 资产 UUID |
| `asset-name` | 431 | 资产名 |
| `asset-type` | 421 | `cmsw` / `cmvib` / `cmfpp` / `cmchan` / `cmcalc` / `cmiot` |
| `from-state` / `to-state` | 371 | 状态迁移 |
| `task-id` / `task-name` | 367 | 监测任务 ID / 名称 |
| `task-type` | 147 | `record-data` 等 |
| `details` | 69 | 失败详情 |
| `error` | 11 | 错误信息 |

### 3.4 增量同步：`GET /events/has-newer`

```http
GET /events/has-newer?snapshotCreatedAt=<上次 snapshot.createdAt>&snapshotId=<上次 snapshot.id>
```

```json
{ "hasNewer": true }
```

- 两个锚点参数**必传**，不传直接返回 `false`
- 过滤参数与 `/events` 一致 → 可以只关心 `severityTypes=alarm`
- 开销远小于拉全量，**每 30 s 探一次、有变化再拉数据**是性价比最高的模式

### 3.5 分页稳定性

第 1 页返回 `snapshot`；翻第 2 页起必须带上：

```
&page=2&snapshotCreatedAt=<snapshot.createdAt>&snapshotId=<snapshot.id>
```

不带锚点直接翻页，期间有新事件插入会导致**重复或漏读**。

### 3.6 反向注入事件（可选）

```http
POST /events/has-newer     ← 路径名有点怪，但 summary 是 "Fire event"
Content-Type: application/json

{ "level": "info", "type": "common", "message": "第三方系统联通性测试" }
```

可用于**链路连通性自检**——让第三方能确认自己写入了 DTA Onsite 的日志流。
（此端点来自 OpenAPI 定义，未实测，避免污染现场日志。）

---

## 4. 智能分析结果怎么取

你截图里的 `Bearing fault / Misalignment / Unbalancing` 三个卡片，以及“Training 6% / 即时严重程度评分 0%”，对应接口：

### 4.1 实时状态：`GET /analytics/{taskId}/progress`

```json
{
  "task_id": "10ecd00e-851f-4ddd-b679-b2d5964fa3b9",
  "state_key": "Training",
  "percentage": 0,
  "ready": false,
  "traffic_light": 0,
  "fault_severity_score": 0
}
```

**红黄绿灯编码（关键）**：

| 值 | 含义 | 建议动作 |
|---|---|---|
| `0` | 灰 / unknown —— 模型未就绪或无结果 | 不推送告警 |
| `1` | 绿 —— 状态在预期范围内 | 正常 |
| `2` | 黄 —— 需要关注 | 推送 warning |
| `3` | 红 —— 临界，需现场检查 | 推送 alarm |

**严重程度评分分级**（手册 6.4 节）：≤20% 正常 ／ 20%–80% 警告 ／ >80% 错误。

> 训练期（Bearing 最长 30 天）会一直返回 `traffic_light=0`，第三方要能区分“灰”和“故障”，别把 0 当异常报。

### 4.2 历史曲线：`GET /data/timeseries`

```
GET /data/timeseries?sourceIds=<analytics-task-uuid>&from=<RFC3339>&to=<RFC3339>
    &aggregationPeriod=1h&includeMinMax=true
```

- `sourceIds` **最多 5 个**
- `aggregationPeriod`：`1m` / `5m` / `10m` / `15m` / `30m` / `1h` / `6h` / `12h` / `1d`
- `includeMinMax=true` 时每个点附带 min/max

返回：

```json
{
  "from": "2026-11-27T00:00:00Z",
  "to": "2026-11-27T08:00:00Z",
  "aggregation": { "applied": false },
  "data": [{
    "source_id": "0385b179-3844-46c1-9ce5-b51482ceaa7b",
    "data_points": [{
      "metaData": { "key": "aPeak", "type": "float", "unit": "m", "precision": "4" },
      "value": "0.00253",
      "datetime": "2026-11-27T00:00:06.023Z",
      "datetime_src": "2026-11-27T00:00:06.023Z",
      "aggregation_method": "none"
    }]
  }]
}
```

> ⚠️ `value` 是**字符串**，带 `precision` 精度信息，自己转换时注意别丢精度。

### 4.3 字段发现：`GET /data/sources`

**强烈建议：不要硬编码字段名**。先用这个接口查目标资产有哪些数据点：

```
GET /data/sources?sourceIds=<id1>&sourceIds=<id2>&recursive=true
```

返回 `dataPointMetadataList`，每个字段带 `type` / `unit` / `precision`。

**三类分析任务的完整字段清单（实测导出）：**

**Bearing（轴承）**
```
bearing_kpi__kpi_value                        float
bearing_kpi__rotation_speed_rpm               float  rpm
bearing_kpi__vrms_mm_per_s                    float
bearing_kpi__supported_speed_range_boolean    bool
bearing_scoring__traffic_light                float  enum   ← 红黄绿灯
bearing_scoring__outlier_percentage           float
bearing_scoring__vrms_mean                    float
bearing_scoring__fault_severity_score         float          ← 严重程度
bearing_scoring__supported_speed_range_percent float         ← 转速覆盖度（可信度指标）
```

**Misalignment（对中）**
```
misalignment_kpi__vrms_mm_per_s               float
misalignment_kpi__duration_s                  float
misalignment_kpi__harmonic_peak_1 .. 4        float          ← 1~4 阶谐波峰值
misalignment_kpi__misalignment_score          float
misalignment_kpi__rotation_speed_rpm          float  rpm
misalignment_kpi__supported_speed_range_boolean bool
misalignment_scoring__vrms_mean               float
misalignment_scoring__kpi_mean                float
misalignment_scoring__duration_s              float
misalignment_scoring__traffic_light           float  enum
misalignment_scoring__fault_severity_score    float
misalignment_scoring__supported_speed_range_percent float
```

**Unbalance（不平衡）**
```
unbalance_kpi__vrms_mm_per_s                  float
unbalance_kpi__duration_s                     float
unbalance_kpi__peak_ratio_1x_2x               float          ← 1X/2X 峰值比
unbalance_kpi__speed_mean                     float
unbalance_kpi__supported_speed_range_boolean  bool
unbalance_scoring__vrms_mean                  float
unbalance_scoring__kpi_mean                   float
unbalance_scoring__duration_s                 float
unbalance_scoring__traffic_light              float  enum
unbalance_scoring__fault_severity_score       float  enum
unbalance_scoring__supported_speed_range_percent float
```

**通道 KPI（cmcalc 资产，截图下半部分）**：字段由设备侧 `calculated_kpis` 配置决定，实测样例只有 `aPeak`、`speed-rpm`；你截图里的峭度（Kurtosis）、峰值加速度（aPeak2Peak）、脉冲指数（ImpulseIndex）、偏度（Skewness）都是可配的 KPI 项。**所以必须走 `/data/sources` 动态发现**。

---

## 5. 阈值触发规则（决定告警长什么样）

`GET /tasks/{id}/thresholds` 可查当前阈值配置，四类：

| `type` | 用途 | 关键字段 |
|---|---|---|
| `timeseries` | 时域 RMS 类（vrms / arms / apeak / kurtosis…） | `warningLevel` / `alarmLevel` |
| `spec-bands` | 固定频带（与转速无关） | `bands[]`：`fromHz`、`toHz`、`warningLevel`、`alarmLevel` |
| `spec-speed` | 转速相关倍频（1X/2X…） | `speeds[]`：`speedFactor` + 阈值 |
| `spec-bearing` | 轴承故障频率 | `bearings[]`：`type`（`BPFO`/`BPFI`/`BSF`/`FTF`/`FaultMotorSpeedHertz`）+ `speedFactor` |

附加：`hysteresisPct` / `hysteresisRaw`（回差，防抖动）、`frequencyTolerancePct` / `frequencyToleranceRaw`（频率容差）。

> 对接时的价值：第三方要展示“当前阈值”，或者做告警去抖，直接读这里，别自己猜。

---

## 6. 告警怎么关联到设备（最容易翻车的一环）

### 问题

`/events` 返回的事件里，**只有 `asset-id` / `task-id`，没有 `plantItemId`，也没有工厂层级路径**。
（1000 条样本里，含 `plant` / `area` / `machine` 关键字的属性键数量 = **0**）

而你截图里的层级是：`The Plant → process1 → MIXing 2 → M_2.1 → Motor 2.1 → Bearing fault`。

### 解法：三张表 + 一次向上爬

```
① /assets                          资产树：asset_id → parent_asset_id（向上爬用）
② /bindings                        绑定：asset_id / task_id  ⟷  plant_item_id
③ /plant-items/hierarchy           plant_item_id → 名称（在 propertyList 里）+ parent_id
```

**链路：`asset-id` → 向上爬到第一个有绑定的资产 → `plant_item_id` → `parent_id` 回溯出路径**

```text
cmcalc:Kurtosis(已被删)
   └─ 爬不到，放弃

cmcalc:aPeak (0385b179)
   └─ cmchan:c428598e  ← 有绑定
         └─ plant_item:PUMP → The Plant/process1/Mixing 2/M 2..1/PUMP

task:10ecd00e (Bearing fault)
   └─ task-to-plant 直接命中 → Motor 2.1 [de-vertical]
```

> 🔴 **坑 5（最关键）**：KPI 级告警（阈值超标最常见的形态）挂在 **`cmcalc`** 资产上，而 `/bindings` 里的绑定往往在**上级 `cmchan`/`cmsw`** 上。**必须沿 `parent_asset_id` 向上爬**，否则绝大多数告警都会定位失败。实测：不爬链时定位率 0%，爬链后 568 条告警中 108 条准确定位。

> 🔴 **坑 6**：历史事件的 `asset-id` 可能**已经被删除**（设备重配过）。实测 `/assets` 共 54 条，但事件里出现的 `Kurtosis`、`aPeak2Peak` 等资产单查返回 `404 Asset not found`。第三方必须容忍"资产已失效"，不要因此丢事件或报错。

**`GET /bindings`** 返回**两种**绑定，都要用：

```json
[
  {
    "binding": {
      "id": "136b70bc-7900-4fc6-a658-901f890d8544",
      "plant_item_id": "137ba0e2-c88d-4984-b068-dd81ddba1500",
      "asset_id": "cbc1d24f-5e73-4baa-8d92-65c663710d2b",
      "binding_type": "asset-to-plant",
      "binding_location": "de-horizontal"
    },
    "status": "active",
    "updated_at": "2026-11-24T04:58:43.784Z"
  },
  {
    "binding": {
      "id": "5477a441-7546-41cb-afd8-e0a3a5ba8dfd",
      "plant_item_id": "c411e936-7419-4168-85e0-a92ed1a7ac12",
      "task_id": "10ecd00e-851f-4ddd-b679-b2d5964fa3b9",
      "binding_type": "task-to-plant",
      "binding_location": "nde-vertical",
      "propertyList": [
        { "key": "channel_id",  "value": "84e42d10-...", "type": "string" },
        { "key": "displayname", "value": "Motor bearing", "type": "string" },
        { "key": "task_type",   "value": "analytics-bearing", "type": "string" }
      ]
    },
    "status": "active",
    "updated_at": "2026-11-11T10:02:52.564Z"
  }
]
```

| `binding_type` | 关联键 | 用途 |
|---|---|---|
| `asset-to-plant` | `asset_id` → `plant_item_id` | 事件里的 `asset-id` 走这条 |
| `task-to-plant` | `task_id` → `plant_item_id` | 事件里的 `task-id`、以及分析任务走这条 |

- `binding_location`：`de-horizontal` / `de-vertical` / `nde-horizontal` / `nde-vertical` → **正好对应截图里“驱动端, 垂直”**
- `task-to-plant` 的 `propertyList` 里带 `displayname`（如 `Bearing fault`）和 `task_type`（如 `analytics-bearing`）→ **这正是你截图里三张卡片的标题来源**

> ✅ 实测验证：用这套方法跑出来，`Bearing fault` / `Misalignment` / `Unblancing` 三个分析任务都正确解析到
> `The Plant / process1 / Mixing 2 / M 2..1 / Motor 2.1`，位置 `de-vertical`，与 UI 截图完全一致。

> ⚠️ **不是所有告警都能定位到设备**：实测的 65 条 alarm 里，全部挂在 `CMSW1` 这类适配器层资产上，`/bindings` 里查不到对应 plant item。系统级/通信级告警（`source=adaptercmsw` + `asset-type=cmsw`）本来就不属于工厂层级，第三方要设计成“可无归属”的告警，别强制要求设备字段。

**`GET /plant-items/hierarchy`** 返回**扁平数组**（不是嵌套树，但带 `parent_id`，可以自己建树）：

```json
[{
  "plantItem": {
    "id": "137ba0e2-c88d-4984-b068-dd81ddba1500",
    "parent_id": "bb428af9-a8f5-43ba-b2a0-c2fe4e509442",
    "type": "motor",
    "sub_type": "asynchronous",
    "propertyList": [
      { "key": "name", "value": "Motor 2.1", "type": "string" },
      { "key": "description", "value": "电机2.1", "type": "string" },
      { "key": "motorClass", "value": "Medium (>15 to 300 kW)", "type": "string" },
      { "key": "fixedSpeed", "value": "200", "type": "float" },
      { "key": "lastMaintenanceDate", "value": "2026/11/17", "type": "string" }
    ]
  },
  "status": "inactive",
  "updated_at": "2026-11-27T07:23:32.844Z"
}]
```

> 🔴 **坑 3**：三个反直觉点——① 是**扁平数组**，没有 `children` 嵌套；② 字段名是 `parent_id`（下划线）**不是** `parentId`；③ **名称藏在 `propertyList` 里**（`key="name"`），顶层没有 `name` 字段。用 `parent_id` 本地建索引即可还原完整路径。

> 💡 **更省事的做法**：`GET /plant-items/{id}` 直接返回祖先链，一次调用拿到完整路径：

```json
{
  "ancestors": ["bb428af9-...", "26a465ec-...", "144aa5a6-..."],
  "children": [],
  "descendants": [],
  "record": { "plantItem": { "...": "..." }, "status": "healthy" }
}
```

`ancestors` 是**自底向上**排列（父 → 祖父 → …），不含自身。

> 🔴 **坑 4**：`analytics-bearing` / `analytics-unbalance` / `analytics-misalignment` 也是 **plant item 的一种类型**，它们的 `id` 可以直接当 `/analytics/{taskId}/progress` 的 `taskId` 用。实测：`10ecd00e-851f-4ddd-b679-b2d5964fa3b9` 既是 hierarchy 里的分析节点，也是 progress 接口的 taskId。
> 反过来说，**`asset-id` 和 `plantItemId` 是两套 UUID，混用必错**。

层级 `type` 取值：`plant`、`process-area`、`machine`、`drivetrain`、`motor`、`load-machine`、`cmchan`、`analytics-bearing`、`analytics-unbalance`、`analytics-misalignment`

---

## 7. 实测踩坑清单

| # | 坑 | 现象 | 对策 |
|---|---|---|---|
| 1 | **必须向上爬资产链** | `cmcalc` 上的 KPI 告警在 `/bindings` 里查不到 | 沿 `parent_asset_id` 爬到第一个有绑定的祖先 |
| 2 | **历史事件引用已删资产** | 事件里的 `asset-id` 单查返回 404 | 查不到就跳过，保留原始 asset-id 落库 |
| 3 | `level` 参数无效 | 传 `level=alarm` 仍返回 `info` | 用 `severityTypes=alarm` |
| 4 | 数组参数逗号分隔失效 | `/data/sources?sourceIds=a,b,c` 返回 `[]` | 一律用重复参数 |
| 5 | 事件无层级信息 | 只有 `asset-id`，没有工厂路径 | `/bindings` + `/plant-items/hierarchy` 自建映射 |
| 6 | hierarchy 结构反直觉 | 扁平数组、字段叫 `parent_id`、name 在 `propertyList` 里 | 用 `parent_id` 本地建索引回溯；或 `GET /plant-items/{id}` 拿 `ancestors` |
| 7 | 两套 UUID | `asset-id` ≠ `plantItemId` | 严格区分，别当同一个 |
| 8 | `statistics.errors` 命名 | 叫 errors，实际是 alarm 数 | 映射时注意 |
| 9 | 分页不稳定 | 不带 snapshot 翻页会重复/漏读 | 翻页必带锚点 |
| 10 | `value` 是字符串 | 数值字段返回 `"0.00253"` | 手动转 float，注意 precision |
| 11 | 自签证书 | HTTPS 握手失败 | 导入证书，别裸奔 `-k` 进生产 |
| 12 | 训练期全是灰灯 | `traffic_light=0`，`ready=false` | 灰 ≠ 故障，单独处理，别推告警 |

> 定位率实测：`alarm + warning` 共 568 条，其中 **108 条能定位到具体设备**（19%）。剩下 460 条是 `cmsw` 适配器级告警和已删资产的僵尸事件，**本身就不归属任何工厂节点**——这是数据现实，不是 bug。第三方系统要把「无归属告警」当作正常类别设计。

---

## 8. 参考实现（Python 增量拉取告警）

```python
"""DTA Onsite 告警增量拉取 —— 零第三方依赖，现场实测可运行
   Python 3.x 标准库；若用 requests，替换 call() 即可。
"""
import json, ssl, time, urllib.parse, urllib.request

BASE = "https://192.168.30.100/dta-onsite/api"   # 换成现场 IP
TOKEN = None

# 生产环境：把设备证书导入信任库，并删掉下面这行
_CTX = ssl._create_unverified_context()


def call(path, params=None, method="GET", body=None):
    url = BASE + path
    if params:
        url += "?" + urllib.parse.urlencode(params, doseq=True)  # doseq：数组展开为重复参数
    data = json.dumps(body).encode() if body else None
    headers = {"Content-Type": "application/json"}
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, context=_CTX, timeout=30) as r:
        return json.loads(r.read())


def login(user, password):
    global TOKEN
    TOKEN = call("/login", method="POST",
                 body={"username": user, "password": password})["token"]


def has_new(snapshot):
    """增量探测：只问'有没有更新的'，开销极小"""
    if not snapshot:
        return True
    return call("/events/has-newer", {
        "severityTypes": ["alarm", "warning"],
        "snapshotCreatedAt": snapshot["createdAt"],
        "snapshotId": snapshot["id"],
    }).get("hasNewer", False)


def collect_since(snapshot=None, page_size=1000):
    """拉取自 snapshot 之后的新事件，自动翻页。返回 (事件列表, 新游标)"""
    out, snap, page = [], snapshot, 1
    while True:
        p = {"severityTypes": ["alarm", "warning"],
             "pageSize": page_size, "page": page}
        if page > 1 and snap:                 # 翻页必须带锚点，否则重复/漏读
            p["snapshotCreatedAt"] = snap["createdAt"]
            p["snapshotId"] = snap["id"]
        data = call("/events", p)
        evs = data.get("events", [])
        out.extend(evs)
        snap = data.get("snapshot") or snap
        if len(evs) < page_size:
            break
        page += 1
    return out, snap


# ---------------- 设备定位 ----------------

def build_maps():
    """返回 asset_id->binding、task_id->binding、plant_item_id->节点、asset_id->资产"""
    a2p, t2p = {}, {}
    for b in call("/bindings"):
        bd = b.get("binding") or {}
        if b.get("status") != "active":
            continue
        if bd.get("binding_type") == "asset-to-plant" and bd.get("asset_id"):
            a2p[bd["asset_id"]] = bd
        elif bd.get("binding_type") == "task-to-plant" and bd.get("task_id"):
            t2p[bd["task_id"]] = bd

    info = {}
    for it in call("/plant-items/hierarchy"):
        pi = it["plantItem"]
        props = {p["key"]: p["value"] for p in pi.get("propertyList", [])}
        info[pi["id"]] = {"name": props.get("name", ""),      # 名字在 propertyList 里
                          "type": pi["type"],
                          "parent_id": pi.get("parent_id"),
                          "status": it.get("status")}

    assets = {a["asset"]["id"]: a["asset"] for a in call("/assets")}
    return a2p, t2p, info, assets


def climb_to_bound(asset_id, assets, a2p, max_depth=8):
    """从子资产（cmcalc/cmchan）向上爬到第一个有 plant 绑定的祖先。
       KPI 级告警挂在 cmcalc 上，而绑定通常在上级 cmchan/cmsW —— 必须爬。"""
    cur, depth = asset_id, 0
    while cur and depth < max_depth:
        if cur in a2p:
            return cur, a2p[cur]
        a = assets.get(cur)
        if not a:                       # 资产可能已删除（历史事件），跳出
            break
        cur = a.get("parent_asset_id")
        depth += 1
    return None, None


def path_of(pid, info):
    """自底向上回溯：The Plant/process1/Mixing 2/M 2..1/Motor 2.1"""
    chain, cur, guard = [], pid, 0
    while cur and cur in info and guard < 20:
        chain.append(info[cur]["name"])
        cur = info[cur]["parent_id"]
        guard += 1
    return "/".join(reversed(chain))


def enrich(event, a2p, t2p, info, assets):
    """把一条原始事件补全成第三方可直接落库的结构"""
    props = {p["key"]: p["value"] for p in event.get("propertyList", [])}
    aid, tid = props.get("asset-id"), props.get("task-id")

    pid = bd = None
    if aid:
        _, bd = climb_to_bound(aid, assets, a2p)
    if not bd and tid:                                  # 回退到任务绑定
        bd = t2p.get(tid)
    if bd:
        pid = bd["plant_item_id"]

    return {
        "event_id":        event["id"],
        "time":            event["created_at"],
        "level":           event["level"],              # info / warning / alarm
        "type":            event["type"],
        "message":         event["message"],
        "i18n_key":        props.get("translation-key"),
        "asset_id":        aid,
        "asset_name":      props.get("asset-name"),
        "asset_type":      props.get("asset-type"),
        "task_id":         tid,
        "plant_item_id":   pid,
        "plant_item_name": info.get(pid, {}).get("name") if pid else None,
        "plant_path":      path_of(pid, info) if pid else None,
        "location":        bd.get("binding_location") if bd else None,
        # 无归属是正常情况：系统级/适配器级告警没有工厂节点
    }


if __name__ == "__main__":
    login("<user>", "<password>")
    a2p, t2p, info, assets = build_maps()

    events, snap = collect_since()          # 首次全量
    for e in events:
        print(enrich(e, a2p, t2p, info, assets))

    while True:                             # 之后增量轮询
        time.sleep(30)
        if has_new(snap):
            events, snap = collect_since(snap)
            for e in events:
                print(enrich(e, a2p, t2p, info, assets))
```

---

## 9. 其余可用端点（按需）

| 端点 | 用途 |
|---|---|
| `GET /statistics/plant-overall/asset-statistics` | 全厂统计（按资产类型/状态汇总），做看板用 |
| `GET /statistics/plant-items/{id}/asset-statistics` | 单节点统计 |
| `GET /system/containers-health` | 各容器健康度，做自身监控 |
| `GET /system/adapters/{type}/status` | 适配器状态（cmsw / cmiot / opcua） |
| `POST /system/adapters/{type}/reset` | 适配器重启 |
| `GET /reports` / `POST /reports` | 生成传动链健康报告（支持 `zh` 语言、按时间段） |
| `GET /reports/{id}/content` | 下载报告内容 |
| `GET /certificates/opcua_server` | 下载 OPC UA 服务器证书 |
| `GET /system/backup` | 备份系统配置 |

---

## 10. 一句话交付建议

**先用 REST**：`/events` 拿告警 + `/events/has-newer` 做增量 + `/bindings` 补设备归属。
**实时性不够再上 MQTT**（`dtao/events`）。
**层级信息不想自己拼，就走 OPC UA 的 Events**（自带 `PlantItemUUID`），代价是 60 秒刷新率和要开 4840 端口。

对接前务必确认三件事：
1. 许可证是否覆盖振动参数/频谱（`/system/license`）
2. 第三方账号单独建，别用 `dtaoclient`
3. 设备还在调试期的话，阈值类告警（`threshold-violation-update`）现在**没有样本可测**，得先配一条阈值跑通
