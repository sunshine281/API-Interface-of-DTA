import logging
import sys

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
LOG_FILE = "logger.log"
file_handler = logging.FileHandler(LOG_FILE, encoding='utf-8')
file_handler.setLevel(logging.INFO)
file_handler.setFormatter(logging.Formatter(
    "%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
))
root_logger.addHandler(file_handler)

logger = logging.getLogger(__name__)

if __name__ == '__main__':
    logger.info("这是一条 info 日志")
