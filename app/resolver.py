"""磁力链接解析器：把「番号 / 关键词」解析成 magnet 链接。

数据源可替换
------------
默认数据源是无极磁力（ØMagnet），通过环境变量 MAGNET_SEARCH_BASE 配置，
其 URL 中用 ``{query}`` 作为关键词占位符::

    MAGNET_SEARCH_BASE=https://0cili.eu/search?q={query}

解析分两步（无极磁力的搜索结果页本身不含 magnet）：

1. 抓搜索结果页：若页面直接含 magnet 就用第一个；
2. 否则解析结果列表（详情页链接 + 文件大小），**挑文件最大的那条**，
   打开它的详情页取 magnet（大小解析不到时退回第一条）。
   只看搜索结果第一页。

以后想换数据源（其他站点、多个站点聚合、自建索引服务等），
只需替换 ``_search_first_magnet()`` 的实现，对外接口保持不变。
"""

import re
import urllib.parse

import httpx

from . import config

# 匹配 magnet:?xt=urn:btih:<hash> 及其后的 &dn= / &tr= 等参数
MAGNET_RE = re.compile(r"magnet:\?xt=urn:btih:[A-Za-z0-9]{32,40}[^\"'\s<>]*")

# 详情页链接候选：无极磁力的 /!xxxx，或路径里带 detail / info / torrent 的同站链接
DETAIL_HREF_RE = re.compile(
    r"""href=["'](/![A-Za-z0-9]+|/[^"']*(?:detail|info|torrent)[^"']*)["']""",
    re.IGNORECASE,
)

# 搜索结果行与文件大小（无极磁力结果页每行含详情链接和如 6.2GB 的大小）
ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.DOTALL | re.IGNORECASE)
SIZE_RE = re.compile(r"([\d.]+)\s*(TB|GB|MB|KB|B)\b", re.IGNORECASE)
_SIZE_UNITS = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4}


def _parse_size(row_html: str) -> int:
    """从一行结果 HTML 里解析文件大小（字节数）；解析不到返回 0。"""
    m = SIZE_RE.search(row_html)
    if not m:
        return 0
    try:
        return int(float(m.group(1)) * _SIZE_UNITS[m.group(2).upper()])
    except ValueError:
        return 0


def _rank_detail_urls(html: str, base_url: str) -> list[str]:
    """从搜索结果页提取详情页链接，按文件大小从大到小排序。

    大小解析不到的结果排在后面；完全没有行结构时退回按出现顺序取链接。
    """
    ranked: list[tuple[int, int, str]] = []  # (大小, 出现顺序, 链接)
    seen: set[str] = set()
    for order, row in enumerate(ROW_RE.findall(html)):
        hrefs = DETAIL_HREF_RE.findall(row)
        if not hrefs:
            continue
        url = urllib.parse.urljoin(base_url, hrefs[0])
        if url in seen:
            continue
        seen.add(url)
        ranked.append((_parse_size(row), order, url))
    if not ranked:
        for order, href in enumerate(DETAIL_HREF_RE.findall(html)):
            url = urllib.parse.urljoin(base_url, href)
            if url not in seen:
                seen.add(url)
                ranked.append((0, order, url))
    ranked.sort(key=lambda item: (-item[0], item[1]))
    return [url for _size, _order, url in ranked]

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)


class ResolverError(Exception):
    """解析失败（未配置数据源 / 无结果 / 网络错误等）。"""


def magnet_display_name(magnet: str) -> str:
    """从 magnet 链接的 dn 参数里取出文件名（可能为空）。"""
    query = urllib.parse.urlparse(magnet).query
    params = urllib.parse.parse_qs(query)
    return params.get("dn", [""])[0]


