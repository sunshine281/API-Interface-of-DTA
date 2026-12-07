# ============================================================
# 【模块功能】DTA 系统 API 客户端 - 获取工厂层级与 KPI 信息
# 【技术栈】Python + requests + pandas
# 【核心流程】登录认证 -> 获取工厂树 -> 获取资产 -> 构建层级 -> 导出 DataFrame
# ============================================================

import requests          # HTTP 请求库，用于调用 REST API
import json              # JSON 解析（此文件中未直接使用，但保留供调试）
import urllib3           # HTTP 客户端底层库，用于禁用 SSL 警告
from collections import defaultdict  # 字典默认值工厂，用于按通道聚合 KPI
import pandas as pd      # 数据处理库，最终输出 KPI 级别的表格

# DTA 系统使用自签名证书，requests 会产生 InsecureRequestWarning
# 这里全局禁用该警告，避免控制台刷屏
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


# ============================================================
# 【智能诊断相关常量】轴承 / 不平衡 / 不对中三类分析用例
# ============================================================

# plantItem.type -> 中文故障类型名
ANALYTIC_TYPE_NAMES = {
    "analytics-bearing":      "轴承故障",
    "analytics-unbalance":    "不平衡",
    "analytics-misalignment": "不对中",
}

# traffic_light 数值 -> (颜色, 含义)
# 手册定义：0=灰(训练中/未就绪)，1=绿(正常)，2=黄(注意)，3=红(故障/需检查)
TRAFFIC_LIGHT_NAMES = {
    0: ("灰", "未就绪/训练中"),
    1: ("绿", "正常"),
    2: ("黄", "注意"),
    3: ("红", "故障/需检查"),
}

# 非就绪状态：这些 state_key 下评分无诊断意义，不应当作"正常"
NOT_READY_STATES = {"Training", "Readiness", "Calibration", "Idle", "Inactive"}


# ============================================================
# 【越限告警相关常量】threshold-violation-update 事件
# ============================================================

# 事件 level -> (颜色, 含义)
EVENT_LEVEL_NAMES = {
    "alarm":   ("红", "故障"),
    "warning": ("黄", "注意"),
    "info":    ("灰", "提示"),
}

# 严重级别权重：工位状态取其下所有 KPI 告警中的最高级别
EVENT_LEVEL_RANK = {"info": 0, "warning": 1, "alarm": 2}


def severity_level(score):
    """
    【严重度分级】按手册规则把 fault_severity_score 映射为等级

    手册原文：分数 ≤20% 为 success(绿)，>20%~80% 为 warning(黄)，>80% 为 error(红)

    Args:
        score (float): 故障严重程度分数，0-100 的百分数

    Returns:
        tuple: (颜色, 含义)
    """
    if score is None:
        return ("灰", "无数据")
    if score <= 20:
        return ("绿", "正常")
    if score <= 80:
        return ("黄", "注意")
    return ("红", "故障")


def login(base_url, username, password):
    """
    【登录认证】向 DTA 系统发送登录请求，获取 JWT Token

    Args:
        base_url (str): DTA 服务的基础地址，例如 "https://192.168.30.100:443"
        username (str): 登录用户名
        password (str): 登录密码

    Returns:
        str: 登录成功返回 JWT Token 字符串；失败返回 None

    【API 端点】POST {base_url}/dta-onsite/api/login
    【认证方式】无（登录接口本身不需要 Token）
    【注意事项】verify=False 表示跳过 SSL 证书验证（自签名证书场景）
    """
    url = f"{base_url}/dta-onsite/api/login"
    headers = {"Content-Type": "application/json"}
    payload = {"username": username, "password": password}

    try:
        # 发送 POST 请求，超时设为 10 秒，不验证 SSL 证书
        response = requests.post(url, json=payload, headers=headers, verify=False, timeout=10)
        # 如果 HTTP 状态码 >= 400，抛出 HTTPError
        response.raise_for_status()
        # 解析 JSON 响应体
        data = response.json()
        # 从响应中提取 token 字段
        token = data.get("token")
        if not token:
            raise ValueError("响应中未找到 token 字段")
        print("登录成功，Token 已获取。")
        return token
    except Exception as e:
        print(f"登录失败: {e}")
        return None


