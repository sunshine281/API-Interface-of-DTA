# DTA Onsite 问答知识库

> 用途：DTA Onsite 集成/排障的持久知识库。新会话回答 DTA Onsite 相关问题前先读本文件。
> 最后更新：2026-12-04 ｜ 维护者：WorkBuddy（基于 2026-11-27 ~ 12-04 与用户的完整排查会话）

## 1. 系统架构与现场环境

- 现场服务器：`192.168.30.100`（Debian，主机名 ddt）。SSH 账号 `ddt`（无 sudo、不在 docker 组，`/opt/dtao/volumes/` 下日志可直接读，**只读操作**）。
- 版本 2.2.0.374。容器编排 /opt/dtao/docker-compose.yaml；数据卷 /opt/dtao/volumes/{analytics,dbrel,influxdb,mosquitto,nginx,timeseries-filelike,system}。
- **四套对外接口体系**（互相独立）：
  - REST `https://192.168.30.100/dta-onsite/api`（443，JWT）
  - MQTT `mqtts://...:8883`（KPI 实时推送，topic 中 asset_id = KPI 的 id）
  - OPC UA `opc.tcp://192.168.30.100:4840`（None+匿名；KPI/越限事件可拿，**智能诊断红黄绿拿不到**；NodeId 规律 `ns=3;s=<asset-id>-<kpi名>`；根节点 DTAo）
  - gRPC SBI `192.168.30.100:50051`（原始波形；TLS+账号；**CMSW 就跑在本机**，cmsw 资产 net_addr=192.168.30.100:50051）
- 证书：Web UI「Settings → Certificates」可下载 6 个证书。**root_ca.pem 就是 gRPC 的 CA**（等价官方示例的 dtao-cmsw-ca.crt）；grpc_server.crt 为 50051 服务端证书；"Related addresses"列 = SAN，TLS 主机名校验以此为准。

## 2. REST 接口要点（告警/诊断集成）

- 登录 `POST /login` → token；后续 `Authorization: Bearer <token>`。

### 2.1 认证与 SSO 判定（2026-12-08 实测 + 手册 V2.2 佐证）
- **唯一认证方式**：`POST /dta-onsite/api/login` 用户名密码 → JWT(HS256) → Bearer token。手册 8.1：除 `/login`、`/openapi` 外所有端点都要 Bearer；`POST /auth/logout` 撤销 token（logout 描述 "invalidates the session / revoke token"，说明服务端有会话状态）。
- **JWT 实测**：payload 仅 `{"exp":..., "username":"dtaoclient"}`，`exp` = 登录时刻 **+86400s（正好 24h）**（2026-12-08 06:01 UTC 验证）；无 iat、无 refresh token、无角色/租户声明。→ 用户观察的「24h 后要重输用户名密码」属实，过期只能重新 `/login`。
- **无续期机制**：OpenAPI 共 80 条路径，Authentication 组只有 `/login`、`/auth/logout`、`/auth/password/{username}`、`/auth/latest-passwords/{username}`、`/auth/change-password`、`/auth/verify-current-password`、`/auth/validate-new-password`；**无 refresh 端点、无用户 CRUD、无角色/权限接口**。`/auth/*` 全是本机密码策略（哈希/历史/改密/校验）。`/settings/{category}` 只是通用 KV（示例 opcua_server），无身份源配置。
- **账号模型**：手册 2.2「requires a super-user account」，客户自行负责密码保管与分发、仅限 super-user 使用；8.1「Credentials are not embedded in the API itself and are configured exclusively during installation」→ 凭据只在安装时配置，不由 API 管理，无多用户体系。
- **标准 SSO 不支持**：系统手册 V2.2 全文 + OpenAPI 中 `SSO / single sign-on / OAuth2 / OIDC / SAML / LDAP / Active Directory / Kerberos / IdP / user management / role-based` 均 0 命中（"sso" 检出均为 associated 等子串误匹配）。
- **可行替代（非协议级 SSO）**：客户自研系统做唯一入口，**服务端代持 DTA 服务账号凭据**，在 JWT 过期前自动重新 `/login` 续期并代理 REST 调用；用户侧实现「免二次登录」，DTA 凭据不下发浏览器。反向代理/网关做前置认证或 iframe 嵌入都无法消除 DTA 自身登录页，且改动现场部署。真 SSO 需西门子产品侧定制。
- **坑**：`/login` 401 响应含 `failedAttempts / isLockedOut / lockoutTimeRemaining`（有账号锁定策略），自动续期勿高频或并发调用；凭据只存服务端、走 TLS，遵守 2.2 的 super-user 分发要求。

