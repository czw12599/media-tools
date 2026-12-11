# media-tools

磁力转存 + 115-STRM 二合一面板，一个容器一个端口。

- **磁力转存**（原 Magnet to Cloud）：搜索磁力、多选批量转存到迅雷网盘、自动清理小文件、转存后改名
- **115-STRM**（原 115-strm-auto）：面板选择 115 目录树文件，按文件名生成 STRM 指向 AList 直链

面板顶部标签页切换，端口 `7280`。

## docker-compose.yml

```yaml
services:
  media-tools:
    # 镜像走南京大学 GHCR 加速，国内拉取快
    image: ghcr.nju.edu.cn/czw12599/media-tools:latest
    container_name: media-tools
    restart: unless-stopped
    ports:
      # 面板端口：磁力转存和 115-STRM 都在这个端口，标签页切换
      - "7280:7280"
    environment:
      # 容器内监听端口，与上面映射保持一致
      PORT: "7280"
      # 迅雷扫码登录用无头浏览器，保持 true
      HEADLESS: "true"
      # AList 地址（115-STRM 生成直链用）
      ALIST_URL: "http://192.168.110.200:5244"
      # 115 网盘在 AList 里的挂载路径
      ALIST_MOUNT: "/115网盘"
      # 生成 STRM 时去掉目录树前几层（1=去掉根目录层）
      EXCLUDE_LEVELS: "1"
      # 目录树里已不存在的 STRM 是否自动删除（1=删，0=保留）
      DELETE_ABSENT: "1"
      TZ: "Asia/Shanghai"
    volumes:
      # 迅雷登录态和转存记录，沿用旧项目目录，切换不丢登录
      - /vol2/1000/file-to-netdisk/data:/data
      # STRM 输出目录，Emby 媒体库指向这里
      - /vol2/1000/本地strm/115网盘:/strm
```

数据卷沿用旧项目目录：迅雷登录与转存记录在 `/data`，STRM 输出在 `/strm`，从旧容器切换不丢数据。

## 一键拉取 / 更新镜像

```bash
docker pull ghcr.nju.edu.cn/czw12599/media-tools:latest
```

拉完删除旧容器，在项目里重新启动即为新版；面板带版本号和「检查更新」按钮。