def get_plant_items(base_url, token):
    """
    【获取工厂层级】获取所有工厂节点的扁平列表

    Args:
        base_url (str): DTA 服务的基础地址
        token (str): 已获取的 JWT Token

    Returns:
        list[dict]: 工厂节点列表，每个节点包含 plantItem、status 等字段；失败返回 None

    【API 端点】GET {base_url}/dta-onsite/api/plant-items/hierarchy
    【认证方式】Bearer Token（JWT）
    【数据结构说明】
        每个 item 是一个 dict，关键信息在 plantItem 子 dict 中：
        - plantItem.id: 节点唯一标识
        - plantItem.type: 节点类型（如 "cmchan" 表示通道）
        - plantItem.parent_id: 父节点 ID
        - plantItem.propertyList: 属性列表（含 display_name、name 等）
    """
    url = f"{base_url}/dta-onsite/api/plant-items/hierarchy"
    # 认证头格式为 "Authorization: Bearer <token>"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    try:
        response = requests.get(url, headers=headers, verify=False, timeout=30)
        response.raise_for_status()
        return response.json()
    except Exception as e:
        print(f"获取工厂层级失败: {e}")
        return None


def get_assets(base_url, token):
    """
    【获取资产列表】获取所有资产的扁平列表（包含通道资产和 KPI 计算资产）

    Args:
        base_url (str): DTA 服务的基础地址
        token (str): 已获取的 JWT Token

    Returns:
        list[dict]: 资产列表；失败返回 None

    【API 端点】GET {base_url}/dta-onsite/api/assets
    【认证方式】Bearer Token（JWT）
    【数据结构说明】
        - asset.type == "cmchan": 通道资产（测量通道）
        - asset.type == "cmcalc": KPI 计算资产（挂在某个通道下）
        - asset.parent_asset_id: KPI 资产指向其父通道资产的 ID
    """
    url = f"{base_url}/dta-onsite/api/assets"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    try:
        response = requests.get(url, headers=headers, verify=False, timeout=30)
        response.raise_for_status()
        return response.json()
    except Exception as e:
        print(f"获取资产列表失败: {e}")
        return None


def build_plant_tree(plant_items):
    """
    【构建层级树】将扁平的工厂节点列表重构为父子嵌套的树形结构

    算法思路：
        1. 第一遍遍历：从每个 item 中提取核心字段，构建 node_map（ID -> 节点字典）
        2. 第二遍遍历：根据 parent_id 关系，将子节点挂载到父节点的 children 列表中
           没有父节点或父节点不存在的节点视为根节点，加入 roots 列表

    Args:
        plant_items (list[dict]): API 返回的工厂节点扁平列表

    Returns:
        tuple: (roots, node_map)
            - roots (list[dict]): 所有顶级根节点组成的列表
            - node_map (dict): { node_id: node_dict } 的映射表，便于按 ID 快速查找

    【节点字典结构】
        {
            "id":            节点唯一标识,
            "type":          节点类型（如 "cmchan"、其他层级类型）,
            "display_name":  显示名称（优先取 propertyList.display_name）,
            "parent_id":     父节点 ID（根节点为 None）,
            "status":        节点状态,
            "unit":          单位（初始为 "-"，后续由资产数据填充）,
            "children":      子节点列表（递归嵌套）,
            "kpis":          该通道下的 KPI 列表（初始为空，后续挂载）
        }
    """
    nodes = {}

    # ---- 第一遍：创建所有节点，暂不建立父子关系 ----
    for item in plant_items:
        plant_item = item.get("plantItem", {})
        pid = plant_item.get("id")
        # 跳过没有 ID 的异常数据
        if not pid:
            continue
        # 将 propertyList（key-value 列表）转为 dict，方便按 key 取值
        props = {p["key"]: p["value"] for p in plant_item.get("propertyList", [])}
        # 名称优先级：display_name > name > ID
        display_name = props.get("display_name", props.get("name", pid))
        status = item.get("status", "unknown")

        nodes[pid] = {
            "id": pid,
            "type": plant_item.get("type", "unknown"),
            "display_name": display_name,
            "parent_id": plant_item.get("parent_id"),
            "status": status,
            "unit": "-",
            "device_name": "-",
            "device_type": "-",
            "children": [],
            "kpis": []
        }

    # ---- 第二遍：根据 parent_id 建立父子关系 ----
    roots = []
    for node in nodes.values():
        parent_id = node["parent_id"]
        # 条件：存在父节点 ID，且该父节点在 nodes 映射表中存在
        if parent_id and parent_id in nodes:
            nodes[parent_id]["children"].append(node)
        else:
            # 没有父节点或父节点不在数据集中 -> 视为根节点
            roots.append(node)

    return roots, nodes


