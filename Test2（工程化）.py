"""
KPI 数据聚合与 MQTT 转发服务（双 Broker 版 + 长期运行）

功能：
    1. 从 API 获取 KPI 元数据（kpi_id、kpi_name、所属通道路径）
    2. 连接源 Broker 订阅每个 KPI 的原始数据 Topic，实时接收数据
    3. 从 payload 的 data[] 数组中遍历每个 KPI，提取 metaData.key、value、datetime
    4. 按"参考 KPI"触发批次发布：参考 KPI 再次到达时发布上一批，开启新一批
    5. 聚合后的数据通过独立 Broker（broker.emqx.io）转发，规避原 Broker ACL 限制
    6. 每 23 小时自动刷新 Token，每 24 小时刷新 KPI 元数据，适合长期服务器部署

数据流：
    源 Broker[KPI 源 Topic] → on_message() → ts_buffer → _do_publish() → 转发 Broker[通道 Topic]
"""

import get_kpi_info

import json
import logging
import signal
import ssl
import sys
import time
import threading
from collections import defaultdict
from typing import Any, Dict, Optional

import paho.mqtt.client as mqtt
import pandas as pd
import queue

_publish_queue = queue.Queue()

# ============================================================================
# 日志配置
# INFO 级别输出到 stdout（正常色），WARNING 及以上输出到 stderr（红色）
# 同时输出到文件（服务器长期运行）
# ============================================================================

class _InfoFilter(logging.Filter):
    """只放行 INFO 及以下级别的日志（DEBUG、INFO）"""
    def filter(self, record):
        return record.levelno <= logging.INFO

root_logger = logging.getLogger()
root_logger.setLevel(logging.INFO)
root_logger.handlers.clear()

# Handler 1：INFO 及以下 → stdout（终端正常颜色）
stdout_handler = logging.StreamHandler(sys.stdout)
stdout_handler.setLevel(logging.DEBUG)
stdout_handler.addFilter(_InfoFilter())
stdout_handler.setFormatter(logging.Formatter(
    "%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
))
root_logger.addHandler(stdout_handler)

# Handler 2：WARNING 及以上 → stderr（终端红色）
stderr_handler = logging.StreamHandler(sys.stderr)
stderr_handler.setLevel(logging.WARNING)
stderr_handler.setFormatter(logging.Formatter(
    "%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
))
root_logger.addHandler(stderr_handler)

# Handler 3：文件日志（长期运行，方便排查问题）
LOG_FILE = "kpi_to_mqtt.log"
file_handler = logging.FileHandler(LOG_FILE, encoding='utf-8')
file_handler.setLevel(logging.INFO)
file_handler.setFormatter(logging.Formatter(
    "%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
))
root_logger.addHandler(file_handler)

logger = logging.getLogger(__name__)

# ============================================================================
# 源 Broker 连接配置（用于订阅 KPI 源数据）
# ============================================================================
SOURCE_BROKER = "192.168.30.100"
SOURCE_PORT = 8883
SOURCE_USERNAME = "dtaoclient"
SOURCE_PASSWORD = "69jeO8LkoKVfDi_S"
SOURCE_KEEPALIVE = 120
SOURCE_RECONNECT_MIN = 1
SOURCE_RECONNECT_MAX = 60

# ============================================================================
# 转发 Broker 连接配置（用于发布聚合数据）
# ============================================================================
# FORWARD_BROKER = "broker.emqx.io"
# FORWARD_PORT = 1883
# FORWARD_KEEPALIVE = 60
FORWARD_BROKER = "192.168.30.130"
FORWARD_PORT = 30083
FORWARD_KEEPALIVE = 60

# ============================================================================
# API 配置
# ============================================================================
BASE_URL = "https://192.168.30.100:443"
API_USERNAME = "dtaoclient"
API_PASSWORD = "3L7_9J2MxzahuuFF"

# ============================================================================
# 业务配置
# ============================================================================
# EXCLUDED_KPI_NAMES = ['e(f)', 'a(f)', 'v(f)', 'ActualValue']
EXCLUDED_KPI_NAMES = ['e(f)', 'a(f)', 'v(f)']
FLUSH_TIMEOUT_SEC = 10.0