### 2.2 备份与恢复（Settings → Backup / Restore，2026-12-08 核对）
- **主要用途**：手册 6.1 原文 "Use the backup functionality to upgrade your system" —— 设计上给**系统升级/重装后迁移配置**用，顺带做灾备，不是日常数据导出。
- **两种类型**（UI 下拉）：`Config` = 设备与工厂结构等配置，**不含** calculated KPIs / timeseries data / spectrum data / logbook / alarm settings；`Config + Data` = 上述全部配置 + 全部数据。
- **REST 对应**：`GET /system/backup?influx=<bool>`（`influx` 默认 true，对应 Config + Data；**快照时会暂停数据采集**）→ `application/gzip` 的 `backup-<date>.tar.gz`，响应头 `X-Checksum-SHA256` / `X-Filename` / `Content-Disposition`。`POST /system/restore`（multipart：`backupFile` + `checksum`）成功后**系统重启**；错误码 `409`=系统忙、`507`=磁盘不足（带 requiredGb/availableGb，对应 UI "Storage capacity"）。
- **校验和是硬门槛**：备份生成后 UI 才显示 SHA256 checksum；**一离开该页面就不再显示**，手册称缺 checksum 备份文件即作废。必须立刻另存到另一台计算机；恢复时文件 + checksum 缺一不可。
- **恢复的坑**：① **覆盖式**，不在此备份里的现有配置会被冲掉，**不能合并多个备份**；② **不能恢复到另一台 DTA Onsite**（license 绑硬件指纹）；③ 恢复后先在 License management 上传有效 license，再到 Connectivity 逐条 Recover/Edit 更新密码与证书、Test Connection、Transmit，Plant structure 逐个 Synchronize，CM IOT 需用新凭据/证书重新 onboard（证书 `dtao-cmsw-ca.crt` 在 `/usr/local/share/ca certificates`）。
- **文档不一致**：UI 提示 `*.tar.gz / *.tgz，Max file size 50 GB`，OpenAPI backupFile 描述写 `max 30GB`；以实际前端为准，大文件先确认。

### 2.3 A 机故障后备份能否在 B 机用（2026-12-08 澄清）
- **区分两个"另一台"**：① 第 1 条的"另一台计算机"= 只存放备份文件+校验和（离线保管，不跑 DTA、与指纹无关）；② 第 3 条的"另一台 DTA Onsite system"= 另一套要运行的系统（license 绑硬件指纹，不支持）。二者不矛盾。
- **目标 1：整机原样恢复到 B 机 → 不支持**。手册明确 "Restoring a backup to a different DTA Onsite system is not supported"；license 由 A 机硬件指纹签发（`/dtao-installer fingerprint`），B 机指纹不同无法用原 license。
- **目标 2：只想看历史数据 → 有据但需实测**。`Config + Data` 备份含 InfluxDB 数据（OpenAPI `GET /system/backup?influx=true` 默认 true，含 KPI/时序/频谱/日志簿/告警设置），数据确在归档里。但**归档内部目录结构与 InfluxDB 导入方式手册未公开**，能否直接解包导入自建时序库/Grafana 属**未实测项**，需拿到真实备份解包验证或向西门子确认。日常更稳的做法是用 REST `/data/timeseries`、`/data/downloads/{assetId}`、MQTT、OPC UA 提前把数据供到第三方系统。
- **目标 3：继续采集 → 只能重建，不是恢复**。B 机新装 DTA Onsite → 按 B 指纹重新申请 license → 恢复 Config → Recover 连接、更新证书口令、重接传感器、Synchronize 传动结构。
- **证书可复用（手册 3.4）**：服务器 down/重装前可备份 gRPC/MQTT 证书与口令，重装后上传旧证书继续使用（有效期 10 年），无需重新生成；这是"同机重装"场景，不绕过 license 的硬件指纹绑定。

