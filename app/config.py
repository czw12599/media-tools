"""全局配置：全部来自环境变量，见 .env.example。"""

import os
from pathlib import Path

# 服务监听端口（容器内）
PORT = int(os.getenv("PORT", "7280"))

# 数据目录：保存浏览器登录 profile、调试截图等，映射到宿主机卷 /data
DATA_DIR = Path(os.getenv("DATA_DIR", "/data"))
PROFILE_DIR = DATA_DIR / "profile"
DEBUG_DIR = DATA_DIR / "debug"

# 数据库目录：转存记录的 SQLite 文件，宿主机上是 ./data/db/transfers.db
DB_DIR = DATA_DIR / "db"
DB_PATH = DB_DIR / "transfers.db"

# 磁力搜索数据源基址，URL 中用 {query} 作为关键词占位符。
# 默认使用无极磁力（ØMagnet）：搜索页 → 挑文件最大的结果进详情页 → 提取 magnet。
# 该站域名会轮换，失效时到官方发布页 https://cili.st/ 查最新域名，
# 然后用环境变量 MAGNET_SEARCH_BASE 覆盖即可，例如：
#   MAGNET_SEARCH_BASE=https://0cili.eu/search?q={query}
# 显式设置为空字符串则禁用搜索：此时只能直接粘贴磁力链接。
MAGNET_SEARCH_BASE = os.getenv(
    "MAGNET_SEARCH_BASE", "https://0cili.eu/search?q={query}"
).strip()

# 无极磁力镜像域名（官方发布页 https://cili.st/ ，2026-12-11 核对）：
# 主域名被 DNS 污染/连不上时按顺序自动切换。仅当使用默认数据源时启用；
# 自定义 MAGNET_SEARCH_BASE 时不套用这些镜像。
MAGNET_SEARCH_MIRRORS = [
    "https://xcili.net/search?q={query}",
    "https://1cili.net/search?q={query}",
    "https://cili.info/search?q={query}",
    "https://cili.uk/search?q={query}",
    "https://wuji.me/search?q={query}",
]

# 默认目标文件夹（网盘内的文件夹名）；留空表示根目录。
# 界面里填写的目标文件夹优先于此默认值。
TARGET_FOLDER = os.getenv("TARGET_FOLDER", "").strip()

# 是否以无头模式运行 Chromium。扫码登录用的是页面截图，无头模式即可；
# 本地调试想看浏览器界面时可设为 false（需要图形环境）。
HEADLESS = os.getenv("HEADLESS", "true").lower() not in ("0", "false", "no")

# 迅雷网盘网址，一般不用改
XUNLEI_PAN_URL = os.getenv("XUNLEI_PAN_URL", "https://pan.xunlei.com/")