# Token 刷新间隔（秒），提前 1 小时刷新，避免过期
TOKEN_REFRESH_SEC = 23 * 3600

# KPI 元数据刷新间隔（秒），每天重新拉取一次，确保新增 KPI 也能被订阅
KPI_REFRESH_SEC = 24 * 3600

# 全局优雅退出标志
_shutdown_flag = threading.Event()

# ============================================================================
# 源 Broker 回调函数（订阅 KPI 原始数据）
# ============================================================================

def on_connect_source(client, userdata, flags, reason_code, properties):
    """连接原 Broker 成功后，订阅所有 KPI 源 Topic（VERSION2 签名）"""
    if reason_code.is_failure:
        logger.error("源 Broker 连接失败，返回码: %s", reason_code)
    else:
        kpi_mapping = userdata.get("kpi_mapping", {})
        logger.info("🔗 源 Broker 连接成功！开始订阅 %d 个 KPI 源 Topic...", len(kpi_mapping))
        for kpi_id, info in kpi_mapping.items():
            source_topic = f"dtao/adapters/cmsw/assets/{kpi_id}/data"
            client.subscribe(source_topic, qos=1)
            logger.info("  订阅: %s  (KPI: %s)", source_topic, info["kpi_name"])

def on_disconnect_source(client, userdata, disconnect_flags, reason_code, properties):
    """源 Broker 断开回调（VERSION2 签名）"""
    if reason_code.is_failure:
        logger.warning("源 Broker 意外断开，返回码: %s，等待自动重连...", reason_code)
    else:
        logger.info("源 Broker 正常断开连接")

def on_subscribe_source(client, userdata, mid, reason_code_list, properties=None):
    for i, rc in enumerate(reason_code_list):
        logger.info("  订阅确认 mid=%s 结果码=%s", mid, rc)

def on_message_source(client, userdata, msg):
    """收到原始 KPI 数据，解析后放入聚合缓冲区"""
    kpi_id = None
    try:
        payload_str = msg.payload.decode('utf-8')
        payload = json.loads(payload_str)

        kpi_id = msg.topic.split('/')[-2]

        kpi_mapping = userdata.get("kpi_mapping", {})
        if kpi_id not in kpi_mapping:
            logger.warning("未知的 kpi_id: %s，忽略", kpi_id)
            return
        channel_topic = kpi_mapping[kpi_id]["channel_topic"]

        data_list = payload.get('data', [])
        if not isinstance(data_list, list):
            logger.warning("payload 中 data 字段不是数组: %s", payload_str[:200])
            return

        stats = userdata.get("stats", {})

        for item in data_list:
            if not isinstance(item, dict):
                continue

            meta = item.get('metaData', {})
            kpi_name = meta.get('key', '').strip() if isinstance(meta, dict) else ''

            raw_value = item.get('value')
            raw_ts = item.get('datetime', '').strip()

            if not kpi_name or raw_value is None or not raw_ts:
                continue

            try:
                value = float(raw_value)
            except (ValueError, TypeError):
                logger.warning("value 无法转为数值: %s", raw_value)
                continue

            ts_batch = raw_ts[:19] if len(raw_ts) >= 19 else raw_ts

            stats["msg_received"] = stats.get("msg_received", 0) + 1
            stats["last_msg_time"] = time.time()

            logger.info(
                "📥 收到 | kpi=%s value=%.4f time=%s 通道=%s (第%d条)",
                kpi_name, value, raw_ts, channel_topic, stats["msg_received"],
            )

            _buffer_and_publish(channel_topic, ts_batch, kpi_name, value, userdata)

    except json.JSONDecodeError:
        logger.warning("JSON 解析失败，kpi_id=%s", kpi_id or '?')
    except Exception as e:
        logger.error("处理消息异常: %s", e, exc_info=True)

# ============================================================================
# 转发 Broker 回调函数
# ============================================================================

def on_connect_forward(client, userdata, flags, reason_code, properties):
    """转发 Broker 连接回调（VERSION2 签名）"""
    if reason_code.is_failure:
        logger.error("转发 Broker 连接失败，返回码: %s", reason_code)
    else:
        logger.info("🚀 转发 Broker 连接成功！(broker.emqx.io:%d)", FORWARD_PORT)