def attach_kpis_and_update_channels(plant_nodes, assets):
    """
    【挂载资产数据】将资产列表中的通道状态、单位、KPI 信息关联到工厂树上

    处理分为两步：
        步骤 1 — 更新通道节点信息：
            遍历工厂树，找到 type == "cmchan" 的通道节点，
            用资产列表中对应资产的 status 和 ChannelUnit 属性更新节点。

        步骤 2 — 挂载 KPI 到通道：
            遍历资产列表，找到 type == "cmcalc" 的 KPI 计算资产，
            按 parent_asset_id 聚合到所属通道节点的 kpis 列表中。

    Args:
        plant_nodes (list[dict]): 工厂树的根节点列表（会被原地修改！）
        assets (list[dict]): API 返回的资产列表

    【性能说明】
        - 先用字典 asset_by_id 建立 O(1) 查找表，避免 O(n²) 的嵌套查找
        - 使用递归函数实现树的深度优先遍历
    """
    # ---- 构建资产快速查找表：asset_id -> asset_item ----
    asset_by_id = {}
    for item in assets:
        asset = item.get("asset", {})
        aid = asset.get("id")
        if aid:
            asset_by_id[aid] = item

    # ============================================================
    # 步骤 1：更新通道节点的 status / unit / 所属模块
    # ============================================================
    # 模块资产类型（cmchan 的 parent_asset_id 指向这类资产）:
    #   cmvib = 振动模块 (TM100), cmfpp = 过程量模块 (TM050H)
    DEVICE_TYPES = {"cmvib", "cmfpp"}

    def update_channel(node):
        """递归遍历树，对每个通道节点更新属性"""
        if node["type"] == "cmchan":
            item = asset_by_id.get(node["id"])
            if item:
                node["status"] = item.get("status", "unknown")
                asset = item.get("asset", {})
                props = {p["key"]: p["value"] for p in asset.get("propertyList", [])}
                node["unit"] = props.get("ChannelUnit", "-")

                # 从通道资产的 parent_asset_id 追溯到所属模块（cmvib/cmfpp）
                parent_aid = asset.get("parent_asset_id")
                if parent_aid and parent_aid in asset_by_id:
                    parent_asset = asset_by_id[parent_aid].get("asset", {})
                    if parent_asset.get("type") in DEVICE_TYPES:
                        pprops = {p["key"]: p["value"] for p in parent_asset.get("propertyList", [])}
                        node["device_name"] = pprops.get("display_name", pprops.get("name", parent_aid[:12]))
                        node["device_type"] = pprops.get("device_type", parent_asset.get("type", "-"))
        # 递归处理所有子节点
        for child in node["children"]:
            update_channel(child)

    # 对每棵根树执行通道更新
    for root in plant_nodes:
        update_channel(root)

    # ============================================================
    # 步骤 2：按 parent_id 聚合 KPI
    # ============================================================
    channel_kpis = defaultdict(list)
    for item in assets:
        asset = item.get("asset", {})
        atype = asset.get("type")
        # cmcalc 类型表示 KPI 计算资产
        if atype == "cmcalc":
            parent_id = asset.get("parent_asset_id")
            if parent_id:
                props = {p["key"]: p["value"] for p in asset.get("propertyList", [])}
                # 提取 KPI 的名称、ID、状态、单位
                kpi_name = props.get("display_name", props.get("name", asset.get("id")))
                kpi_id = asset.get("id")
                kpi_status = item.get("status", "unknown")
                kpi_unit = props.get("ChannelUnit", "-")
                # 按父通道 ID 归类
                channel_kpis[parent_id].append({
                    "name": kpi_name,
                    "id": kpi_id,
                    "status": kpi_status,
                    "unit": kpi_unit
                })

    # ============================================================
    # 步骤 3：将聚合好的 KPI 挂载到树的通道节点上
    # ============================================================
    def attach_kpis(node):
        """递归遍历树，给每个通道节点挂上其 KPI 列表"""
        if node["type"] == "cmchan":
            node["kpis"] = channel_kpis.get(node["id"], [])
        for child in node["children"]:
            attach_kpis(child)

    for root in plant_nodes:
        attach_kpis(root)


