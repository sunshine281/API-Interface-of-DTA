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
            "unit": "-",        # 占位，稍后从资产数据中提取真实单位
            "children": [],     # 占位，稍后构建父子关系
            "kpis": []          # 占位，稍后挂载 KPI 数据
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
    # 步骤 1：更新通道节点的 status 和 unit
    # ============================================================
    def update_channel(node):
        """递归遍历树，对每个通道节点更新属性"""
        if node["type"] == "cmchan":
            # 通过节点 ID 从资产表中查找对应的资产记录
            item = asset_by_id.get(node["id"])
            if item:
                # 更新通道的运行状态
                node["status"] = item.get("status", "unknown")
                asset = item.get("asset", {})
                props = {p["key"]: p["value"] for p in asset.get("propertyList", [])}
                # 更新通道的物理单位（如 "kg/h"、"m³/s"）
                node["unit"] = props.get("ChannelUnit", "-")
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
        # 判断当前节点是否为兄弟列表中的最后一个
        is_last = (i == len(nodes) - 1)
        # 选择适当的分支符号：最后一个用 └─，其余用 ├─
        connector = "└─ " if is_last else "├─ "
        # 构造节点描述文本（包含名称、类型、ID、状态、单位）
        desc = f"{node['display_name']} ({node['type']}, ID: {node['id']}, status: {node['status']}, unit: {node['unit']})"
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
                    "kpi_name": kpi["name"],
                    "kpi_id": kpi["id"],
                    "kpi_status": kpi["status"],
                    "kpi_unit": kpi["unit"],
                    "channel_name": node["display_name"],
                    "channel_id": node["id"],
                    "channel_status": node["status"],
                    "channel_unit": node["unit"],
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


def main(BASE_URL, USERNAME, PASSWORD):
    """
    【主入口】串联完整流程的函数

    执行顺序：
        1. 登录认证获取 Token
        2. 调用 API 获取工厂层级
        3. 调用 API 获取资产列表
        4. 将扁平工厂节点构造成树形结构
        5. 将资产中的通道/KPI 信息挂载到树上
        6. 打印可视化的层级树
        7. 生成 KPI 级别的 DataFrame 返回

    Args:
        BASE_URL (str): DTA 服务基础地址
        USERNAME (str): 登录用户名
        PASSWORD (str): 登录密码

    Returns:
        pd.DataFrame: 包含所有 KPI 及其层级路径的表格；任一步骤失败则返回 None
    """
    # ---- 步骤 1：登录 ----
    token = login(BASE_URL, USERNAME, PASSWORD)
    if not token:
        return

    # ---- 步骤 2：获取工厂层级 ----
    plant_items = get_plant_items(BASE_URL, token)
    if not plant_items:
        return
    print(f"获取到 {len(plant_items)} 个工厂节点。")

    # ---- 步骤 3：获取资产列表 ----
    assets = get_assets(BASE_URL, token)
    if not assets:
        return
    print(f"获取到 {len(assets)} 个资产记录。")

    # ---- 步骤 4：构建工厂树 ----
    # build_plant_tree 返回 (roots, node_map)，node_map 此处不需要故用 _ 忽略
    roots, _ = build_plant_tree(plant_items)

    # ---- 步骤 5：挂载 KPI 并更新通道信息 ----
    # 注意：该函数会原地修改 roots 中的节点字典，无需返回值
    attach_kpis_and_update_channels(roots, assets)

    # ---- 步骤 6：打印完整层级树 ----
    print("\n===== 工厂层级与KPI树（含ID、status、unit） =====")
    print_tree(roots)

    # ---- 步骤 7：生成 KPI 级别的 DataFrame ----
    df_kpi = build_kpi_dataframe(roots)

    # 额外处理：将 full_path_names 按 "/" 拆分成多列 level_0, level_1, ...
    # 方便在 Excel 中筛选任意层级的数据
    split_cols = df_kpi["full_path_names"].str.split("/", expand=True)
    split_cols.columns = [f"level_{i}" for i in range(split_cols.shape[1])]
    df_kpi = pd.concat([df_kpi, split_cols], axis=1)

    print("\n===== KPI级别DataFrame（每行一个KPI） =====")
    # print(df_kpi.to_string(index=False))  # 取消注释可在控制台打印完整表格

    return df_kpi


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
    PASSWORD = "FC*raa*Ir7DU2a-K"
    # ==============================================

    main(BASE_URL, USERNAME, PASSWORD)