def on_disconnect_forward(client, userdata, disconnect_flags, reason_code, properties):
    """转发 Broker 断开回调（VERSION2 签名）"""
    if reason_code.is_failure:
        logger.warning("转发 Broker 意外断开，返回码: %s，等待自动重连...", reason_code)

def on_publish_forward(client, userdata, mid, reason_code, properties=None):
    if reason_code == 0:
        logger.info("✅ 转发发布成功 mid=%s", mid)
    else:
        logger.error("❌ 转发发布失败 mid=%s 结果码=%s", mid, reason_code)

# ============================================================================
# 批次聚合缓冲与发布（按参考 KPI 触发）
# ============================================================================


def _buffer_and_publish(channel_topic, ts, kpi_name, value, userdata):
    """
    多缓冲区聚合：每个时间戳独立缓冲，解决 MQTT 消息乱序到达问题

    【为什么需要多缓冲区】
      MQTT 消息到达顺序 ≠ 数据产生时间顺序。例如：
      09:20:24 批次的数据可能先到达，09:20:14 批次的数据后到达。
      单缓冲区模式下时间戳一变就切换发布，导致两个批次都残缺。

    【多缓冲区设计】
      每个 (通道, 时间戳) 组合拥有独立的缓冲区，互不干扰：
        ts_buffer = {
            "通道A": {
                "09:20:14": {"kpi_data": {...}, "batch_ts": "...", "timer": T1},
                "09:20:24": {"kpi_data": {...}, "batch_ts": "...", "timer": T2},
            }
        }
      每个缓冲区有独立的超时定时器，超时后自动发布该批次。
    """
    ts_buffer = userdata.get("ts_buffer", {})
    cache_lock = userdata.get("cache_lock")

    with cache_lock:
        # ── 确保通道存在 ──
        if channel_topic not in ts_buffer:
            ts_buffer[channel_topic] = {}

        channel_buffers = ts_buffer[channel_topic]

        # ── 找到或创建该时间戳的独立缓冲区 ──
        if ts not in channel_buffers:
            channel_buffers[ts] = {
                "kpi_data": {},
                "batch_ts": ts,
                "timer": None,
            }

        batch = channel_buffers[ts]

        # ── 写入 KPI（同名覆盖时警告，正常情况不应发生） ──
        if kpi_name in batch["kpi_data"]:
            logger.warning("⚠️ 重复KPI: %s[%s] (%.4f→%.4f)，已覆盖",
                          ts, kpi_name,
                          batch["kpi_data"][kpi_name], value)
        batch["kpi_data"][kpi_name] = value

        # ── 重置该批次的超时定时器（每次新数据到达都重新计时） ──
        if batch["timer"] is not None:
            batch["timer"].cancel()
        timeout_timer = threading.Timer(
            FLUSH_TIMEOUT_SEC, _flush_batch,
            args=(channel_topic, ts, userdata),
        )
        timeout_timer.daemon = True
        batch["timer"] = timeout_timer
        timeout_timer.start()

def _flush_batch(channel_topic, ts, userdata):
    """超时发布指定时间戳的批次（多缓冲区模式）"""
    ts_buffer = userdata.get("ts_buffer", {})
    cache_lock = userdata.get("cache_lock")

    with cache_lock:
        channel_buffers = ts_buffer.get(channel_topic, {})
        batch = channel_buffers.pop(ts, None)
        if batch is None:
            return  # 批次已被其他方式发布（安全兜底）
        if batch.get("timer"):
            batch["timer"].cancel()
        # 清理空通道
        if not channel_buffers:
            ts_buffer.pop(channel_topic, None)

    logger.info("⏰ 超时发布，通道: %s, 时间戳: %s", channel_topic, ts)
    _do_publish(channel_topic, batch, userdata)


def _publish_worker(forward_client):
    """后台线程：使用转发 Broker 发送聚合消息"""
    while not _shutdown_flag.is_set():
        try:
            channel_topic, data_to_send = _publish_queue.get(timeout=1)
            info = forward_client.publish(channel_topic, data_to_send, qos=1)
            logger.info("📡 转发入队: rc=%s mid=%s topic=%s", info.rc, info.mid, channel_topic)
            info.wait_for_publish(timeout=10)
            logger.info("📡 转发完成: mid=%s is_published=%s", info.mid, info.is_published())
        except queue.Empty:
            continue
        except RuntimeError:
            logger.error("转发超时: mid=%s", info.mid)
        except Exception as e:
            logger.error("转发异常: %s", e)