def print_tree(nodes, level=0, prefix=""):
    """
    【可视化树打印】以 ASCII 树形结构打印工厂层级

    输出示例：
        ├─ 总公司 (plant, ID: xxx, status: running, unit: -)
        │   ├─ A车间 (plant, ID: xxx, status: running, unit: -)
        │   │   └─ 温度通道 (cmchan, ID: xxx, status: running, unit: °C)
        │   │       ├─ KPI: 平均值 (ID: xxx, status: running, unit: °C)
        │   │       └─ KPI: 最大值 (ID: xxx, status: running, unit: °C)

    Args:
        nodes (list[dict]): 当前层级的节点列表
        level (int): 当前深度（递归内部使用，无需外部传入）
        prefix (str): 当前层级的缩进前缀（递归内部使用，用于绘制连接线）
    """
    for i, node in enumerate(nodes):
        is_last = (i == len(nodes) - 1)
        connector = "└─ " if is_last else "├─ "
        # 通道节点额外显示所属模块名称
        device_tag = ""
        if node["type"] == "cmchan" and node.get("device_name", "-") != "-":
            device_tag = f", module: {node['device_name']} ({node.get('device_type', '-')})"
        desc = f"{node['display_name']} ({node['type']}, ID: {node['id']}, status: {node['status']}, unit: {node['unit']}{device_tag})"
        print(f"{prefix}{connector}{desc}")

        # 如果该通道下有 KPI，在通道节点下方缩进一级打印 KPI 列表
        if node["kpis"]:
            kpi_indent = prefix + ("    " if is_last else "│   ")
            for j, kpi in enumerate(node["kpis"]):
                kpi_connector = "└─ " if j == len(node["kpis"]) - 1 else "├─ "
                print(f"{kpi_indent}{kpi_connector}KPI: {kpi['name']} (ID: {kpi['id']}, status: {kpi['status']}, unit: {kpi['unit']})")

        # 为下一层子节点构造前缀缩进
        # 最后一个节点下面无需继续画垂直线，其余要画 │ 保持对齐
        child_prefix = prefix + ("    " if is_last else "│   ")
        print_tree(node["children"], level + 1, child_prefix)


def build_kpi_dataframe(roots):
    """
    【树转表格】遍历工厂树，为每个 KPI 生成一行记录，输出 pandas DataFrame

    设计思路：
        只在遇到通道节点（type == "cmchan"）且该通道有 KPI 时才产出记录，
        利用深度优先搜索（DFS）天然记录从根到当前节点的完整路径。

    Args:
        roots (list[dict]): 工厂树的根节点列表

    Returns:
        pd.DataFrame: 每行代表一个 KPI，包含以下列：
            - kpi_name, kpi_id, kpi_status, kpi_unit: KPI 自身属性
            - channel_name, channel_id, channel_status, channel_unit: 所属通道属性
            - full_path_names: 从根节点到 KPI 的完整层级路径（用 "/" 连接）
            - full_path_ids: 同上，但使用 ID 而非名称

    【典型应用场景】
        - 导出 Excel/CSV 供业务部门查看
        - 在前端表格中展示 KPI 清单
        - 作为下游分析任务的数据源
    """
    records = []

    def dfs(node, path_names, path_ids):
        """
        深度优先搜索遍历树，收集路径并在通道节点生成 KPI 记录

        Args:
            node (dict): 当前节点
            path_names (list[str]): 从根节点到当前节点父级的名称路径
            path_ids (list[str]): 从根节点到当前节点父级的 ID 路径
        """
        # 如果当前节点是通道类型，且该通道挂载了 KPI，则为每个 KPI 生成一行
        if node["type"] == "cmchan":
            for kpi in node["kpis"]:
                # 当前路径 + 通道自身 = 到通道节点的完整路径
                current_path_names = path_names + [node["display_name"]]
                current_path_ids = path_ids + [node["id"]]
                record = {
                    "device_name": node.get("device_name", "-"),
                    "device_type": node.get("device_type", "-"),
                    "channel_name": node["display_name"],
                    "channel_id": node["id"],
                    "channel_status": node["status"],
                    "channel_unit": node["unit"],
                    "kpi_name": kpi["name"],
                    "kpi_id": kpi["id"],
                    "kpi_status": kpi["status"],
                    "kpi_unit": kpi["unit"],
                    # full_path = 从根 -> ... -> 通道 -> KPI 名称
                    "full_path_names": "/".join(current_path_names + [kpi["name"]]),
                    "full_path_ids": "/".join(current_path_ids + [kpi["id"]])
                }
                records.append(record)

        # 递归处理子节点，将当前节点加入路径
        for child in node["children"]:
            dfs(child, path_names + [node["display_name"]], path_ids + [node["id"]])

    # 从每棵根树开始 DFS
    for root in roots:
        dfs(root, [], [])

    return pd.DataFrame(records)


# ============================================================
# 【智能诊断结果】轴承 / 不平衡 / 不对中
# ============================================================

