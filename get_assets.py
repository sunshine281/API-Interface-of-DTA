import requests
import json
import urllib3
from collections import defaultdict

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ================== 配置区域 ==================
BASE_URL = "https://192.168.30.100:443"
USERNAME = "dtaoclient"
PASSWORD = "R_66q.oA-iKvkQLy"
# ==============================================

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

def get_assets(base_url, token):
    """获取所有资产列表"""
    url = f"{base_url}/dta-onsite/api/assets"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    try:
        response = requests.get(url, headers=headers, verify=False, timeout=30)
        response.raise_for_status()
        return response.json()
    except Exception as e:
        print(f"资产查询失败: {e}")
        return None

def build_generic_tree(assets):
    """
    根据 parent_asset_id 构建任意深度的资产树。
    返回: (roots, node_map)
        roots: 顶级节点列表（没有父节点的资产）
        node_map: { asset_id: node_dict }
    每个 node_dict 包含:
        id, type, display_name, enabled (仅通道有效), children: [], props: {}
    """
    # 1. 解析所有资产为节点
    nodes = {}
    for item in assets:
        asset = item.get("asset", {})
        aid = asset.get("id")
        if not aid:
            continue
        props = {p["key"]: p["value"] for p in asset.get("propertyList", [])}
        # 通道启用状态
        enabled = True
        if asset.get("type") == "cmchan":
            enabled_str = props.get("enabled", "true")
            enabled = enabled_str.lower() == "true" if isinstance(enabled_str, str) else bool(enabled_str)
        nodes[aid] = {
            "id": aid,
            "type": asset.get("type", "unknown"),
            "display_name": props.get("display_name", props.get("name", aid)),
            "parent_id": asset.get("parent_asset_id"),
            "enabled": enabled,
            "children": [],
            "props": props
        }

    # 2. 建立父子关系
    roots = []
    for node in nodes.values():
        parent_id = node["parent_id"]
        if parent_id and parent_id in nodes:
            nodes[parent_id]["children"].append(node)
        else:
            roots.append(node)

    return roots, nodes

def print_tree(nodes, level=0, prefix=""):
    """
    递归打印树形结构。
    nodes: 当前层级的节点列表
    level: 当前层级深度（用于缩进）
    prefix: 前缀符号（用于树枝连线）
    """
    for i, node in enumerate(nodes):
        is_last = (i == len(nodes) - 1)
        connector = "└─ " if is_last else "├─ "
        # 构建状态标记（仅通道显示禁用）
        status = ""
        if node["type"] == "cmchan" and not node["enabled"]:
            status = " ← 禁用"
        # 打印节点
        print(f"{prefix}{connector}{node['display_name']} ({node['type']}, ID: {node['id'][:8]}...){status}")
        # 递归子节点
        child_prefix = prefix + ("    " if is_last else "│   ")
        if node["children"]:
            print_tree(node["children"], level+1, child_prefix)

def main():
    # 1. 登录
    token = login(BASE_URL, USERNAME, PASSWORD)
    if not token:
        return

    # 2. 获取所有资产
    assets = get_assets(BASE_URL, token)
    if not assets:
        return

    print(f"成功获取 {len(assets)} 条原始资产记录。")

    # 3. 构建通用树
    roots, _ = build_generic_tree(assets)

    # 4. 打印完整层级
    print("\n===== 完整工厂资产层级 =====")
    print_tree(roots)

if __name__ == "__main__":
    main()