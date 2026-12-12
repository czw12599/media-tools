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
      ALIST_URL: "http://192.168.1.100:5244"
      # 115 网盘在 AList 里的挂载路径
      ALIST_MOUNT: "/115网盘"
      # 生成 STRM 时去掉目录树前几层（1=去掉根目录层）
      EXCLUDE_LEVELS: "1"
      # 目录树里已不存在的 STRM 是否自动删除（1=删，0=保留）
      DELETE_ABSENT: "1"
      TZ: "Asia/Shanghai"
    volumes:
      # 迅雷登录态和转存记录，沿用旧项目目录，切换不丢登录
      - /path/to/media-tools/data:/data
      # STRM 输出目录，Emby 媒体库指向这里
      - /path/to/strm:/strm
```

数据卷沿用旧项目目录：迅雷登录与转存记录在 `/data`，STRM 输出在 `/strm`，从旧容器切换不丢数据。

## 一键拉取 / 更新镜像

```bash
docker pull ghcr.nju.edu.cn/czw12599/media-tools:latest
```

拉完删除旧容器，在项目里重新启动即为新版；面板带版本号和「检查更新」按钮。

## 免责声明

- 本项目仅供个人学习与技术研究使用，请勿用于任何商业用途。
- 本项目不提供、不存储、不分发任何影视、音乐等受版权保护的内容；磁力搜索结果来自第三方公开站点，STRM 文件仅为指向用户自有网盘的文本链接。内容的合法性与版权归属由使用者自行判断和负责。
- 使用者应确保其使用行为符合所在国家/地区的法律法规以及迅雷、115、AList 等第三方服务的用户协议。因使用本项目产生的任何纠纷、损失或法律责任，由使用者自行承担，项目作者不承担任何责任。
- 本项目按「现状」提供，不提供任何明示或默示的担保，包括但不限于可用性、稳定性与数据安全。请自行备份重要数据。
- 迅雷、115 网盘等名称与商标归其各自权利人所有，本项目与上述公司无任何关联。
- 如权利人认为本项目侵犯其合法权益，请通过 GitHub Issues 联系，作者将及时处理。