def get_diagnostic_progress(base_url, token, task_id):
    """
    【获取单个诊断用例结果】调用 /analytics/{taskId}/progress

    这是诊断结果的权威接口，一次返回"诊断结论 + 严重程度分数 + 训练状态"：
        - traffic_light:       红黄绿灯（0灰/1绿/2黄/3红）—— 诊断结论
        - fault_severity_score:故障严重程度分数（0-100%）
        - state_key:           用例状态（Training/Readiness/Ready/Active 等）
        - percentage:          训练进度百分比
        - ready:               是否已就绪、可对外给出诊断结论

    Args:
        base_url (str): DTA 服务基础地址
        token (str): JWT Token
        task_id (str): 诊断用例的 plantItem.id（即 analytics-* 节点的 ID）

    Returns:
        dict | None: 进度字典；失败返回 None

    【API 端点】GET {base_url}/dta-onsite/api/analytics/{task_id}/progress
    """
    url = f"{base_url}/dta-onsite/api/analytics/{task_id}/progress"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    try:
        response = requests.get(url, headers=headers, verify=False, timeout=15)
        response.raise_for_status()
        data = response.json()
        if "error" in data:
            print(f"  诊断结果查询失败 [{task_id[:8]}]: {data['error']}")
            return None
        return data
    except Exception as e:
        print(f"  诊断结果查询异常 [{task_id[:8]}]: {e}")
        return None


def find_diagnostic_tasks(plant_items):
    """
    【识别诊断用例节点】从工厂层级列表中挑出三类智能诊断任务

    诊断用例在工厂树里是一种特殊 plantItem，type 为：
        analytics-bearing / analytics-unbalance / analytics-misalignment
    它们的 parent_id 指向被测设备（如电机节点），据此可回溯出设备路径。

    Args:
        plant_items (list[dict]): /plant-items/hierarchy 返回的扁平节点列表

    Returns:
        list[dict]: 每个元素含 task_id / fault_type / task_name / device_path
    """
    # 先建 id -> 节点 的索引，供回溯设备路径
    node_index = {}
    for item in plant_items:
        pi = item.get("plantItem", {})
        pid = pi.get("id")
        if not pid:
            continue
        props = {p["key"]: p["value"] for p in pi.get("propertyList", [])}
        node_index[pid] = {
            "name": props.get("name", props.get("display_name", pid)),
            "type": pi.get("type", "unknown"),
            "parent_id": pi.get("parent_id"),
        }

    def device_path_of(node_id):
        """从给定节点向上回溯，拼接出 根/.../父节点 的完整路径"""
        chain, cur, guard = [], node_id, 0
        while cur and cur in node_index and guard < 20:
            chain.append(node_index[cur]["name"])
            cur = node_index[cur]["parent_id"]
            guard += 1
        return "/".join(reversed(chain))

    tasks = []
    for pid, node in node_index.items():
        atype = node["type"]
        if atype not in ANALYTIC_TYPE_NAMES:
            continue
        # 设备路径 = 从"父节点"开始回溯（不含诊断用例节点自身）
        parent = node["parent_id"]
        device_path = device_path_of(parent) if parent else ""
        tasks.append({
            "task_id": pid,
            "fault_type": atype,
            "fault_type_cn": ANALYTIC_TYPE_NAMES[atype],
            "task_name": node["name"],
            "device_path": device_path,
        })
    return tasks


def build_diagnostic_dataframe(base_url, token, plant_items):
    """
    【生成诊断结果表】把三类诊断用例的结论汇总成一张 DataFrame

    输出列说明：
        - device_path:            被测设备完整路径（工厂树回溯）
        - fault_type:             故障类型中文名（轴承故障/不平衡/不对中）
        - task_name:              用例显示名
        - diagnosis:              诊断结论（绿/黄/红/灰 + 含义）
        - traffic_light:          红黄绿灯原始数值（0/1/2/3）
        - severity_score:         故障严重程度分数（0-100%）
        - severity_level:         按分数推断的等级（与 diagnosis 可交叉验证）
        - state_key:              用例状态（Training/Ready/Active...）
        - ready:                  是否就绪
        - training_progress_pct:  训练进度百分比
        - note:                   备注（训练中/评分无意义等提示）

    Args:
        base_url (str): DTA 服务基础地址
        token (str): JWT Token
        plant_items (list[dict]): 工厂层级列表

    Returns:
        pd.DataFrame: 每行一个诊断用例
    """
    tasks = find_diagnostic_tasks(plant_items)
    print(f"识别到 {len(tasks)} 个智能诊断用例。")

    records = []
    for t in tasks:
        prog = get_diagnostic_progress(base_url, token, t["task_id"])
        if not prog:
            # 接口失败也要留一行，避免漏报
            records.append({
                "device_path": t["device_path"],
                "fault_type": t["fault_type_cn"],
                "task_name": t["task_name"],
                "diagnosis": "灰 (接口异常)",
                "traffic_light": None,
                "severity_score": None,
                "severity_level": "灰 (无数据)",
                "state_key": None,
                "ready": None,
                "training_progress_pct": None,
                "note": "诊断结果接口调用失败",
            })
            continue

        light = prog.get("traffic_light")
        score = prog.get("fault_severity_score")
        state = prog.get("state_key")
        ready = prog.get("ready")
        pct = prog.get("percentage")

        color, meaning = TRAFFIC_LIGHT_NAMES.get(light, ("?", "未知"))

        # 训练未完成 / 未就绪时，评分不作诊断依据：等级强制标灰，避免"0分=绿=正常"的误读
        if not ready or state in NOT_READY_STATES:
            sev_level_text = "灰 (未就绪)"
            note = f"训练未完成({state} {pct}%)，评分暂不具诊断意义"
        else:
            sev_color, sev_meaning = severity_level(score)
            sev_level_text = f"{sev_color} ({sev_meaning})"
            note = "已就绪，诊断结论有效"

        records.append({
            "device_path": t["device_path"],
            "fault_type": t["fault_type_cn"],
            "task_name": t["task_name"],
            "diagnosis": f"{color} ({meaning})",
            "traffic_light": light,
            "severity_score": score,
            "severity_level": sev_level_text,
            "state_key": state,
            "ready": ready,
            "training_progress_pct": pct,
            "note": note,
        })

    return pd.DataFrame(records)