async def resolve_to_magnet(text: str) -> str:
    """把用户输入解析为 magnet 链接。

    - 以 ``magnet:?`` 开头：校验后直接使用；
    - 以 ``http`` 开头：视为搜索结果的详情页链接，进详情页取 magnet；
    - 否则视为番号 / 关键词，走搜索数据源取第一条结果。
    """
    text = (text or "").strip()
    if not text:
        raise ResolverError("输入为空，请输入番号、关键词或磁力链接")
    if text.lower().startswith("magnet:?"):
        if "xt=urn:btih:" not in text.lower():
            raise ResolverError("磁力链接不完整：缺少 xt=urn:btih 参数")
        return text
    if text.lower().startswith(("http://", "https://")):
        return await _detail_page_magnet(text)
    return await _search_first_magnet(text)


async def _detail_page_magnet(detail_url: str) -> str:
    """打开详情页取其中的 magnet 链接。"""
    try:
        async with httpx.AsyncClient(
            timeout=20,
            follow_redirects=True,
            headers={"User-Agent": _USER_AGENT},
        ) as client:
            resp = await client.get(detail_url)
            resp.raise_for_status()
    except httpx.HTTPError as exc:
        raise ResolverError(f"详情页请求失败：{exc}") from exc
    magnet = _extract_magnet(resp.text)
    if not magnet:
        raise ResolverError("详情页里没有找到磁力链接（页面结构可能已变化）")
    return magnet


# ---------- 搜索结果列表（给前端手动选择用） ----------

DATE_RE = re.compile(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}")
ANCHOR_RE = re.compile(
    r"""<a[^>]+href=["']([^"']+)["'][^>]*>(.*?)</a>""",
    re.DOTALL | re.IGNORECASE,
)
TAG_RE = re.compile(r"<[^>]+>")


