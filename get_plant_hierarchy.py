import requests
import json
import urllib3
from collections import defaultdict

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ================== 配置区域 ==================
BASE_URL = "https://192.168.30.100:443"
USERNAME = "dtaoclient"
PASSWORD = "t.tdTm-2vC__d5_C"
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


# ==========================================
# 3. 获取工厂层级结构函数
# ==========================================
def get_plant_hierarchy(token):
    """
    使用 Token 调用工厂层级接口
    """
    # 根据你提供的 JSON 数据，可能接口是 /dta-onsite/api/plant-items
    # 或者 /dta-onsite/api/plant-items/hierarchy
    # 先尝试最可能的路径
    hierarchy_url = f"{BASE_URL}/dta-onsite/api/plant-items/hierarchy"  # 也可能是 /plant-items/hierarchy
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json"
    }

    try:
        response = requests.get(hierarchy_url, headers=headers, verify=False)
        response.raise_for_status()

        print("✅ 成功获取工厂层级数据")
        return response.json()

    except requests.exceptions.RequestException as e:
        print(f"❌ 获取层级结构失败: {e}")
        print("提示：请确认接口路径是否正确。尝试 /dta-onsite/api/plant-items 或 /dta-onsite/api/plant-items/hierarchy")
        return None


# ==========================================
# 4. 数据处理与打印函数
# ==========================================

def find_children(node_id, all_nodes):
    """
    辅助函数：根据 parent_id 查找所有子节点
    """
    children = []
    for node in all_nodes:
        if node.get("plantItem", {}).get("parent_id") == node_id:
            children.append(node)
    return children


def print_node_tree(node, all_nodes_list, level=0):
    """
    递归打印节点树
    node: 当前节点
    all_nodes_list: 完整的节点列表
    level: 当前层级（默认0）
    """
    plant_item = node.get("plantItem", {})
    node_id = plant_item.get("id", "N/A")
    node_type = plant_item.get("type", "N/A")
    name = "N/A"

    # 从 propertyList 中提取 name
    prop_list = plant_item.get("propertyList", [])
    for prop in prop_list:
        if prop.get("key") == "name":
            name = prop.get("value", "N/A")
            break

    # 打印当前节点
    indent = "   " * level + "|- "
    status = node.get("status", "")
    print(f"{indent}[{node_type}] {name} (ID: {node_id[:8]}...) - {status}")

    # 查找并打印子节点
    children = find_children(node_id, all_nodes_list)
    for child in children:
        print_node_tree(child, all_nodes_list, level + 1)


# ==========================================
# 5. 主程序入口
# ==========================================
def main():
    # Step 1: 获取 Token
    token = login(BASE_URL, USERNAME, PASSWORD)
    if not token:
        return

    # Step 2: 获取层级数据
    hierarchy_data = get_plant_hierarchy(token)
    if not hierarchy_data:
        return

    # Step 3: 解析并打印
    # 假设返回的是列表（根据你提供的 JSON 样本）
    nodes_list = hierarchy_data if isinstance(hierarchy_data, list) else hierarchy_data.get("data", [])

    if not nodes_list:
        print("⚠️ 未获取到节点数据")
        return

    print("\n===== 工厂层级结构树 =====")

    # 找到根节点 (parent_id 为 None 或指向特殊根 ID)
    # root_nodes = [node for node in nodes_list if node.get("plantItem", {}).get("parent_id") is None or
    #               node.get("plantItem", {}).get("parent_id") == "00000000-0000-0000-0000-000000000000"]
    root_nodes = [node for node in nodes_list if node.get("plantItem", {}).get("parent_id") is None]
    if not root_nodes:
        # 如果没有明显的根节点，尝试寻找 parent_id 不在列表中的节点作为根
        all_ids = set([n.get("plantItem", {}).get("id") for n in nodes_list])
        root_nodes = [node for node in nodes_list if node.get("plantItem", {}).get("parent_id") not in all_ids]

    for root in root_nodes:
        print_node_tree(root, nodes_list, 0)


if __name__ == "__main__":
    main()