# ============================================================
# 【越限告警结果】threshold-violation-update 事件 -> 当前告警状态
# ============================================================

def parse_violation(details):
    """
    【解析越限明细】从事件 details 多行文本中提取 violation 行

    details 形如：
        datasource-id: xxx
        task-id: xxx
        violation(s):
            - [alarm] PeakIndex value: 2.011 (threshold: 2.000, delta=0.011)

    Args:
        details (str): 事件的 details 属性文本

    Returns:
        str: 分号拼接的越限明细；无明细返回空串
    """
    lines = []
    for line in (details or "").splitlines():
        s = line.strip()
        if s.startswith("- [") and "value:" in s:
            lines.append(s.lstrip("- "))
    return "; ".join(lines)


def get_threshold_events(base_url, token, size=200):
    """
    【获取越限告警事件】调用 /events 并按 eventTypes 过滤

    Args:
        base_url (str): DTA 服务基础地址
        token (str): JWT Token
        size (int): 单次拉取条数，默认 200

    Returns:
        list[dict]: 事件列表；失败返回空列表

    【API 端点】GET {base_url}/dta-onsite/api/events?eventTypes=threshold-violation-update&size=N
    """
    url = f"{base_url}/dta-onsite/api/events"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    try:
        response = requests.get(
            url,
            headers=headers,
            params={"eventTypes": "threshold-violation-update", "size": size},
            verify=False,
            timeout=20,
        )
        response.raise_for_status()
        data = response.json()
        return data.get("events", [])
    except Exception as e:
        print(f"  越限告警事件查询失败: {e}")
        return []


