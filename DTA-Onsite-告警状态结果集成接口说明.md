# DTA Onsite 告警状态结果集成接口说明

| 项目   | 内容                                                                                                              |
| ---- | --------------------------------------------------------------------------------------------------------------- |
| 文档版本 | V1.1                                                                                                            |
| 发布日期 | 2026-11-30                                                                                                      |
| 适用对象 | 第三方系统开发工程师                                                                                                      |
| 适用系统 | Siemens Drivetrain Analyzer Onsite（DTA Onsite）Monitoring V2.2                                                   |
| 集成范围 | ① **告警状态结果**：智能诊断（轴承 / 不平衡 / 不对中的红黄绿灯与严重程度分数）+ 越限告警（阈值触发的 alarm / warning 状态）；② **KPI 实时数据**：通过 MQTT 订阅 KPI 测量值 |
| 不包含  | 全量告警事件日志流、频谱数据、报告、KPI 配置清单                                                                                      |

> 本文档覆盖两件事：**当前设备处于什么告警状态**（REST API），以及**KPI 测量值的实时推送**（MQTT）。越限告警以 `/events` 的 `threshold-violation-update` 事件为输入，但只取每个数据源的**最新一条状态**，不作为事件日志流使用。若后续需要接入逐条日志、频谱曲线或报告，再参考完整版接口文档。

---

## 目录