def _do_publish(channel_topic, entry, userdata):
    """构建聚合 JSON 并放入发布队列"""
    kpi_data = entry["kpi_data"]
    batch_ts = entry["batch_ts"]

    if not kpi_data:
        return

    payload = {"timestamp": batch_ts}
    payload.update(kpi_data)
    data_to_send = json.dumps(payload, ensure_ascii=False)

    _publish_queue.put((channel_topic, data_to_send))

    stats = userdata.get("stats", {})
    stats["msg_published"] = stats.get("msg_published", 0) + 1

    logger.info("=" * 60)
    logger.info("📤 聚合发布 (第%d次) → Topic: %s", stats["msg_published"], channel_topic)
    logger.info("  timestamp : %s", batch_ts)
    logger.info("  KPI 数量 : %d", len(kpi_data))
    logger.info("  ─────────────────────────────────────────")
    for k, v in kpi_data.items():
        logger.info("  │ %-28s = %.4f", k, v)
    logger.info("  ─────────────────────────────────────────")
    logger.info("  JSON: %s", data_to_send)
    logger.info("=" * 60)

def _flush_timeout(channel_topic, userdata):
    """超时兜底发布"""
    ts_buffer = userdata.get("ts_buffer", {})
    cache_lock = userdata.get("cache_lock")

    with cache_lock:
        entry = ts_buffer.pop(channel_topic, None)

    if entry is None:
        return

    logger.info("⏰ 超时兜底发布，通道: %s", channel_topic)
    _do_publish(channel_topic, entry, userdata)

# ============================================================================
# 定时刷新任务（Token + KPI 元数据）
# ============================================================================

def _token_refresh_loop(userdata):
    """每 23 小时刷新一次 Token，防止过期"""
    while not _shutdown_flag.wait(timeout=TOKEN_REFRESH_SEC):
        logger.info("🔄 正在刷新 Token...")
        try:
            new_token = get_kpi_info.login(BASE_URL, API_USERNAME, API_PASSWORD)
            if new_token:
                userdata["api_token"] = new_token
                logger.info("✅ Token 刷新成功")
            else:
                logger.error("❌ Token 刷新失败，将在下次周期重试")
        except Exception as e:
            logger.error("❌ Token 刷新异常: %s", e, exc_info=True)

def _kpi_refresh_loop(source_client, userdata):
    """每 24 小时重新拉取 KPI 元数据，并更新订阅"""
    while not _shutdown_flag.wait(timeout=KPI_REFRESH_SEC):
        logger.info("🔄 正在刷新 KPI 元数据...")
        try:
            df_kpi = get_kpi_info.main(BASE_URL, API_USERNAME, API_PASSWORD)
            if df_kpi is None or df_kpi.empty:
                logger.error("❌ KPI 元数据刷新失败，返回为空")
                continue

            new_mapping = {}
            new_channel_to_kpis = defaultdict(list)

            for _, row in df_kpi.iterrows():
                kpi_name = row['kpi_name']
                if kpi_name in EXCLUDED_KPI_NAMES:
                    continue

                full_path = row['full_path_names']
                last_slash = full_path.rfind('/')
                channel_path = full_path[:last_slash] if last_slash != -1 else full_path
                channel_topic = channel_path.replace(' ', '_')

                new_mapping[row['kpi_id']] = {
                    "channel_topic": channel_topic,
                    "kpi_name": kpi_name,
                }
                new_channel_to_kpis[channel_topic].append(kpi_name)

            old_ids = set(userdata["kpi_mapping"].keys())
            new_ids = set(new_mapping.keys())

            for removed_id in old_ids - new_ids:
                old_topic = f"dtao/adapters/cmsw/assets/{removed_id}/data"
                source_client.unsubscribe(old_topic)
                logger.info("  取消订阅: %s (KPI 已移除)", old_topic)

            for added_id in new_ids - old_ids:
                new_topic = f"dtao/adapters/cmsw/assets/{added_id}/data"
                source_client.subscribe(new_topic, qos=1)
                logger.info("  新增订阅: %s (KPI: %s)", new_topic, new_mapping[added_id]["kpi_name"])

            cache_lock = userdata["cache_lock"]
            with cache_lock:
                userdata["kpi_mapping"] = new_mapping
                userdata["channel_to_kpis"] = new_channel_to_kpis

            logger.info(
                "✅ KPI 元数据刷新完成: 有效=%d (新增=%d, 移除=%d)",
                len(new_mapping), len(new_ids - old_ids), len(old_ids - new_ids),
            )

        except Exception as e:
            logger.error("❌ KPI 刷新异常: %s", e, exc_info=True)