def build_threshold_dataframe(base_url, token, plant_items, assets):
    """
    【生成越限告警表】把阈值越限事件汇总成"当前状态"DataFrame

    输出粒度：每个通道（cmchan）一行，即第三方看板里的一个"工位"。
        - 工位存在告警：输出工位状态（红/黄），并在 alarm_kpis 字段里附带
          该工位下所有告警 KPI 的越限明细。
        - 工位无告警：只输出工位状态（绿），不输出任何 KPI 明细。

    关键设计：
        1. 取"当前"越限状态：/events 按时间倒序返回，每个 KPI（asset-id）
           只取最新一条事件，其 level 即当前越限级别（alarm=红 / warning=黄，
           info=已恢复，忽略）。不做时间窗过滤。
        2. 告警恢复事件：level=info，details 以 "recovered violation(s):"
           开头，details 里的 threshold 是恢复判定阈值（与触发阈值不同）。
        3. 事件里的 asset-id 是 cmcalc 类型 KPI 资产，需经 /assets 的
           parent_asset_id 找到所属 cmchan 通道资产（其 id 即 plantItem 的
           通道节点 id），再按通道聚合为工位。
        4. 工位状态 = 该通道下所有 KPI 告警中的最高级别；无告警则为绿(正常)。

    Args:
        base_url (str): DTA 服务基础地址
        token (str): JWT Token
        plant_items (list[dict]): 工厂层级扁平列表
        assets (list[dict]): 资产列表

    Returns:
        pd.DataFrame: 每行一个通道（工位）的当前越限状态
    """
    # --- 1. 工厂节点索引 ---
    node_index = {}
    for item in plant_items:
        pi = item.get("plantItem", {})
        pid = pi.get("id")
        if not pid:
            continue
        props = {p["key"]: p["value"] for p in pi.get("propertyList", [])}
        node_index[pid] = {
            "name": props.get("display_name", props.get("name", pid)),
            "type": pi.get("type"),
            "parent_id": pi.get("parent_id"),
        }

    def device_path_of(node_id):
        chain, cur, guard = [], node_id, 0
        while cur and cur in node_index and guard < 20:
            chain.append(node_index[cur]["name"])
            cur = node_index[cur]["parent_id"]
            guard += 1
        return "/".join(reversed(chain))

    # --- 2. 通道资产 id -> 该通道下的 KPI 列表 ---
    # cmcalc.parent_asset_id = cmchan 资产 id = plantItem 通道节点 id
    chan_kpis = defaultdict(list)
    for item in assets:
        a = item.get("asset", {})
        if a.get("type") != "cmcalc":
            continue
        aid, parent = a.get("id"), a.get("parent_asset_id")
        if not aid or not parent:
            continue
        ap = {p["key"]: p["value"] for p in a.get("propertyList", [])}
        kpi_name = ap.get("display_name", ap.get("name", "KPI"))
        chan_kpis[parent].append((aid, kpi_name))

    # 每个 KPI 取最新一条事件（事件已按时间倒序，首次出现即最新）
    # --- 3. 拉取越限事件，每个 KPI 取最新一条（事件已按时间倒序） ---
    events = get_threshold_events(base_url, token)
    latest = {}   # kpi_asset_id -> (event, propertyList)

    for e in events:
        if e.get("type") != "threshold-violation-update":
            continue
        pl = {p["key"]: p["value"] for p in e.get("propertyList", [])}
        aid = pl.get("asset-id", "")
        if not aid or aid in latest:   # 首次出现即最新，跳过更早的
            continue
        latest[aid] = (e, pl)

    # 区分"当前仍处于告警"与"已恢复"：level=info 是恢复事件，不算告警
    active = {aid: hit for aid, hit in latest.items()
              if hit[0].get("level") in ("alarm", "warning")}
    recovered = len(latest) - len(active)
    if recovered:
        print(f"当前 {len(active)} 个 KPI 处于越限告警状态"
              f"（另有 {recovered} 个已恢复，恢复事件 level=info 已忽略）。")
    else:
        print(f"当前 {len(active)} 个 KPI 处于越限告警状态。")

    # --- 4. 以通道（工位）为基准聚合，有告警才附带 KPI 明细 ---
    records = []
    for chan_id, node in node_index.items():
        if node["type"] != "cmchan":
            continue

        # 收集该通道下所有告警 KPI（当前最新事件级别，info 忽略）
        hits = []
        for kpi_id, kpi_name in chan_kpis.get(chan_id, []):
            hit = latest.get(kpi_id)
            if not hit:
                continue
            e, pl = hit
            level = e.get("level")
            if level == "info":
                continue
            rank = EVENT_LEVEL_RANK.get(level, 0)
            hits.append((rank, kpi_name, e, pl, level))

        if hits:
            # 工位状态 = 最高级别告警
            top = max(hits, key=lambda x: x[0])
            top_rank, _, top_e, _, top_level = top
            color, meaning = EVENT_LEVEL_NAMES.get(top_level, ("?", "未知"))
            # 告警 KPI 明细：按级别降序，每条保留 KPI 名 + 实测值/阈值
            details = []
            for _rank, kpi_name, _e, pl, _level in sorted(hits, key=lambda x: -x[0]):
                detail = parse_violation(pl.get("details", ""))
                details.append(detail if detail else kpi_name)
            records.append({
                "device_path": device_path_of(chan_id),
                "channel_name": node["name"],
                "asset_id": chan_id,
                "diagnosis": f"{color} ({meaning})",
                "event_level": top_level,
                "severity_score": None,  # 越限事件本身不带 0-100 分数
                "severity_level": f"{color} ({meaning})",
                "alarm_kpis": " | ".join(details),
                "alarm_kpi_count": len(hits),
                "triggered_at": top_e.get("created_at"),
                "__rank": top_rank,
            })
        else:
            # 无告警工位：只输出工位状态（绿），不输出任何 KPI 明细
            records.append({
                "device_path": device_path_of(chan_id),
                "channel_name": node["name"],
                "asset_id": chan_id,
                "diagnosis": "绿 (正常)",
                "event_level": "none",
                "severity_score": None,
                "severity_level": "绿 (正常)",
                "alarm_kpis": "",
                "alarm_kpi_count": 0,
                "triggered_at": None,
                "__rank": 0,
            })

    # 红/黄在前，绿在后；同级按触发时间倒序
    df = pd.DataFrame(records)
    if not df.empty:
        df = df.sort_values(["__rank", "triggered_at"], ascending=[False, False])
        df = df.drop(columns="__rank").reset_index(drop=True)
    return df