def _fmt_size(size_bytes: int) -> str:
    if not size_bytes:
        return ""
    value = float(size_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return ""


def _clean_text(html_fragment: str) -> str:
    import html as _html

    text = TAG_RE.sub(" ", html_fragment)
    return re.sub(r"\s+", " ", _html.unescape(text)).strip()


def parse_search_results(html_text: str, base_url: str) -> list[dict]:
    """把搜索结果页解析成结构化列表（保持页面原始顺序，不做大小排序）。

    每条：{title, size, size_bytes, date, detail_url}。
    """
    out: list[dict] = []
    seen: set[str] = set()
    for row in ROW_RE.findall(html_text):
        hrefs = DETAIL_HREF_RE.findall(row)
        if not hrefs:
            continue
        url = urllib.parse.urljoin(base_url, hrefs[0])
        if url in seen:
            continue
        seen.add(url)
        title = ""
        for href, inner in ANCHOR_RE.findall(row):
            if urllib.parse.urljoin(base_url, href) == url:
                title = _clean_text(inner)
                if title:
                    break
        if not title:
            title = _clean_text(row)[:120]
        size_bytes = _parse_size(row)
        date_m = DATE_RE.search(row)
        out.append({
            "title": title,
            "size": _fmt_size(size_bytes),
            "size_bytes": size_bytes,
            "date": date_m.group(0) if date_m else "",
            "detail_url": url,
        })
    if not out:
        # 没有表格行结构时退回全局锚点扫描（大小/日期未知）
        for href, inner in ANCHOR_RE.findall(html_text):
            if not DETAIL_HREF_RE.search(f'href="{href}"'):
                continue
            url = urllib.parse.urljoin(base_url, href)
            if url in seen:
                continue
            seen.add(url)
            title = _clean_text(inner)
            if title:
                out.append({
                    "title": title, "size": "", "size_bytes": 0,
                    "date": "", "detail_url": url,
                })
    return out


def _search_bases() -> list[str]:
    """搜索数据源列表：主域名在前，默认数据源时追加镜像域名自动切换。"""
    base = config.MAGNET_SEARCH_BASE
    if not base:
        return []
    bases = [base]
    if "0cili.eu" in base:
        for mirror in config.MAGNET_SEARCH_MIRRORS:
            if mirror not in bases:
                bases.append(mirror)
    return bases


def _describe_http_error(exc: Exception) -> str:
    """把 httpx 异常翻成可定位的原因（其 str() 对超时/连接失败常为空）。"""
    name = type(exc).__name__
    detail = str(exc).strip()
    cause = exc.__cause__
    while cause is not None and not detail:
        detail = str(cause).strip()
        cause = cause.__cause__
    if "Timeout" in name:
        kind = "连接超时"
    elif "Connect" in name:
        kind = "连接失败（域名解析或网络不通）"
    elif "HTTPStatus" in name:
        kind = "数据源返回错误状态"
    else:
        kind = "请求失败"
    return f"{kind} [{name}]" + (f" {detail}" if detail else "")


async def _fetch_search_page(keyword: str) -> tuple[str, str]:
    """依次尝试主域名与镜像域名抓搜索页，返回 (html, final_url)。

    全部失败时报错并逐个列出每个域名的失败原因，便于定位是
    DNS 污染、网络不通还是数据源本身的问题。
    """
    bases = _search_bases()
    if not bases:
        raise ResolverError(
            "磁力搜索数据源已禁用（MAGNET_SEARCH_BASE 为空），"
            "请直接粘贴 magnet:? 开头的磁力链接")
    errors: list[str] = []
    async with httpx.AsyncClient(
        timeout=15,
        follow_redirects=True,
        headers={"User-Agent": _USER_AGENT},
    ) as client:
        for base in bases:
            url = base.replace("{query}", urllib.parse.quote(keyword))
            host = urllib.parse.urlparse(url).hostname or url
            try:
                resp = await client.get(url)
                resp.raise_for_status()
                return resp.text, str(resp.url)
            except httpx.HTTPError as exc:
                errors.append(f"{host}: {_describe_http_error(exc)}")
    raise ResolverError(
        "搜索数据源请求失败（已试主域名与镜像）："
        + "；".join(errors)
        + "。可到 https://cili.st/ 查最新域名")


async def search_magnets(keyword: str) -> list[dict]:
    """搜索番号/关键词，返回结果列表供用户手动挑（不自动选最大）。"""
    keyword = (keyword or "").strip()
    if not keyword:
        raise ResolverError("请输入要搜索的番号或关键词")
    html_text, final_url = await _fetch_search_page(keyword)
    results = parse_search_results(html_text, final_url)
    if not results:
        raise ResolverError(
            "没有搜到结果：换个关键词试试，或数据源页面结构已变化"
            "（无极磁力域名会轮换，失效时到 https://cili.st/ 查最新域名）")
    return results[:30]


def _extract_magnet(html: str) -> str | None:
    match = MAGNET_RE.search(html)
    if not match:
        return None
    # 页面里的 & 经常被转义成 &amp;，还原一下
    return match.group(0).replace("&amp;", "&")


async def _search_first_magnet(keyword: str) -> str:
    html, final_url = await _fetch_search_page(keyword)

    # 第一步：搜索结果页直接含 magnet
    magnet = _extract_magnet(html)
    if magnet:
        return magnet

    # 第二步：进详情页找（无极磁力 ØMagnet 的结果页只有详情链接），
    # 按文件大小从大到小试，最多试前 3 条
    candidates = _rank_detail_urls(html, final_url)[:3]
    async with httpx.AsyncClient(
        timeout=15,
        follow_redirects=True,
        headers={"User-Agent": _USER_AGENT},
    ) as client:
        for detail_url in candidates:
            try:
                dresp = await client.get(detail_url)
                dresp.raise_for_status()
            except httpx.HTTPError:
                continue
            magnet = _extract_magnet(dresp.text)
            if magnet:
                return magnet

    raise ResolverError(
        "未解析到磁力链接：搜索无结果，或数据源页面结构已变化"
        "（无极磁力域名会轮换，失效时到 https://cili.st/ 查最新域名后改 MAGNET_SEARCH_BASE）"
    )