# ============================================================================
# 信号处理 & 心跳线程
# ============================================================================

def _signal_handler(signum, frame):
    logger.info("收到退出信号 (signal=%d)，正在优雅关闭...", signum)
    _shutdown_flag.set()

def _heartbeat_loop(userdata):
    while not _shutdown_flag.wait(timeout=30):
        stats = userdata.get("stats", {})
        ts_buffer = userdata.get("ts_buffer", {})
        cache_lock = userdata.get("cache_lock")

        msg_count = stats.get("msg_received", 0)
        pub_count = stats.get("msg_published", 0)
        last_time = stats.get("last_msg_time", 0)
        run_time = time.time() - stats.get("start_time", time.time())

        if last_time > 0:
            idle_str = f"{time.time() - last_time:.0f}秒前"
        else:
            idle_str = "尚未收到数据"

        with cache_lock:
            # 窗口数 = 所有通道下所有时间戳的批次总数
            pending_windows = sum(len(batches) for batches in ts_buffer.values())

            # KPI 数 = 两层遍历取 batch["kpi_data"]
            pending_kpis = sum(
                len(batch["kpi_data"])
                for batches in ts_buffer.values()  # 遍历每个通道
                for batch in batches.values()  # 遍历每个时间戳的批次
            )

        logger.info(
            "💓 心跳 | 运行: %.0f秒 | 接收: %d条 | 发布: %d次 | 缓冲窗口: %d(%d KPI) | 最后数据: %s",
            run_time, msg_count, pub_count, pending_windows, pending_kpis, idle_str,
        )

# ============================================================================
# 主函数
# ============================================================================

