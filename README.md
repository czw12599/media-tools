# media-tools

磁力转存 + 115-STRM 二合一面板，一个容器一个端口。

- **磁力转存**（原 Magnet to Cloud）：搜索磁力、多选批量转存到迅雷网盘、自动清理小文件、转存后改名
- **115-STRM**（原 115-strm-auto）：面板选择 115 目录树文件，按文件名生成 STRM 指向 AList 直链

面板顶部标签页切换，端口 `7280`。

## docker-compose.yml

```yaml
services:
  media-tools:
    image: ghcr.nju.edu.cn/czw12599/media-tools:latest
    container_name: media-tools
    restart: unless-stopped
    ports:
      - "7280:7280"
    environment:
      PORT: "7280"
      HEADLESS: "true"
      ALIST_URL: "http://192.168.110.200:5244"
      ALIST_MOUNT: "/115网盘"
      EXCLUDE_LEVELS: "1"
      DELETE_ABSENT: "1"
      TZ: "Asia/Shanghai"
    volumes:
      - /vol2/1000/file-to-netdisk/data:/data
      - /vol2/1000/本地strm/115网盘:/strm
```

数据卷沿用旧项目目录：迅雷登录与转存记录在 `/data`，STRM 输出在 `/strm`，从旧容器切换不丢数据。

## 一键拉取 / 更新镜像

```bash
docker pull ghcr.nju.edu.cn/czw12599/media-tools:latest
```

拉完删除旧容器，在项目里重新启动即为新版；面板带版本号和「检查更新」按钮。
