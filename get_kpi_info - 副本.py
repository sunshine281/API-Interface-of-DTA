import requests
import json
import urllib3
from collections import defaultdict
import pandas as pd

# 禁用 SSL 警告（DTA 使用自签名证书）
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

def login(base_url, username, password):
    """登录并返回 JWT Token"""
    url = f"{base_url}/dta-onsite/api/login"
    headers = {"Content-Type": "application/json"}
    payload = {"username": username, "password": password}
    try:
        response = requests.post(url, json=payload, headers=headers, verify=False, timeout=10)
        response.raise_for_status()
        data = response.json()
        token = data.get("token")
        if not token:
            raise ValueError("响应中未找到 token 字段")
        print("登录成功，Token 已获取。")
        return token
    except Exception as e:
        print(f"登录失败: {e}")
        return None

def get_plant_items(base_url, token):
    """获取工厂层级列表"""
    url = f"{base_url}/dta-onsite/api/plant-items/hierarchy"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    try:
        response = requests.get(url, headers=headers, verify=False, timeout=30)
        response.raise_for_status()
        return response.json()
    except Exception as e:
        print(f"获取工厂层级失败: {e}")
        return None

def get_assets(base_url, token):
    """获取所有资产列表（包含通道和KPI）"""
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
    根据 parent_id 构建工厂层级树
    返回: (roots, node_map)
        roots: 顶级节点列表
        node_map: { id: node_dict }
    """
    nodes = {}
    for item in plant_items:
        plant_item = item.get("plantItem", {})
        pid = plant_item.get("id")
        if not pid:
            continue
        props = {p["key"]: p["value"] for p in plant_item.get("propertyList", [])}
        display_name = props.get("display_name", props.get("name", pid))
        status = item.get("status", "unknown")
        nodes[pid] = {
            "id": pid,
            "type": plant_item.get("type", "unknown"),
            "display_name": display_name,
            "parent_id": plant_item.get("parent_id"),
            "status": status,
            "unit": "-",
            "children": [],
            "kpis": []
        }

    roots = []
    for node in nodes.values():
        parent_id = node["parent_id"]
        if parent_id and parent_id in nodes:
            nodes[parent_id]["children"].append(node)
        else:
            roots.append(node)

    return roots, nodes

def attach_kpis_and_update_channels(plant_nodes, assets):
    """
    从资产列表中提取通道和KPI信息：
    1. 更新工厂树中通道节点的 status 和 unit
    2. 将KPI挂载到对应通道节点下，并携带 status 和 unit
    """
    asset_by_id = {}
    for item in assets:
        asset = item.get("asset", {})
        aid = asset.get("id")
        if aid:
            asset_by_id[aid] = item

    def update_channel(node):
        if node["type"] == "cmchan":
            item = asset_by_id.get(node["id"])
            if item:
                node["status"] = item.get("status", "unknown")
                asset = item.get("asset", {})
                props = {p["key"]: p["value"] for p in asset.get("propertyList", [])}
                node["unit"] = props.get("ChannelUnit", "-")
        for child in node["children"]:
            update_channel(child)

    for root in plant_nodes:
        update_channel(root)

    channel_kpis = defaultdict(list)
    for item in assets:
        asset = item.get("asset", {})
        atype = asset.get("type")
        if atype == "cmcalc":
            parent_id = asset.get("parent_asset_id")
            if parent_id:
                props = {p["key"]: p["value"] for p in asset.get("propertyList", [])}
                kpi_name = props.get("display_name", props.get("name", asset.get("id")))
                kpi_id = asset.get("id")
                kpi_status = item.get("status", "unknown")
                kpi_unit = props.get("ChannelUnit", "-")
                channel_kpis[parent_id].append({
                    "name": kpi_name,
                    "id": kpi_id,
                    "status": kpi_status,
                    "unit": kpi_unit
                })

    def attach_kpis(node):
        if node["type"] == "cmchan":
            node["kpis"] = channel_kpis.get(node["id"], [])
        for child in node["children"]:
            attach_kpis(child)

    for root in plant_nodes:
        attach_kpis(root)

def print_tree(nodes, level=0, prefix=""):
    """递归打印树形结构，包含完整ID、status和unit"""
    for i, node in enumerate(nodes):
        is_last = (i == len(nodes) - 1)
        connector = "└─ " if is_last else "├─ "
        desc = f"{node['display_name']} ({node['type']}, ID: {node['id']}, status: {node['status']}, unit: {node['unit']})"
        print(f"{prefix}{connector}{desc}")

        if node["kpis"]:
            kpi_indent = prefix + ("    " if is_last else "│   ")
            for j, kpi in enumerate(node["kpis"]):
                kpi_connector = "└─ " if j == len(node["kpis"]) - 1 else "├─ "
                print(f"{kpi_indent}{kpi_connector}KPI: {kpi['name']} (ID: {kpi['id']}, status: {kpi['status']}, unit: {kpi['unit']})")

        child_prefix = prefix + ("    " if is_last else "│   ")
        print_tree(node["children"], level + 1, child_prefix)

def build_kpi_dataframe(roots):
    """
    遍历树，为每个KPI生成一行DataFrame记录，包含完整工厂层级路径
    """
    records = []

    def dfs(node, path_names, path_ids):
        # 如果当前节点是通道且有KPI，则为每个KPI生成一行
        if node["type"] == "cmchan":
            for kpi in node["kpis"]:
                # 当前路径 + 通道自身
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
                    "full_path_names": "/".join(current_path_names + [kpi["name"]]),
                    "full_path_ids": "/".join(current_path_ids + [kpi["id"]])
                }
                records.append(record)
        # 递归子节点
        for child in node["children"]:
            dfs(child, path_names + [node["display_name"]], path_ids + [node["id"]])

    for root in roots:
        dfs(root, [], [])

    return pd.DataFrame(records)

def main(BASE_URL,USERNAME,PASSWORD):
    # 1. 登录
    token = login(BASE_URL, USERNAME, PASSWORD)
    if not token:
        return

    # 2. 获取工厂层级
    plant_items = get_plant_items(BASE_URL, token)
    if not plant_items:
        return
    print(f"获取到 {len(plant_items)} 个工厂节点。")

    # 3. 获取资产列表
    assets = get_assets(BASE_URL, token)
    if not assets:
        return
    print(f"获取到 {len(assets)} 个资产记录。")

    # 4. 构建工厂树
    roots, _ = build_plant_tree(plant_items)

    # 5. 挂载KPI并更新通道信息
    attach_kpis_and_update_channels(roots, assets)

    # 6. 打印完整层级（含ID、status、unit）
    print("\n===== 工厂层级与KPI树（含ID、status、unit） =====")
    print_tree(roots)

    # 7. 生成KPI级别的DataFrame
    df_kpi = build_kpi_dataframe(roots)
    # 将 full_path_names 按 "/" 拆分成多列（保留原列不变）
    split_cols = df_kpi["full_path_names"].str.split("/", expand=True)
    split_cols.columns = [f"level_{i}" for i in range(split_cols.shape[1])]
    df_kpi = pd.concat([df_kpi, split_cols], axis=1)
    print("\n===== KPI级别DataFrame（每行一个KPI） =====")
    # print(df_kpi.to_string(index=False))

    return df_kpi

    # 可选：保存为CSV
    # df_kpi.to_csv("kpi_with_plant_structure.csv", index=False, encoding="utf-8-sig")

if __name__ == "__main__":
    # ================== 配置区域 ==================
    # BASE_URL = "https://192.168.30.100:443"
    # USERNAME = "dtaoclient"
    # PASSWORD = "2*yPTYKdK2*VZvU-"

    BASE_URL = "https://192.168.30.100:443"
    USERNAME = "dtaoclient"
    PASSWORD = "FC*raa*Ir7DU2a-K"
    # ==============================================

    main(BASE_URL,USERNAME,PASSWORD)