### 2.4 硬件指纹与 .lic 文件生成机制（2026-12-09）
- **指纹基于什么**：手册 5.1 原文 "a hardware fingerprint containing the device specifications"（包含设备规格的硬件指纹），按每台设备单独生成。获取方式两种：① 控制台 `sudo ./dtao-installer fingerprint`；② UI「Settings → License management」Fingerprint 栏复制。**具体取哪些硬件字段、如何 hash 的算法手册未公开**；现场指纹形态为 13 段十六进制串（如 `5b8:97c:B001:4b7f:...:7af5`，段长 3~5 不等），非标准 6 段 MAC，疑似多硬件标识拼接编码——属推断，勿当结论。
- **.lic 生成链路**（手册 5.1 + 本地《DTA Onsite授权激活步骤.docx》）：① OSD 授权订购 → 收邮件 → 用收货邮箱注册 Siemens ID（信息全英文）→ 点邮件里 OSD 链接登录在线软件交付平台、填公司数据/确认收货地址与出口管制条款；② 点「DTA现场许可证工具」（手册等价路径：mySiePortal → License section → 已购 DTA Onsite 许可证 → **Token Generator**）；③ 填入**目标 IPC 硬件指纹**，Siemens 用该指纹签发许可证；④ 下载 `.lic` 文件；⑤ UI「License management」上传 → 状态 "Valid License" 即激活完成。License 计费/额度基于 IPC 上活跃 CM 设备数（CMVIB/CMFPP/CMIOT/OPCUA）。
- **文件名数字**：`DTAoLicense_1796349590.lic` 中的 `1796349590` 是 Unix 时间戳（秒）→ 2026-12-04 09:59:50（北京时间），即许可证生成时刻，不是设备号或顺序号。
- **UI 限制**：`.lic` 文件，Max 15 MB；截图示例 Total Device Limit 10、Active Devices 1（CMVIB:1）；另有 "Try DTA Onsite" 60 天试用（最多 3 设备）与 License calculator（按设备规格算最优授权）。
- **与灾备的关系**：.lic 绑定 A 机指纹 → B 机指纹不同则 license 不匹配，这正是 2.3 节"不能跨机恢复"的根源。同机升级/重装可上传原 .lic 复用。
- 事件 `GET /events`：过滤 `eventTypes=threshold-violation-update`（数组参数重复传递）；级别过滤参数是 `severityTypes` 不是 level。
- **越限告警取"当前状态"的正确姿势**：按 KPI asset-id 取最新一条事件；最新事件若 `level=info` 且 details 以 `recovered violation(s):` 开头 = 已恢复（滞回，恢复阈值≠触发阈值）。status 字段（active/failed/inuse 等）是资产健康/链路状态，**不是告警**。
- 智能诊断进度 `GET /analytics/{taskId}/progress`：返回 task_id / state_key / percentage / ready / traffic_light(0灰1绿2黄3红) / fault_severity_score(0~100)。**state_key 是阶段名（Training/Readiness），不是特征名**。ready=false 或训练态时强制显示灰。
- `/tasks`：诊断任务（type analytics）propertyList 有 `vibration_asset_id` → 指向 cmchan 原始振动通道；cron-schedule 每小时一次。
- **`/data/sources` 必须传 `sourceIds`（诊断 task id，可重复传）**，不传返回空数组！返回诊断的特征字段清单。`/data/timeseries?sourceIds=<task_id>` 拉特征时间序列实际值。
- `/data/downloads/{assetId}?from&to`：列出原始波形文件时间戳（data_count=样本数）；`/data/downloads/{assetId}/{timestamp}`：下载内容 = 1 个 data point，value 为 base64 → gzip → JSON float 数组（VIB 通道 960000 点 = 10s@96kHz）。
- 通道类型：cmchan=物理通道（VIB/AI/TEMP/SPEED），cmcalc=计算 KPI 资产；cmcalc 经 /assets 的 parent_asset_id 归到通道；工位 = plant-items/hierarchy 中 type=cmchan 的节点。