def _run_once():
    """单次运行逻辑（被 main() 外层循环包裹，崩溃自动重试）"""
    logger.info("正在从 API 获取 KPI 元数据...")
    df_kpi = get_kpi_info.main(BASE_URL, API_USERNAME, API_PASSWORD)
    logger.info("API 返回 %d 条 KPI 记录", len(df_kpi))

    # 构建 kpi_id → (channel_topic, kpi_name) 映射表
    kpi_mapping = {}
    skipped_count = 0

    for _, row in df_kpi.iterrows():
        kpi_name = row['kpi_name']

        if kpi_name in EXCLUDED_KPI_NAMES:
            logger.info("⏭️  跳过排除 KPI: %s (ID: %s)", kpi_name, row['kpi_id'])
            skipped_count += 1
            continue

        full_path = row['full_path_names']
        last_slash = full_path.rfind('/')
        channel_path = full_path[:last_slash] if last_slash != -1 else full_path
        channel_topic = channel_path.replace(' ', '_')

        kpi_mapping[row['kpi_id']] = {
            "channel_topic": channel_topic,
            "kpi_name": kpi_name,
        }

    logger.info(
        "KPI 映射构建完成: 有效=%d, 已跳过=%d, 总计=%d",
        len(kpi_mapping), skipped_count, len(df_kpi),
    )

    channel_to_kpis = defaultdict(list)
    for kpi_id, info in kpi_mapping.items():
        ch = info["channel_topic"]
        kn = info["kpi_name"]
        channel_to_kpis[ch].append(kn)

    logger.info("── 通道与 KPI 映射关系 ──")
    for ch_topic, kpi_names in channel_to_kpis.items():
        logger.info("  通道: %s", ch_topic)
        for kn in kpi_names:
            logger.info("    └─ %s", kn)

    # 初始化共享数据
    ts_buffer = {}
    cache_lock = threading.Lock()
    ref_kpi_map = {}
    stats = {
        "msg_received": 0,
        "msg_published": 0,
        "last_msg_time": 0.0,
        "start_time": time.time(),
    }

    userdata = {
        "kpi_mapping": kpi_mapping,
        "ts_buffer": ts_buffer,
        "cache_lock": cache_lock,
        "stats": stats,
        "channel_to_kpis": channel_to_kpis,
        "ref_kpi_map": ref_kpi_map,
        "api_token": None,
    }

    # 创建源 Broker 客户端（订阅 KPI 原始数据）
    source_client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        userdata=userdata,
    )
    source_client.username_pw_set(SOURCE_USERNAME, SOURCE_PASSWORD)
    source_client.tls_set(cert_reqs=ssl.CERT_NONE)
    source_client.tls_insecure_set(True)

    source_client.on_connect = on_connect_source
    source_client.on_disconnect = on_disconnect_source
    source_client.on_message = on_message_source
    source_client.on_subscribe = on_subscribe_source

    source_client.reconnect_delay_set(
        min_delay=SOURCE_RECONNECT_MIN,
        max_delay=SOURCE_RECONNECT_MAX,
    )

    # 创建转发 Broker 客户端（发布聚合数据）
    forward_client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id="dtao_forward",
    )
    forward_client.on_connect = on_connect_forward
    forward_client.on_disconnect = on_disconnect_forward
    forward_client.on_publish = on_publish_forward
    forward_client.reconnect_delay_set(min_delay=1, max_delay=60)

    # 注册信号处理
    signal.signal(signal.SIGINT, _signal_handler)
    signal.signal(signal.SIGTERM, _signal_handler)

    # 启动心跳线程
    heartbeat_thread = threading.Thread(
        target=_heartbeat_loop,
        args=(userdata,),
        daemon=True,
    )
    heartbeat_thread.start()

    # 启动 Token 刷新线程
    token_thread = threading.Thread(
        target=_token_refresh_loop,
        args=(userdata,),
        daemon=True,
    )
    token_thread.start()

    try:
        # 1. 连接转发 Broker
        logger.info("正在连接转发 Broker %s:%d ...", FORWARD_BROKER, FORWARD_PORT)
        forward_client.connect(FORWARD_BROKER, FORWARD_PORT, keepalive=FORWARD_KEEPALIVE)
        forward_client.loop_start()
        logger.info("转发 Broker 客户端已启动")

        # 2. 启动发布线程（使用转发 Broker）
        publish_thread = threading.Thread(
            target=_publish_worker,
            args=(forward_client,),
            daemon=True,
        )
        publish_thread.start()

        # 3. 连接源 Broker
        logger.info("正在连接源 Broker %s:%d ...", SOURCE_BROKER, SOURCE_PORT)
        source_client.connect(SOURCE_BROKER, SOURCE_PORT, keepalive=SOURCE_KEEPALIVE)
        source_client.loop_start()
        logger.info("源 Broker 客户端已启动，等待数据... (按 Ctrl+C 退出)")

        # 4. 启动 KPI 刷新线程（需要 source_client 对象）
        kpi_refresh_thread = threading.Thread(
            target=_kpi_refresh_loop,
            args=(source_client, userdata),
            daemon=True,
        )
        kpi_refresh_thread.start()

        _shutdown_flag.wait()
        return  # 正常退出

    except TimeoutError:
        logger.error("连接超时！请检查网络。")
    except ConnectionRefusedError:
        logger.error("连接被拒绝！请确认 MQTT 服务是否正在运行。")
    except Exception as e:
        logger.error("启动异常: %s", e, exc_info=True)
    finally:
        logger.info("正在关闭连接...")
        source_client.loop_stop()
        source_client.disconnect()
        forward_client.loop_stop()
        forward_client.disconnect()
        logger.info("已退出。")

    # 非正常退出，稍等后重试
    time.sleep(10)

def main():
    """主入口，外层保护防止意外崩溃"""
    while not _shutdown_flag.is_set():
        try:
            _run_once()
        except Exception as e:
            logger.error("💥 主循环异常，10 秒后重试: %s", e, exc_info=True)
            time.sleep(10)

if __name__ == "__main__":
    main()