1. [集成范围](#1-集成范围)
2. [接入准备](#2-接入准备)
3. [核心接口](#3-核心接口)
4. [状态值与分级定义](#4-状态值与分级定义)
5. [设备定位](#5-设备定位)
6. [集成流程](#6-集成流程)
7. [参考实现](#7-参考实现)
8. [MQTT KPI 实时数据订阅](#8-mqtt-kpi-实时数据订阅)
9. [附录](#9-附录)

---

## 1. 集成范围

### 1.1 什么是"告警状态结果"

DTA Onsite 输出两类告警状态结果：

**A. 智能诊断状态** —— 对三类传动链故障持续评估，输出当前状态快照：

| 故障类型              | 说明        |
| ----------------- | --------- |
| 轴承故障（bearing）     | 滚动轴承的损伤状态 |
| 不平衡（unbalance）    | 转子质量偏心状态  |
| 不对中（misalignment） | 联轴器对中状态   |

每个用例输出两个核心值：

- **红黄绿灯 `traffic_light`**：诊断结论（正常 / 注意 / 故障 / 未就绪）
- **严重程度分数 `fault_severity_score`**：0–100 的故障严重度

**B. 越限告警状态** —— 当 KPI 测量值超过配置的阈值时，DTA 发出 `threshold-violation-update` 事件。第三方系统按「通道（工位）」聚合：每个 KPI 取**最新一条**事件作为当前越限级别，工位状态取其下所有 KPI 告警的最高等级，映射为红（alarm）/ 黄（warning）。**有告警的工位附带告警 KPI 明细（实测值 / 阈值 / 超出量）；无告警的工位只输出一行绿（正常），不输出 KPI 明细。**

两类结果统一以"当前状态"形态交给第三方系统：看板按设备聚合展示红黄绿灯，工单/通知按状态变化触发。**不需要处理事件日志流。**

### 1.2 与"告警事件"的区别

|      | 告警状态结果（本文档）                                                                          | 告警事件日志（不在范围）  |
| ---- | ------------------------------------------------------------------------------------ | ------------- |
| 数据形态 | 每个用例 / 每个数据源一个当前状态                                                                   | 逐条时间序列事件      |
| 典型接口 | `/analytics/{taskId}/progress`、`/events?eventTypes=threshold-violation-update`（只取最新） | `/events`（全量） |
| 用途   | 看板、状态监控、趋势                                                                           | 工单触发、日志追溯、审计  |
| 复杂度  | 低                                                                                    | 中（需增量游标、归属映射） |

---

## 2. 接入准备

### 2.1 API 基地址

```
https://<DTA-Onsite-IP>/dta-onsite/api
```

下文接口路径均相对此基地址。数据格式为 `application/json`，时间格式为 RFC 3339（如 `2026-11-27T07:23:33.000Z`）。

### 2.2 认证（JWT Bearer）

```http
POST /dta-onsite/api/login
Content-Type: application/json

{ "username": "<账号>", "password": "<密码>" }
```

响应：

```json
{ "token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9..." }
```

后续请求携带请求头：

```
Authorization: Bearer <token>
```

- `/login` 是免认证端点；收到 `401` 时客户端应重新登录。
- 建议为第三方系统创建独立账号，凭据通过配置文件或环境变量注入，不要硬编码。

### 2.3 TLS 证书

设备使用自签名证书。生产环境应通过 `GET /system/certificates` 获取证书链并导入信任库；调试阶段可临时跳过校验，但不得用于生产。

### 2.4 错误响应

异常时返回 JSON，例如 `{"error": "Invalid token"}`。常见状态码：`400` 参数错误、`401` 未认证、`404` 资源不存在、`500` 服务内部错误。客户端应对异常做重试与告警。

---

## 3. 核心接口

整个集成只需**三个接口**，流程极简：

```
GET /plant-items/hierarchy                         ① 找出诊断任务 / 构建设备路径
GET /analytics/{taskId}/progress                   ② 取智能诊断状态
GET /events?eventTypes=threshold-violation-update  ③ 取越限告警状态（按通道/工位聚合）
```

> 定位越限告警的设备路径、并把 KPI 归到所属工位时还需要 `GET /assets`（一次性拉取，用于把 KPI 资产 ID 映射到所属通道资产）。

### 3.1 发现诊断任务 `GET /plant-items/hierarchy`

诊断用例在工厂层级中是一种特殊节点，`type` 为以下三种之一：

```
analytics-bearing       轴承故障
analytics-unbalance     不平衡
analytics-misalignment  不对中
```

该接口返回扁平数组：

```json
[{
  "plantItem": {
    "id": "1b995a60-bb34-4abc-b64a-b7ca0efeede0",
    "parent_id": "137ba0e2-c88d-4984-b068-dd81ddba1500",
    "type": "analytics-bearing",
    "propertyList": [
      { "key": "name", "value": "Bearing fault" }
    ]
  },
  "status": "healthy",
  "updated_at": "2026-11-27T07:23:32.844Z"
}]
```

集成时筛选 `type` 属于上述三种的节点，取其 `id` 作为下一步的 `taskId`。名称位于 `propertyList` 中 `key="name"`。

> 注意：返回的是**扁平数组**，不是嵌套树；字段名是 `parent_id`（下划线），名称在 `propertyList` 里，顶层没有 `name` 字段。

### 3.2 获取告警状态 `GET /analytics/{taskId}/progress`

`taskId` 即上一步诊断节点的 `id`。

```http
GET /dta-onsite/api/analytics/1b995a60-bb34-4abc-b64a-b7ca0efeede0/progress
```

响应：

```json
{
  "task_id": "1b995a60-bb34-4abc-b64a-b7ca0efeede0",
  "state_key": "Training",
  "percentage": 7,
  "ready": false,
  "traffic_light": 0,
  "fault_severity_score": 0
}
```

| 字段                     | 类型     | 说明                                                   |
| ---------------------- | ------ | ---------------------------------------------------- |
| `task_id`              | string | 诊断任务 ID                                              |
| `state_key`            | string | 用例状态：`Training` / `Readiness` / `Ready` / `Active` 等 |
| `percentage`           | int    | 训练进度百分比                                              |
| `ready`                | bool   | 是否已就绪、可对外输出诊断结论                                      |
| `traffic_light`        | int    | 红黄绿灯编码，见 [第 4 章](#4-状态值与分级定义)                        |
| `fault_severity_score` | float  | 故障严重程度分数（0–100）                                      |

### 3.3 越限告警状态 `GET /events`

KPI 超过配置阈值时，DTA 发出 `threshold-violation-update` 事件。用 `eventTypes` 参数过滤，只取该类型：

```http
GET /dta-onsite/api/events?eventTypes=threshold-violation-update&size=100
```

响应（现场实测）：

```json
{
  "events": [{
    "id": "3c4e0f90-d39e-d539-91a9-92d44d3cad5e",
    "source": "taskruntime",
    "level": "alarm",
    "type": "threshold-violation-update",
    "message": "1 violation(s) for Datasource[PeakIndex] by Task[record-data (a6945a6f-fd51-4687-8508-c2c4ec127fa4)]",
    "created_at": "2026-11-30T07:10:51.000Z",
    "propertyList": [
      { "key": "asset-id",   "value": "d9f5c338-b04f-4350-9b28-3ec33459b753", "type": "string" },
      { "key": "asset-name", "value": "PeakIndex", "type": "string" },
      { "key": "details",    "value": "   datasource-id: d9f5c338-...\n   task-id: a6945a6f-...\n   violation(s):\n\t- [alarm] PeakIndex value: 2.011 (threshold: 2.000, delta=0.011)\n", "type": "string" },
      { "key": "task-id",    "value": "a6945a6f-fd51-4687-8508-c2c4ec127fa4", "type": "string" },
      { "key": "task-name",  "value": "record-data (a6945a6f-fd51-4687-8508-c2c4ec127fa4)", "type": "string" },
      { "key": "translation-key", "value": "TRANSLATION_KEY_THRESHOLD_VIOLATION_UPDATE", "type": "string" }
    ]
  }],
  "hasNewer": false,
  "statistics": { "total": 5, "warnings": 2, "errors": 3, "info": 0 },
  "snapshot": { "createdAt": "2026-11-30T07:10:51.000Z", "id": "3c4e0f90-d39e-d539-91a9-92d44d3cad5e" }
}
```

| 字段                                     | 类型     | 说明                                                                |
| -------------------------------------- | ------ | ----------------------------------------------------------------- |
| `level`                                | string | `alarm` → 红（超过报警阈值）；`warning` → 黄（超过警告阈值）；`info` → **告警恢复**通知，不产生告警   |
| `propertyList[].asset-id`              | string | KPI 数据源资产 ID，类型为 `cmcalc`                                         |
| `propertyList[].asset-name`            | string | KPI 名称，如 `PeakIndex`                                              |
| `propertyList[].details`               | string | 多行文本。触发时为 `violation(s)` 段（`[alarm]`/`[warning]` + 实测值、阈值、超出量 `delta`）；恢复时为 `recovered violation(s):` 段（`[info]` + 实测值、恢复阈值） |
| `propertyList[].task-id` / `task-name` | string | 触发越限的采集任务                                                         |

**取状态的规则（重要）**：`/events` 按**时间倒序**返回。取"当前"越限状态的方法：按 `asset-id`（KPI 资产）分组，**每个 KPI 只保留最新一条事件**（即首次出现的那条），其 `level` 就是该 KPI 当前的越限级别（`alarm`=红 / `warning`=黄 / `info`=已恢复）。后续步骤：

- 把 KPI 归到所属**通道（工位）**：用 `/assets` 中该 KPI 的 `parent_asset_id` 找到 `cmchan` 通道资产，其 `id` 即设备树中通道节点的 `id`；
- **输出全集 = 所有通道（`plant-items/hierarchy` 中 `type=cmchan` 的节点），每个工位一行**：
  - **有告警的工位**：工位状态取该通道下所有告警 KPI 的最高等级（红/黄），并在 `alarm_kpis` 里附带这些告警 KPI 的明细（`details` 中的实测值 / 阈值 / 超出量）；
  - **无告警的工位**：只输出一行绿（正常），`alarm_kpis` 为空，**不输出该工位下每个 KPI 的状态**。

> **告警恢复事件**：`level=info` 就是恢复通知，其 `details` 以 `recovered violation(s):` 开头，例如：
>
> ```
> recovered violation(s):
> - [info] PeakIndex value: 2.133 (threshold: 5.000)
> ```
>
> 其中 `threshold` 是**恢复判定阈值**（通常高于触发阈值，形成滞回，避免阈值附近反复触发/恢复）。因此"取最新一条"的规则天然覆盖了触发与恢复：最新一条是 `alarm`/`warning` → 工位红/黄；最新一条是 `info`（恢复）→ 工位绿。同一 KPI 在阈值附近波动时相邻两次轮询可能在红黄间切换，若看板希望更平稳可在第三方系统侧做短暂去抖（如连续 2 次同级才切换）。越限告警不带 0–100 分数，`severity_score` 恒为 `null`。若需历史越限日志，可用 `snapshot.createdAt` + `snapshot.id` 做增量游标。

### 3.4（可选）历史状态曲线 `GET /data/timeseries`

如需展示严重度趋势，可按时间窗取历史值：

```http
GET /data/timeseries
    ?sourceIds=<taskId>
    &from=<RFC3339>&to=<RFC3339>
    &aggregationPeriod=1h
```

- `sourceIds` 单次最多 5 个；`aggregationPeriod` 支持 `1m`/`5m`/`10m`/`15m`/`30m`/`1h`/`6h`/`12h`/`1d`。
- 返回的 `value` 为**字符串**，需自行转数值并注意精度。
- 仅当需要趋势图时接入，基础告警状态集成不需要。

---

## 4. 状态值与分级定义

### 4.1 红黄绿灯 `traffic_light`

| 值   | 颜色 | 含义          | 建议处理       |
| --- | -- | ----------- | ---------- |
| `0` | 灰  | 未就绪 / 无诊断结果 | **不产生告警**  |
| `1` | 绿  | 状态在预期范围内    | 正常         |
| `2` | 黄  | 需要关注        | 推送 warning |
| `3` | 红  | 临界，需现场检查    | 推送 alarm   |

### 4.2 严重程度分数 `fault_severity_score`

| 分数区间          | 等级    |
| ------------- | ----- |
| ≤ 20%         | 正常（绿） |
| > 20% 且 ≤ 80% | 警告（黄） |
| > 80%         | 故障（红） |

### 4.3 训练期处理（重要）

模型训练期间（轴承用例最长可能需要 30 天），接口会持续返回：

```json
{ "ready": false, "traffic_light": 0, "fault_severity_score": 0 }
```

> 此时 `fault_severity_score = 0` 表示"尚无诊断数据"，**不是"设备正常"**。第三方系统必须区分"未就绪（灰）"与"正常（绿）"：
>
> - `ready = false` 或 `traffic_light = 0` → 记录训练进度，不推送告警；
> - `ready = true` 且 `traffic_light > 0` → 按红黄绿灯输出诊断结论。

### 4.4 越限告警等级 `level`

| `level`   | 颜色 | 含义               | 建议处理       |
| --------- | -- | ---------------- | ---------- |
| `alarm`   | 红  | 实测值超过报警阈值        | 推送 alarm   |
| `warning` | 黄  | 实测值超过警告阈值（未达报警线） | 推送 warning |
| `info`    | 灰  | 系统提示             | 不产生告警      |

> `level` 与智能诊断的 `traffic_light` 是**两套独立编码**，不要混用。建议第三方系统用统一的 `severity_level` 字段表达红/黄/绿，另用 `source_type`（`diagnostic` / `threshold`）区分来源。

---

## 5. 设备定位

诊断任务节点本身就是工厂层级中的 `plantItem`，其 `parent_id` 指向被测设备。因此**直接用层级树回溯即可获得设备路径**，无需额外的绑定或资产接口。

```
诊断任务（analytics-bearing）
   └─ parent_id → 电机节点（motor）
         └─ parent_id → 传动链（drivetrain）
               └─ ... → 根节点（plant）
```

回溯示例（实测）：

```
Bearing fault  →  The Plant / process1 / Mixing 2 / M 2..1 / Motor 2.1
```


**回溯算法**：

```python
def path_of(node_id, nodes):
    """沿 parent_id 自底向上回溯完整路径"""
    chain, cur, guard = [], node_id, 0
    while cur and cur in nodes and guard < 20:
        chain.append(nodes[cur]["name"])
        cur = nodes[cur]["parent_id"]
        guard += 1
    return "/".join(reversed(chain))
```

其中 `nodes` 由 `/plant-items/hierarchy` 构建：`{id: {name, parent_id}}`，名称取 `propertyList` 中 `key="display_name"`（无则取 `name`）的值。

**越限告警的设备路径与工位归属**：事件里的 `asset-id` 是 `cmcalc` 类型 KPI 资产，**不是设备本身**。先用 `GET /assets` 查到该资产的 `parent_asset_id`（即 `cmchan` 通道资产，也就是一个"工位"），其 `id` 对应设备树中 `type=cmchan` 的节点，再按上面的 `path_of()` 沿 `parent_id` 回溯出完整路径。实测示例：

```
PeakIndex (cmcalc, d9f5c338-...)
   └─ parent_asset_id → CH3 (AI3) (cmchan，工位 c428598e-...)
         └─ The Plant / process1 / Mixing 2 / M 2..1 / PUMP / CH3 (AI3)
```

> `asset-id` 与 `plantItemId` 是两套 UUID；对 `cmchan` 类型两者恰好相同，对 `cmcalc` 类型必须通过 `parent_asset_id` 向上找。

> 同一工位下可有多个 KPI（如 CH3 (AI3) 下有 PeakIndex、aRMS、aPeak 等 9 个）。聚合时只输出工位一行，把其中真正告警的 KPI 明细放进 `alarm_kpis`；没有 KPI 告警的工位则只有状态行。

---

## 6. 集成流程

```
初始化：
  1. 登录获取 token
  2. 调用 /plant-items/hierarchy，构建节点索引
  3. 筛选三类诊断任务节点，记录 task_id 与设备路径
  4. 调用 /assets，构建 asset_id → parent_asset_id 索引（供越限告警定位）

持续运行（建议 5–15 分钟轮询一次）：
  5. 对每个 task_id 调用 /analytics/{taskId}/progress
  6. 若 ready = false → 仅记录训练进度，不产生告警
  7. 若 ready = true  → 按 traffic_light 与 fault_severity_score 生成状态记录
  8. 调用 /events?eventTypes=threshold-violation-update（按时间倒序返回）
     按 asset-id（KPI）分组，每个 KPI 只取最新一条：alarm → 红；warning → 黄；info 忽略
  9. 把告警 KPI 经 parent_asset_id 归到所属通道；以全部 cmchan 通道为基准输出：
     有告警的工位输出红/黄 + 告警 KPI 明细，无告警的工位只输出绿(正常)一行
  10. 以 (source_type, source_id) 为幂等键更新状态（每类只保留最新状态）
  11. 收到 401 → 重新登录并重试
```

### 关于轮询频率

告警状态是"快照"而非"事件"，无需高频轮询。建议 5–15 分钟一次；若只对趋势展示有需求，可配合 `/data/timeseries` 按小时聚合。

---


## 7. 参考实现

零第三方依赖的 Python 示例，仅覆盖告警状态结果：

```python
"""
DTA Onsite 告警状态结果集成示例（智能诊断 + 越限告警）
Python 3.x 标准库实现
"""
import json, ssl, time, urllib.parse, urllib.request

BASE = "https://<DTA-Onsite-IP>/dta-onsite/api"
TOKEN = None

# 生产环境应导入设备证书并删除下一行
_CTX = ssl._create_unverified_context()


def call(path, params=None, method="GET", body=None):
    url = BASE + path
    if params:
        url += "?" + urllib.parse.urlencode(params, doseq=True)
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


# ------- 诊断类型与状态映射 -------

ANALYTIC_TYPES = {
    "analytics-bearing":      "轴承故障",
    "analytics-unbalance":    "不平衡",
    "analytics-misalignment": "不对中",
}

TRAFFIC_LIGHT = {
    0: ("灰", "未就绪"),
    1: ("绿", "正常"),
    2: ("黄", "注意"),
    3: ("红", "故障"),
}

EVENT_LEVEL = {
    "alarm":   ("红", "故障"),
    "warning": ("黄", "注意"),
    "info":    ("灰", "提示"),
}


def severity_level(score):
    """严重度分级：≤20绿 / 20-80黄 / >80红"""
    if score is None:
        return "灰 (无数据)"
    if score <= 20:
        return "绿 (正常)"
    if score <= 80:
        return "黄 (注意)"
    return "红 (故障)"


def build_nodes(plant_items):
    """构建 {id: {name, parent_id, type}} 索引"""
    nodes = {}
    for it in plant_items:
        pi = it["plantItem"]
        pid = pi.get("id")
        if not pid:
            continue
        props = {p["key"]: p["value"] for p in pi.get("propertyList", [])}
        nodes[pid] = {
            "name": props.get("display_name", props.get("name", "")),
            "parent_id": pi.get("parent_id"),
            "type": pi.get("type"),
        }
    return nodes


def path_of(node_id, nodes):
    """沿 parent_id 回溯设备路径"""
    chain, cur, guard = [], node_id, 0
    while cur and cur in nodes and guard < 20:
        chain.append(nodes[cur]["name"])
        cur = nodes[cur]["parent_id"]
        guard += 1
    return "/".join(reversed(chain))


def collect_diagnostic_status(plant_items):
    """采集三类诊断任务的告警状态"""
    nodes = build_nodes(plant_items)
    result = []

    for tid, node in nodes.items():
        atype = node["type"]
        if atype not in ANALYTIC_TYPES:
            continue

        prog = call(f"/analytics/{tid}/progress")
        ready = prog.get("ready")
        light = prog.get("traffic_light")
        score = prog.get("fault_severity_score")

        color, meaning = TRAFFIC_LIGHT.get(light, ("?", "未知"))

        # 训练期评分无诊断意义，强制标灰，避免"0分=正常"误读
        if not ready or light == 0:
            sev = "灰 (未就绪)"
            valid = False
        else:
            sev = severity_level(score)
            valid = True

        result.append({
            "source_type": "diagnostic",
            "source_id": tid,
            "fault_type": ANALYTIC_TYPES[atype],
            "device_path": path_of(node["parent_id"], nodes),
            "diagnosis": f"{color} ({meaning})",
            "traffic_light": light,
            "severity_score": score,
            "severity_level": sev,
            "state_key": prog.get("state_key"),
            "training_progress": prog.get("percentage"),
            "valid": valid,
        })

    return result


def parse_violation(details):
    """从 details 多行文本中提取越限明细（实测值/阈值/超出量）"""
    lines = []
    for line in (details or "").splitlines():
        s = line.strip()
        if s.startswith("- [") and "value:" in s:
            lines.append(s.lstrip("- "))
    return "; ".join(lines)


def collect_threshold_status(assets, nodes, size=100):
    """采集越限告警状态：按通道（工位）聚合，有告警才附带 KPI 明细

    输出全集 = 所有 cmchan 通道；每个通道一行：
      - 有告警：工位状态取该通道下 KPI 的最高等级 + 告警 KPI 明细；
      - 无告警：只输出一行绿(正常)，不输出任何 KPI 明细。

    当前状态取法：/events 按时间倒序返回，每个 KPI 只保留最新一条事件，
    其 level 即当前越限级别（alarm/warning=告警，info=已恢复，忽略）。
    """
    # 通道资产 id -> 该通道下的 KPI [(kpi_id, kpi_name)]
    chan_kpis = {}
    for it in assets:
        a = it.get("asset", {})
        if a.get("type") != "cmcalc":
            continue
        aid, parent = a.get("id"), a.get("parent_asset_id")
        if not aid or not parent:
            continue
        ap = {p["key"]: p["value"] for p in a.get("propertyList", [])}
        kpi_name = ap.get("display_name", ap.get("name", "KPI"))
        chan_kpis.setdefault(parent, []).append((aid, kpi_name))

    resp = call("/events", params={
        "eventTypes": "threshold-violation-update",
        "size": size,
    })
    rank_of = {"info": 0, "warning": 1, "alarm": 2}

    # 每个 KPI 取最新一条事件（事件已按时间倒序，首次出现即最新）
    latest = {}
    for e in resp.get("events", []):
        if e.get("type") != "threshold-violation-update":
            continue
        pl = {p["key"]: p["value"] for p in e.get("propertyList", [])}
        aid = pl.get("asset-id", "")
        if not aid or aid in latest:
            continue
        latest[aid] = (e, pl)

    # 以全部 cmchan 通道为基准聚合，每个工位一行
    result = []
    for chan_id, node in nodes.items():
        if node["type"] != "cmchan":
            continue

        hits = []
        for kpi_id, kpi_name in chan_kpis.get(chan_id, []):
            hit = latest.get(kpi_id)
            if not hit:
                continue
            e, pl = hit
            level = e.get("level")
            if level == "info":
                continue
            hits.append((rank_of.get(level, 0), kpi_name, e, pl, level))

        base = {
            "source_type": "threshold",
            "source_id": chan_id,
            "fault_type": node["name"],
            "device_path": path_of(chan_id, nodes),
        }
        if hits:
            top = max(hits, key=lambda x: x[0])
            top_rank, _, top_e, _, top_level = top
            color, meaning = EVENT_LEVEL.get(top_level, ("?", "未知"))
            details = []
            for _rank, _kpi, _e, pl, _level in sorted(hits, key=lambda x: -x[0]):
                detail = parse_violation(pl.get("details", ""))
                if detail:
                    details.append(detail)
            base.update({
                "diagnosis": f"{color} ({meaning})",
                "event_level": top_level,
                "severity_score": None,
                "severity_level": f"{color} ({meaning})",
                "alarm_kpis": " | ".join(details),
                "alarm_kpi_count": len(hits),
                "triggered_at": top_e.get("created_at"),
                "valid": True,
            })
        else:
            base.update({
                "diagnosis": "绿 (正常)",
                "event_level": "none",
                "severity_score": None,
                "severity_level": "绿 (正常)",
                "alarm_kpis": "",
                "alarm_kpi_count": 0,
                "triggered_at": None,
                "valid": True,
            })
        result.append(base)

    return result


if __name__ == "__main__":
    login("<账号>", "<密码>")

    plant_items = call("/plant-items/hierarchy")
    assets = call("/assets")
    nodes = build_nodes(plant_items)

    while True:
        for row in collect_diagnostic_status(plant_items):
            print(json.dumps(row, ensure_ascii=False))
        for row in collect_threshold_status(assets, nodes):
            print(json.dumps(row, ensure_ascii=False))
        time.sleep(300)   # 5 分钟轮询一次
```

### 输出示例

智能诊断状态：

```json
{
  "source_type": "diagnostic",
  "source_id": "1b995a60-bb34-4abc-b64a-b7ca0efeede0",
  "fault_type": "轴承故障",
  "device_path": "The Plant/process1/Mixing 2/M 2..1/Motor 2.1",
  "diagnosis": "灰 (未就绪)",
  "traffic_light": 0,
  "severity_score": 0,
  "severity_level": "灰 (未就绪)",
  "state_key": "Training",
  "training_progress": 7,
  "valid": false
}
```

越限告警状态（**每个工位一行**，下面两条分别是有告警和无告警的例子）：

```json
{
  "source_type": "threshold",
  "source_id": "c428598e-b7ea-4480-9b89-004cafa2ee1f",
  "fault_type": "CH3 (AI3)",
  "device_path": "The Plant/process1/Mixing 2/M 2..1/PUMP/CH3 (AI3)",
  "diagnosis": "红 (故障)",
  "event_level": "alarm",
  "severity_score": null,
  "severity_level": "红 (故障)",
  "alarm_kpis": "[alarm] PeakIndex value: 2.011 (threshold: 2.000, delta=0.011)",
  "alarm_kpi_count": 1,
  "triggered_at": "2026-11-30T07:10:51.000Z",
  "valid": true
}
{
  "source_type": "threshold",
  "source_id": "cbc1d24f-5e73-4baa-8d92-65c663710d2b",
  "fault_type": "CH1 (VIB1)",
  "device_path": "The Plant/process1/Mixing 2/M 2..1/Motor 2.1/CH1 (VIB1)",
  "diagnosis": "绿 (正常)",
  "event_level": "none",
  "severity_score": null,
  "severity_level": "绿 (正常)",
  "alarm_kpis": "",
  "alarm_kpi_count": 0,
  "triggered_at": null,
  "valid": true
}
```

字段说明：

| 字段                                | 适用来源       | 说明                                                                                  |
| --------------------------------- | ---------- | ----------------------------------------------------------------------------------- |
| `source_type`                     | 两者         | `diagnostic` 智能诊断 / `threshold` 越限告警                                                |
| `source_id`                       | 两者         | 诊断任务 ID 或工位（通道）资产 ID                                                                |
| `device_path`                     | 两者         | 被测设备/工位完整路径                                                                         |
| `fault_type`                      | 两者         | 故障类型中文名或工位（通道）名称                                                                    |
| `diagnosis` / `severity_level`    | 两者         | 统一输出的颜色 + 含义（红/黄/绿/灰）                                                               |
| `traffic_light`                   | diagnostic | 红黄绿灯原始数值（0/1/2/3）                                                                   |
| `severity_score`                  | diagnostic | 严重程度分数（0–100）；越限告警为 `null`                                                          |
| `state_key` / `training_progress` | diagnostic | 用例状态与训练进度                                                                           |
| `event_level` / `triggered_at`    | threshold  | 工位最高事件级别（`alarm`/`warning`/`none`）、触发时间；无告警时 `event_level=none`、`triggered_at=null` |
| `alarm_kpis` / `alarm_kpi_count`  | threshold  | 有告警时才填：告警 KPI 明细（实测值/阈值/超出量）与条数；无告警时为空串 / `0`                                       |
| `valid`                           | 两者         | 结论是否有效（训练期诊断、info 事件为 `false`/忽略）                                                   |

> **输出全集**：越限告警按**所有通道（工位）**&#x8F93;出，每个工位一行。**有告警的工位**附带 `alarm_kpis`（该工位下真正告警的 KPI 明细）与 `alarm_kpi_count`；**无告警的工位**只输出 `绿 (正常)` 状态行，`alarm_kpis` 为空、`event_level=none`、`triggered_at=null`，不输出该工位下每个 KPI 的状态。这样第三方看板既能在工位维度看到完整红黄绿状态，又能在异常时下钻到具体 KPI。

---

## 8. MQTT KPI 实时数据订阅

除了通过 REST API 拉取告警状态，DTA Onsite 还会通过 **MQTT** 主动推送 KPI 的实时测量数据。第三方系统订阅相应 Topic 后，即可准实时地获得每个 KPI 的测量值，用于趋势曲线、实时看板或数据留存。

> 与 REST 的关系：本接口文档中 `/assets` 返回的每个 KPI 资产（`type=cmcalc`）的 `id`，**就是 MQTT Topic 与 payload 中的 `asset_id`**。因此可用 `asset_id` 把 MQTT 数据流与 REST 侧查到的 KPI 名称、所属通道/设备路径、告警状态关联起来。

### 8.1 Topic 格式

```
dtao/adapters/cmsw/assets/{asset_id}/data
```

| 段                    | 说明                                  |
| -------------------- | ----------------------------------- |
| `dtao/adapters/cmsw` | 固定前缀，`cmsw` 为采集适配器标识                |
| `assets/{asset_id}`  | KPI 资产 ID，即 `/assets` 中该 KPI 的 `id` |
| `data`               | 固定后缀，表示测量数据                         |

- **QoS = 0**（最多投递一次，不保证送达）。订阅端应做丢包容错，不要依赖单条消息做状态判定。
- 如需订阅全部 KPI，可用单层通配符 `+`：`dtao/adapters/cmsw/assets/+/data`（是否允许通配符取决于现场 Broker 配置）。

示例（对应截图中 aRMS 那个 KPI）：

```
dtao/adapters/cmsw/assets/9a38be57-ad6b-47fe-ba48-e9bedfc4899e/data
```

### 8.2 Payload 格式

一条消息包含**同一个 `asset_id` 下的一个或多个数据项**（`data` 数组）。截图中实测样例：

```json
{
  "asset_id": "9a38be57-ad6b-47fe-ba48-e9bedfc4899e",
  "data": [
    {
      "metaData": {
        "key": "aRMS",
        "type": "float",
        "unit": "Nm",
        "frequency": "none",
        "window_range": "none",
        "data_count": "none"
      },
      "value": "0.186700",
      "datetime": "2026-11-30T08:06:01.971Z",
      "datetime_src": "2026-11-30T08:06:01.883Z",
      "aggregation_method": "none"
    },
    {
      "metaData": {
        "key": "speed-rpm",
        "type": "float",
        "unit": "rpm",
        "frequency": "none",
        "window_range": "none",
        "data_count": "none"
      },
      "value": "600.000000",
      "datetime": "2026-11-30T08:06:01.971Z",
      "datetime_src": "2026-11-30T08:06:01.883Z",
      "aggregation_method": "none"
    }
  ],
  "correlation_id": "8a4fa103-6503-4af2-aa42-816478fda70b"
}
```

### 8.3 字段说明

| 字段                             | 类型     | 说明                                                                   |
| ------------------------------ | ------ | -------------------------------------------------------------------- |
| `asset_id`                     | string | KPI 资产 ID，与 Topic 中的 `{asset_id}` 一致；等于 REST `/assets` 中该 KPI 的 `id` |
| `data`                         | array  | 数据项数组，一条消息可含多个 KPI 数据项                                               |
| `data[].metaData.key`          | string | KPI 键名，如 `aRMS`、`speed-rpm`                                          |
| `data[].metaData.type`         | string | 值的数据类型，实测为 `float`                                                   |
| `data[].metaData.unit`         | string | 工程单位，如 `Nm`、`rpm`                                                    |
| `data[].metaData.frequency`    | string | 采样频率，实测返回 `none`                                                     |
| `data[].metaData.window_range` | string | 聚合窗口范围，实测返回 `none`                                                   |
| `data[].metaData.data_count`   | string | 参与聚合的样本数，实测返回 `none`                                                 |
| `data[].value`                 | string | 测量值（**字符串形式**，需转为数值使用）                                               |
| `data[].datetime`              | string | 数据时间戳（UTC，ISO 8601），如 `2026-11-30T08:06:01.971Z`                     |
| `data[].datetime_src`          | string | 源数据时间戳（UTC，ISO 8601），通常略早于 `datetime`                                |
| `data[].aggregation_method`    | string | 聚合方法，实测返回 `none`                                                     |
| `correlation_id`               | string | 本条消息的关联 ID（UUID）                                                     |

### 8.4 订阅示例（Python）

以下示例用 `paho-mqtt` 订阅全部 KPI 数据 Topic（需先 `pip install paho-mqtt`）：

```python
import json
import paho.mqtt.client as mqtt

BROKER = "<MQTT-Broker-地址>"
PORT = 1883
TOPIC = "dtao/adapters/cmsw/assets/+/data"  # + 通配所有 KPI


def on_connect(client, userdata, flags, rc):
    print("connected, rc =", rc)
    client.subscribe(TOPIC, qos=0)


def on_message(client, userdata, msg):
    payload = json.loads(msg.payload.decode("utf-8"))
    asset_id = payload.get("asset_id")
    for item in payload.get("data", []):
        meta = item.get("metaData", {})
        key = meta.get("key")
        value = float(item["value"])  # value 是字符串，需转数值
        unit = meta.get("unit")
        print(f"{asset_id} | {key} = {value} {unit} @ {item.get('datetime')}")


client = mqtt.Client()
client.on_connect = on_connect
client.on_message = on_message
client.connect(BROKER, PORT, 60)
client.loop_forever()
```

> MQTT Broker 的地址、端口、认证方式（匿名 / 用户名密码 / TLS）由现场管理员提供，本文档不预设。上线时应按要求配置 TLS 与凭据，不要使用明文匿名连接。

---

## 9. 附录

### 9.1 诊断任务类型枚举

| 值                        | 中文名  |
| ------------------------ | ---- |
| `analytics-bearing`      | 轴承故障 |
| `analytics-unbalance`    | 不平衡  |
| `analytics-misalignment` | 不对中  |

### 9.2 工厂节点类型（回溯时会经过）

`plant`、`process-area`、`machine`、`drivetrain`、`motor`、`load-machine`、`cmchan`，以及三类 `analytics-*` 诊断节点。

### 9.3 越限告警事件级别

| 值         | 颜色 | 含义         |
| --------- | -- | ---------- |
| `alarm`   | 红  | 超过报警阈值     |
| `warning` | 黄  | 超过警告阈值     |
| `info`    | 灰  | 系统提示，不产生告警 |

> 越限事件只有 `threshold-violation-update` 一种类型，但**触发与恢复都在其中**：`alarm`/`warning` 是触发，`info`（`details` 以 `recovered violation(s):` 开头）是恢复通知。"当前状态"按**最新一条事件**的 `level` 取即可。若看板希望红黄灯更平稳，可在第三方系统侧做短暂去抖；现场也可通过阈值配置中的 `hysteresisPct` / `hysteresisRaw` 滞回参数减少抖动。

### 9.4 集成检查清单

- [ ] 已为第三方系统创建独立账号，凭据未硬编码
- [ ] 生产环境已导入设备证书
- [ ] 已用 `/plant-items/hierarchy` 动态发现诊断任务，未硬编码 task_id
- [ ] 已实现"未就绪（灰）"与"正常（绿）"的区分，`valid=false` 时不产生告警
- [ ] 已用 `parent_id` 回溯设备路径
- [ ] 越限告警：已用 `/assets` 将 `cmcalc` 的 `asset-id` 映射到所属通道资产再回溯路径
- [ ] 越限告警：按 `asset-id` 分组取**最新一条**事件作为当前级别（`alarm`/`warning` → 红/黄，`info` → 已恢复显示绿）
- [ ] 越限告警：以全部 cmchan 通道（工位）为基准输出，每个工位一行
- [ ] 有告警的工位附带 `alarm_kpis` 明细；无告警的工位只输出绿(正常)一行，不输出 KPI 状态
- [ ] 以 `(source_type, source_id)` 为幂等键，只保留每个来源的最新状态
- [ ] 收到 `401` 时能自动重新登录
- [ ] 若设备处于训练期，看板应展示进度而非故障告警
- [ ] MQTT：已按现场凭据配置 Broker 连接与 TLS（未使用匿名明文）
- [ ] MQTT：订阅 `dtao/adapters/cmsw/assets/{asset_id}/data`，`value` 按字符串转数值处理
- [ ] MQTT：已用 `asset_id` 关联 REST `/assets` 的 KPI 名称与设备路径
- [ ] MQTT：已对 QoS 0 的丢包做容错，不依赖单条消息判定状态