## 3. 智能诊断原理（实测+手册佐证）

- 三类：bearing / unbalance / misalignment。**固定算法管线，非神经网络**：CreateAnalyticsRequest 仅 failure_type/name/channel_id/position/override_speed_multiplier 五字段。
- 特征是教科书级手工特征（/data/sources 实测）：`unbalance_kpi__peak_ratio_1x_2x`（1X/2X 比）、`misalignment_kpi__harmonic_peak_1..4`（分阶谐波）、`bearing_kpi__kpi_value` + `bearing_scoring__outlier_percentage/vrms_mean`、各带 `scoring__traffic_light / fault_severity_score / supported_speed_range_percent`。前缀 `*_kpi__*`=特征层，`*_scoring__*`=评分层。
- 管线三级 stage（容器日志）：`*_kpi_cmvib`（从原始波形算特征）→ `*_training`（基线训练）→ `*_scoring`（打分出灯色）。
- **训练门槛：minimum_rows=100 行有效样本**；前端 Training 百分比 = filtered_rows/100。手册：每工况点 ≥5 样本才激活显示；校准最长 30 天；超出训练转速范围模型不可靠。
- 每小时执行一次 cron → 机器连续运行时 ≈ 1 有效样本/小时/任务；攒 100 行 ≈ 4+ 天连续运行。
- **转速是算法坐标系**：BPFO/BPFI/BSF/FTF = 系数×rpm/60；不平衡=1X、不对中=1X/2X/3X/4X 谐波定位；样本按 rpm 工况点分箱。**rpm 无效 = 特征计算直接放弃（"Raw data file did not produce any KPIs"）→ 样本被过滤**。
- 速度模式坑：UI"预计速度使用情况"（speedType=0，fixedSpeed=200）**不是真固定**——200 只是估算初值，系统每次从振动谱估转速。证据：历史输出 184/180/210/90/90 ≠ 200。

## 4. 已排查问题档案

### 4.1 训练进度冻结（8%/23% 多日不动）——已实锤根因（2026-12-03 SSH 排查）
- 日志证据（/opt/dtao/volumes/analytics/logs/，仅保留当天）：特征全跳 → `filtered_rows=8 minimum_rows=100` → `Skipping scoring: no model`。
- 根因两层：① SPEED DI 转速通道（BerO）激活了但**没装传感器，数据全 0**（机器运行中也是 0）；② 设备大部分时间停机（TEMP1 实测 11-28 仅 19.2°C≈环境温度），振动 RMS 0.003~0.005g = 噪声底。
- 历史 5 次"成功"样本（184/180/210/90/90 rpm）是停机噪声估出的**假样本**（90 与 180 差 2 倍=倍频认错），建议重建任务清掉。
- CMSW `failure_reason=service-unavailable` 是残留，连接实际 ESTABLISHED，不用管。
- 用户确认背景：设备大部分停机 + 未装转速传感器 + 设了"固定转速200"。
- 恢复路径：机器运行时采样 + 转速有效 → 每小时 1 样本 → 100 行约 4 天；旧假样本建议删除重建。