def main(BASE_URL, USERNAME, PASSWORD):
    """
    【主入口】串联完整流程：KPI 清单 + 智能诊断结果 + 越限告警结果

    执行顺序：
        1. 登录认证获取 Token
        2. 获取工厂层级 + 资产列表
        3. 构建工厂树、挂载 KPI，输出 KPI 清单表
        4. 识别三类智能诊断用例，拉取诊断结论与严重程度分数，输出诊断结果表
        5. 拉取越限告警事件，按通道（工位）聚合：有告警的工位附带告警 KPI 明细，
           无告警的工位只输出绿(正常)状态，输出越限告警表

    Args:
        BASE_URL (str): DTA 服务基础地址
        USERNAME (str): 登录用户名
        PASSWORD (str): 登录密码

    Returns:
        tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
            (KPI 清单表, 智能诊断结果表, 越限告警结果表)；失败返回 (None, None, None)
    """
    # ---- 步骤 1：登录 ----
    token = login(BASE_URL, USERNAME, PASSWORD)
    if not token:
        return None, None, None

    # ---- 步骤 2：获取工厂层级与资产 ----
    plant_items = get_plant_items(BASE_URL, token)
    if not plant_items:
        return None, None, None
    print(f"获取到 {len(plant_items)} 个工厂节点。")

    assets = get_assets(BASE_URL, token)
    if not assets:
        return None, None, None
    print(f"获取到 {len(assets)} 个资产记录。")

    # ---- 步骤 3：构建工厂树 + KPI 清单表 ----
    roots, _ = build_plant_tree(plant_items)
    attach_kpis_and_update_channels(roots, assets)   # 原地修改 roots

    print("\n===== 工厂层级与KPI树（含ID、status、unit） =====")
    print_tree(roots)

    df_kpi = build_kpi_dataframe(roots)
    # 拆分层级路径为多列，方便 Excel 按层级筛选
    if not df_kpi.empty:
        split_cols = df_kpi["full_path_names"].str.split("/", expand=True)
        split_cols.columns = [f"level_{i}" for i in range(split_cols.shape[1])]
        df_kpi = pd.concat([df_kpi, split_cols], axis=1)

    print("\n===== KPI级别DataFrame（每行一个KPI） =====")
    print(f"共 {len(df_kpi)} 行。")

    # ---- 步骤 4：智能诊断结果表 ----
    print("\n===== 智能诊断结果（轴承 / 不平衡 / 不对中） =====")
    df_diag = build_diagnostic_dataframe(BASE_URL, token, plant_items)
    if not df_diag.empty:
        pd.set_option("display.max_colwidth", 40)
        pd.set_option("display.width", 200)
        print(df_diag.to_string(index=False))

    # ---- 步骤 5：越限告警结果表 ----
    print("\n===== 越限告警结果（阈值触发，当前状态） =====")
    df_threshold = build_threshold_dataframe(BASE_URL, token, plant_items, assets)
    if not df_threshold.empty:
        pd.set_option("display.max_colwidth", 60)
        pd.set_option("display.width", 240)
        print(df_threshold.to_string(index=False))
    else:
        print("当前时间窗内无越限告警。")

    return df_kpi, df_diag, df_threshold


# ============================================================
# 【脚本入口】直接运行时执行以下代码
# ============================================================
if __name__ == "__main__":
    # ================== 配置区域 ==================
    # BASE_URL = "https://192.168.30.100:443"
    # USERNAME = "dtaoclient"
    # PASSWORD = "2*yPTYKdK2*VZvU-"

    BASE_URL = "https://192.168.30.100:443"
    USERNAME = "dtaoclient"
    PASSWORD = "Dtaonsite2026!"
    # ==============================================

    df_kpi, df_diag, df_threshold = main(BASE_URL, USERNAME, PASSWORD)

    # 如需导出 Excel，取消下面注释即可（需安装 openpyxl）
    # if df_kpi is not None:
    #     with pd.ExcelWriter("dta_report.xlsx") as writer:
    #         df_kpi.to_excel(writer, sheet_name="KPI清单", index=False)
    #         if df_diag is not None:
    #             df_diag.to_excel(writer, sheet_name="智能诊断", index=False)
    #         if df_threshold is not None:
    #             df_threshold.to_excel(writer, sheet_name="越限告警", index=False)
    #     print("已导出 dta_report.xlsx")