### 4.2 其他结论
- AI1 通道的 "Motor bearing" 诊断任务 14 天 0 产出：绑的是普通 AI 电压通道（非 CM VIB），cmvib 特征永远 skip——配置错误。
- 电机配置矛盾：Motor1 fixedSpeed=600 但 motorNominalSpeed=200（待核对）。
- 训练进度 6% 时代原因：CMSW 掉线 + 样本稀疏 + 通道/转速配置问题（后被 4.1 覆盖细化）。
- 诊断模型类型：非神经网络（证据：5 样本/工况点、配置面无超参、字段名暴露手工特征、输出四条统计阈值线）。

## 5. 现场资产速查

- 通道（cmchan）：VIB1（IEPE，96kHz，g，inuse，诊断用）、AI1（电压型，mm，被 Motor bearing 错绑）、TEMP1（PT100，inuse）、SPEED DI（BerO，全 0，无传感器）、AI2（Nm）、AI3（m）等。
- 设备：CM VIB (1) TM100、Mixing1-CM FPP 1 TM050H、CMSW1（本机 50051）。
- KPI（cmcalc）：aRMS/vRMS/vRMS_ISO/aPeak/aPeak2Peak/ImpulseIndex/Kurtosis/Skewness/PeakIndex/a(f)/v(f)/e(f)/ActualValue(Min/Max/Avg)。
- 手动阈值任务（record-data）用 PeakIndex + thold_timeseries_PeakIndex（机理模型那套，与智能诊断分离）。

## 6. 工具与脚本位置

- `D:\05_算法开发\06 API接口\get_kpi_info.py`：诊断结果+越限告警输出（main() 返回 df_kpi, df_diag, df_threshold）。本机无 requests，用探针走 urllib。
- `C:\Users\z0055tuz\AppData\Local\Temp\dtao\ssh_run.py`：paramiko SSH 执行（**必须用 venv 解释器** `C:\Users\z0055tuz\.workbuddy\binaries\python\envs\default\Scripts\python.exe`，系统 python 没有 paramiko）。用法 `python ssh_run.py "命令" --timeout N`。
- 同目录探针：probe_features{,2,3}（特征发现）、probe_sources2（/data/sources 带 sourceIds）、probe_downloads/oldfile/rawfile2（原始波形下载解包）、probe_cmsw_status、probe_speedfile/speed_cmp（转速验证）、probe_vib_rms（波形 RMS）、probe_events2（事件）、probe_stuck{,2..5}（进度排查）。
- 官方示例包：`D:\05_算法开发\19_DTA原始数据读取\Protos_for_gRPC&sample_codes`（gRPC 8 个读接口、KPIManagementService 15 类 KPI type 0-14）。
- Word 导出链：md2html_grpc.py（Temp/dtao）→ convert_doc.py（workbuddy-docx 插件缓存目录）--require-page-furniture --require-toc。

## 7. 交付文档清单（D:\05_算法开发\06 API接口\）

- 《DTA-Onsite-告警状态结果集成接口说明》.md/.docx（REST+MQTT，客户版）
- 《DTA-Onsite-OPCUA接口说明》.md/.docx
- 《DTA-Onsite-gRPC原始数据接口说明》.md/.docx（15 章；SBI 已自动运行，勿手动 Reset/Configure/Start）

## 8. 注意事项/坑汇总

- 数组参数（eventTypes/sourceIds/severityTypes）必须重复传递；/data/sources 不传 sourceIds 返回 []。
- gRPC 响应可达几十 MB，须放宽 max_receive_message_length=50MB；Login 前别等 channel_ready_future；所有 RPC 检查 cmsResult==0。
- SBI 采集现场自动运行（前端有数据=在 RUN），**客户端不要 Reset/Configure/Start**，会中断现场采集。
- 本机 Python 环境注意：requests/PyYAML/pandas 缺失，paramiko 装在 WorkBuddy venv；/tmp 与 Windows Temp 路径不一致，用 Windows 绝对路径。
- 密码类信息不入库：REST 账号见 get_kpi_info.py；SSH 密码问用户；gRPC 用 admin 账号现场提供。
