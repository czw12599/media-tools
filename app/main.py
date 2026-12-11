"""media-tools：磁力转存 + 115-STRM，FastAPI 入口。

接口：
  GET  /                    中文 Web 界面
  GET  /api/health          健康检查
  GET  /api/login/status    迅雷登录状态
  GET  /api/login/qr        登录二维码截图（PNG）
  POST /api/login/refresh   刷新登录二维码
  POST /api/search          搜索番号/关键词，返回结果列表供人工挑
  POST /api/transfer        一键转存 {input, folder_path, cleanup, cleanup_mb}
  GET  /api/history         最近转存记录（本地数据库）
"""

import re
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel

from . import config, db
from .resolver import (
    ResolverError,
    magnet_display_name,
    resolve_to_magnet,
    search_magnets,
)
from .strm115 import router as strm_router
from .xunlei import XunleiError, client


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    yield
    await client.close()


app = FastAPI(title="media-tools", lifespan=lifespan)
app.include_router(strm_router)

# media-tools v1.0.0：magnet-to-cloud + 115-strm-auto 融合首版
APP_VERSION = "1.0.1"


@app.get("/favicon.ico")
async def favicon() -> Response:
    svg = ("<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'>"
           "<rect width='64' height='64' rx='14' fill='#2563eb'/>"
           "<path d='M26 20l20 12-20 12z' fill='white'/></svg>")
    return Response(svg, media_type="image/svg+xml")


@app.get("/api/health")
async def health() -> dict:
    return {"ok": True, "version": APP_VERSION}


UPDATE_COMMAND = "docker pull ghcr.nju.edu.cn/czw12599/media-tools:latest"
_VERSION_URLS = [
    "https://ghfast.top/https://raw.githubusercontent.com/czw12599/"
    "media-tools/main/app/main.py",
    "https://raw.githubusercontent.com/czw12599/media-tools/main/app/main.py",
]


def _version_tuple(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v))


@app.get("/api/update-check")
async def update_check() -> dict:
    """检查 GitHub 上是否有新版；有则返回一键更新命令（在 NAS 终端执行）。"""
    errors = []
    async with httpx.AsyncClient(timeout=15, follow_redirects=True) as http:
        for url in _VERSION_URLS:
            try:
                resp = await http.get(url)
                resp.raise_for_status()
            except httpx.HTTPError as exc:
                errors.append(f"{type(exc).__name__}: {exc}".strip())
                continue
            m = re.search(r'APP_VERSION\s*=\s*"([\d.]+)"', resp.text)
            if not m:
                errors.append("未解析到版本号")
                continue
            latest = m.group(1)
            return {
                "ok": True,
                "current": APP_VERSION,
                "latest": latest,
                "has_update": _version_tuple(latest) > _version_tuple(APP_VERSION),
                "update_command": UPDATE_COMMAND,
            }
    return {"ok": False, "current": APP_VERSION,
            "message": "检查更新失败：" + "；".join(errors)}


@app.get("/api/login/status")
async def login_status() -> dict:
    try:
        return await client.login_status()
    except Exception as exc:  # 浏览器启动失败等
        return {"logged_in": False, "detail": f"检查失败：{exc}", "url": ""}


@app.get("/api/login/qr")
async def login_qr() -> Response:
    try:
        png = await client.login_qr_png()
    except Exception as exc:  # 浏览器启动失败、页面打不开等，返回明确错误
        return JSONResponse(
            status_code=502,
            content={"ok": False, "message": f"二维码获取失败：{exc}"},
        )
    return Response(
        content=png,
        media_type="image/png",
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/login/refresh")
async def login_refresh() -> dict:
    return await client.login_refresh()


@app.get("/api/folders")
async def folders(path: str = "") -> dict:
    """列出网盘某路径下的文件夹，path 用 / 分隔（如 /电影/2024）。"""
    segments = [s for s in path.split("/") if s.strip()]
    try:
        return await client.list_folders(segments)
    except XunleiError as exc:
        return {"ok": False, "stage": exc.step or "folders",
                "message": str(exc), "path": segments, "folders": []}
    except Exception as exc:
        return {"ok": False, "stage": "folders",
                "message": f"读取文件夹失败：{exc}", "path": segments,
                "folders": []}


class TransferIn(BaseModel):
    input: str
    folder: str | None = None
    folder_path: list[str] | None = None
    title: str | None = None  # 搜索结果的标题，磁力无 dn 时用作显示名
    cleanup: bool = True  # 转存后自动清理种子里的小文件
    cleanup_mb: int = 50  # 小于多少 MB 的文件会被清理
    rename: bool = True  # 把主文件改名为种子文件夹名


async def _run_cleanup(
    segments: list[str], name: str, enabled: bool, mb: int,
    rename: bool = True,
) -> str:
    """转存成功后跑自动清理与改名，返回附加说明（失败不影响转存）。"""
    if (not enabled and not rename) or not name:
        return ""
    try:
        res = await client.cleanup_small_files(
            segments, name,
            int(mb) * 1024 * 1024 if enabled and mb > 0 else 0,
            rename_main=rename)
    except XunleiError as exc:
        return f"；自动清理失败：{exc}"
    except Exception as exc:
        return f"；自动清理出错：{exc}"
    deleted = res.get("deleted") or []
    parts = []
    if deleted:
        parts.append(f"已自动清理 {len(deleted)} 个小文件："
                     + "、".join(deleted))
    if res.get("renamed"):
        parts.append(f"已改名：{res['renamed']}")
    if parts:
        return "；" + "；".join(parts)
    return f"；清理：{res.get('note') or '无'}"


class SearchIn(BaseModel):
    query: str


@app.post("/api/search")
async def search(body: SearchIn) -> dict:
    """搜索番号/关键词，返回结果列表供用户手动选择（不自动挑）。"""
    try:
        results = await search_magnets(body.query)
    except ResolverError as exc:
        return {"ok": False, "message": str(exc), "results": []}
    return {"ok": True, "results": results}


@app.post("/api/transfer")
async def transfer(body: TransferIn) -> dict:
    segments = list(body.folder_path) if body.folder_path else None
    if segments is None:
        single = (body.folder or config.TARGET_FOLDER or "").strip()
        segments = [single] if single else []
    folder = "/".join(segments)

    # 第一步：把输入解析成磁力链接
    try:
        magnet = await resolve_to_magnet(body.input)
    except ResolverError as exc:
        db.record_transfer(body.input, "", "", folder, False, "resolve", str(exc))
        return {"ok": False, "stage": "resolve", "message": str(exc)}

    name = magnet_display_name(magnet)

    # 第二步：在迅雷网盘里提交离线任务
    try:
        result = await client.add_offline_task(
            magnet, folder_path=segments)
    except XunleiError as exc:
        db.record_transfer(
            body.input, magnet, name, folder, False, exc.step or "xunlei", str(exc)
        )
        return {
            "ok": False,
            "stage": exc.step or "xunlei",
            "message": str(exc),
            "screenshot": exc.screenshot,
            "magnet": magnet,
        }
    note = await _run_cleanup(
        segments, name, body.cleanup, body.cleanup_mb, body.rename)
    message = str(result.get("message") or "") + note
    db.record_transfer(
        body.input,
        magnet,
        name,
        folder,
        bool(result.get("ok")),
        "",
        message,
    )
    return {
        **result,
        "message": message,
        "magnet": magnet,
        "name": name,
    }


@app.get("/api/history")
async def history(limit: int = 20) -> dict:
    return {"items": db.list_transfers(limit)}


@app.get("/", response_class=HTMLResponse)
async def index() -> str:
    return HTML_PAGE.replace("__APP_VERSION__", APP_VERSION)


HTML_PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>media-tools · 磁力转存</title>
<link rel="icon" type="image/svg+xml" href="/favicon.ico">
<style>
  :root{
    --blue:#2563eb; --blue2:#06b6d4; --ink:#0f172a; --muted:#64748b;
    --line:#e2e8f0; --bg:#eef2f7; --ok:#16a34a; --bad:#dc2626;
    --radius:18px; --shadow:0 10px 30px rgba(15,23,42,.08),0 2px 6px rgba(15,23,42,.05);
  }
  *{box-sizing:border-box}
  html{scrollbar-color:#cbd5e1 transparent}
  body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;color:var(--ink);
    background:
      radial-gradient(900px 420px at 85% -80px,rgba(6,182,212,.20),transparent 60%),
      radial-gradient(800px 400px at -10% 0,rgba(37,99,235,.16),transparent 55%),
      var(--bg);
    min-height:100vh}
  .wrap{max-width:860px;margin:0 auto;padding:28px 16px 56px}
  /* ---------- Hero ---------- */
  .hero{position:relative;overflow:hidden;border-radius:24px;padding:28px 26px 24px;color:#fff;
    background:linear-gradient(120deg,#1d4ed8 0%,#2563eb 45%,#0891b2 100%);box-shadow:0 18px 40px rgba(37,99,235,.28);margin-bottom:18px}
  .hero::after{content:"";position:absolute;right:-70px;top:-70px;width:230px;height:230px;border-radius:50%;background:rgba(255,255,255,.12)}
  .hero::before{content:"";position:absolute;right:70px;bottom:-110px;width:190px;height:190px;border-radius:50%;background:rgba(255,255,255,.08)}
  .hero-top{display:flex;align-items:center;gap:16px;position:relative;z-index:1}
  .logo{width:58px;height:58px;flex:0 0 58px;border-radius:16px;background:rgba(255,255,255,.18);border:1px solid rgba(255,255,255,.35);
    display:flex;align-items:center;justify-content:center;font-size:30px;backdrop-filter:blur(4px)}
  h1{font-size:25px;line-height:1.25;margin:0;font-weight:800;letter-spacing:.5px}
  .ver{font-size:12px;font-weight:700;color:#0f172a;background:#fde68a;border-radius:999px;padding:3px 10px;vertical-align:middle;margin-left:8px;white-space:nowrap}
  .sub{color:rgba(255,255,255,.88);font-size:14px;margin-top:5px;line-height:1.6}
  .hero-tags{display:flex;flex-wrap:wrap;gap:8px;margin-top:16px;position:relative;z-index:1}
  .hero-tags span{font-size:12.5px;padding:5px 11px;border-radius:999px;background:rgba(255,255,255,.16);border:1px solid rgba(255,255,255,.28)}
  /* ---------- Cards ---------- */
  .card{background:#fff;border:1px solid rgba(226,232,240,.9);border-radius:var(--radius);padding:20px 20px 18px;margin-bottom:16px;box-shadow:var(--shadow)}
  .card-head{display:flex;align-items:center;gap:10px;margin-bottom:14px}
  .card-head .ic{width:34px;height:34px;border-radius:10px;display:flex;align-items:center;justify-content:center;font-size:17px;background:#eff6ff}
  .card-head h2{font-size:16.5px;margin:0;font-weight:700}
  .card-head .desc{margin-left:auto;font-size:12.5px;color:var(--muted)}
  label{display:block;font-size:13.5px;font-weight:600;color:#334155;margin:14px 0 7px}
  label:first-of-type{margin-top:0}
  /* ---------- Controls ---------- */
  input[type="text"]{width:100%;padding:12px 14px;font-size:15px;border:1.5px solid #cbd5e1;border-radius:12px;outline:none;background:#f8fafc;transition:.15s}
  input[type="text"]:focus{border-color:var(--blue);background:#fff;box-shadow:0 0 0 4px rgba(37,99,235,.14)}
  input[type="number"]{padding:5px 8px;border:1.5px solid #cbd5e1;border-radius:8px;outline:none;background:#fff;font-size:14px}
  input[type="checkbox"]{width:17px;height:17px;accent-color:var(--blue);vertical-align:-3px;cursor:pointer}
  button{background:linear-gradient(120deg,var(--blue),#0284c7);color:#fff;border:0;border-radius:11px;padding:11px 22px;font-size:15px;font-weight:600;cursor:pointer;box-shadow:0 6px 16px rgba(37,99,235,.25);transition:.15s;white-space:nowrap}
  button:hover:not(:disabled){transform:translateY(-1px);box-shadow:0 9px 20px rgba(37,99,235,.32)}
  button:active:not(:disabled){transform:translateY(0)}
  button:disabled{background:#94a3b8;box-shadow:none;cursor:wait}
  button.ghost{background:#eef2f7;color:#1e3a5f;box-shadow:none;border:1px solid #dbe4ee;font-weight:500;padding:9px 16px;font-size:14px}
  button.ghost:hover:not(:disabled){background:#e2e8f0;box-shadow:none}
  .btn-row{display:flex;flex-wrap:wrap;gap:9px;align-items:center;margin-top:12px}
  /* ---------- Login ---------- */
  .status-line{display:flex;align-items:center;gap:9px;background:#f8fafc;border:1px solid var(--line);border-radius:12px;padding:11px 14px;font-size:14.5px}
  .dot{display:inline-block;width:10px;height:10px;border-radius:50%;background:var(--bad);flex:0 0 10px;box-shadow:0 0 0 4px rgba(220,38,38,.12)}
  .dot.on{background:var(--ok);box-shadow:0 0 0 4px rgba(22,163,74,.14)}
  #qrBox{display:none;margin-top:14px;text-align:center;background:#f8fafc;border:1px dashed #cbd5e1;border-radius:14px;padding:16px 12px}
  #qrBox img{max-width:300px;width:100%;border:1px solid var(--line);border-radius:12px;background:#fff}
  /* ---------- Search / results ---------- */
  .search-row{display:flex;gap:10px;align-items:stretch}
  .search-row input{flex:1}
  #resultList{border:1px solid var(--line);border-radius:12px;max-height:340px;overflow:auto;background:#fff}
  #resultList::-webkit-scrollbar,#folderList::-webkit-scrollbar,#log::-webkit-scrollbar,#history::-webkit-scrollbar{width:8px;height:8px}
  #resultList::-webkit-scrollbar-thumb,#folderList::-webkit-scrollbar-thumb,#log::-webkit-scrollbar-thumb,#history::-webkit-scrollbar-thumb{background:#cbd5e1;border-radius:99px}
  .rrow{display:flex;gap:10px;align-items:flex-start;padding:11px 13px;border-bottom:1px solid #f1f5f9;cursor:pointer;font-size:14px;transition:.12s}
  .rrow:last-child{border-bottom:0}
  .rrow:hover{background:#f2f7ff}
  .rrow:has(.resck:checked){background:#eff6ff}
  .rrow .rtitle{line-height:1.5;word-break:break-all}
  .rrow .rmeta{color:var(--muted);font-size:12.5px;margin-top:3px}
  .rrow input{margin-top:3px}
  /* ---------- Folders ---------- */
  #crumbs{font-size:14px;margin:4px 0 9px;color:var(--muted);line-height:1.7}
  #crumbs a{color:var(--blue);cursor:pointer;font-weight:600;text-decoration:none}
  #crumbs a:hover{text-decoration:underline}
  #folderList{border:1px solid var(--line);border-radius:12px;max-height:228px;overflow:auto;background:#fbfdff}
  .frow{display:flex;align-items:center;gap:6px;padding:10px 13px;font-size:15px;cursor:pointer;border-bottom:1px solid #f1f5f9;transition:.12s}
  .frow:last-child{border-bottom:0}
  .frow:hover{background:#eff6ff}
  .target-line{display:inline-flex;align-items:center;gap:6px;background:#ecfdf5;color:#047857;border:1px solid #a7f3d0;font-size:13px;font-weight:600;border-radius:999px;padding:5px 12px}
  /* ---------- Cleanup / hints / log / history ---------- */
  .cleanup{display:flex;flex-wrap:wrap;align-items:center;gap:5px;background:#fffbeb;border:1px solid #fde68a;border-radius:12px;padding:11px 13px;margin-top:16px;font-size:13.5px;color:#78350f;line-height:1.7}
  .cleanup label{display:inline;margin:0;font-weight:500;color:#78350f;font-size:13.5px}
  .hint{color:#94a3b8;font-size:12.5px;margin-top:9px;line-height:1.6}
  #log{background:#0b1220;color:#cbd5e1;border-radius:12px;padding:13px 14px;font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:12.8px;line-height:1.75;height:150px;overflow-y:auto;white-space:pre-wrap;word-break:break-all;border:1px solid #1e293b}
  #history{height:150px;overflow-y:auto;border:1px solid var(--line);border-radius:12px;padding:4px 12px;background:#fbfdff}
  .hrow{display:flex;gap:8px;align-items:flex-start;padding:9px 2px;border-bottom:1px solid #f1f5f9;font-size:13.5px;line-height:1.6}
  .hrow:last-child{border-bottom:0}
  .hrow .st{flex:0 0 auto}
  .hrow .tm{color:#94a3b8;font-size:12.5px;white-space:nowrap}
  .footer{text-align:center;color:#94a3b8;font-size:12.5px;margin-top:6px;line-height:1.7}
  @media (max-width:560px){
    .wrap{padding:16px 10px 40px}
    .hero{padding:22px 18px 18px;border-radius:20px}
    h1{font-size:21px}
    .logo{width:48px;height:48px;flex-basis:48px;font-size:25px}
    .card{padding:16px 14px}
    .card-head .desc{display:none}
    .search-row button{padding:11px 16px}
    .hero-top{align-items:flex-start}
    .ver{display:inline-block;margin:6px 0 0}
    .cleanup input[type="number"]{width:64px}
  }
</style>
</head>
<body>
<div class="wrap">

  <div class="hero">
    <div class="hero-top">
      <div class="logo">🧲</div>
      <div>
        <h1>media-tools<span class="ver">v__APP_VERSION__</span></h1>
        <div class="sub">磁力转存到迅雷网盘 · 115 目录树生成 STRM</div>
      </div>
    </div>
    <div class="hero-tags"><span>🔍 磁力搜索</span><span>☁️ 迅雷网盘</span><span>🗂️ 多选批量转存</span><span>🧹 小文件自动清理</span><button class="ghost" id="btnUpdate" type="button">⬆️ 检查更新</button><span id="updateInfo"></span></div>
  </div>

  <nav style="display:flex;gap:10px;margin-bottom:16px">
    <a href="/" style="flex:1;text-align:center;padding:12px;border-radius:12px;background:linear-gradient(135deg,#2563eb,#0284c7);color:#fff;text-decoration:none;font-weight:600">🧲 磁力转存</a>
    <a href="/strm" style="flex:1;text-align:center;padding:12px;border-radius:12px;background:#fff;color:#334155;text-decoration:none;font-weight:600;border:1px solid #e2e8f0">🎬 115-STRM</a>
  </nav>

  <div class="card">
    <div class="card-head"><div class="ic">👤</div><h2>迅雷账号</h2><span class="desc">扫码登录一次，长期有效</span></div>
    <div class="status-line"><span class="dot" id="loginDot"></span><span id="loginText">正在检查登录状态…</span></div>
    <div class="btn-row">
      <button class="ghost" id="btnLogin">📱 登录迅雷（扫码）</button>
      <button class="ghost" id="btnStatus">刷新状态</button>
    </div>
    <div id="qrBox">
      <p class="hint" style="margin-top:0">用迅雷 App 扫一扫下面的二维码登录（首次出图较慢，约 40 秒自动刷新一次）</p>
      <p class="hint" id="qrMsg" style="color:#dc2626"></p>
      <img id="qrImg" alt="登录二维码">
      <div class="btn-row" style="justify-content:center">
        <button class="ghost" id="btnQrRefresh">刷新二维码</button>
      </div>
    </div>
  </div>

  <div class="card">
    <div class="card-head"><div class="ic">🚀</div><h2>一键转存</h2><span class="desc">搜索 → 勾选 → 转存</span></div>
    <label for="inp">搜索番号 / 关键词（也可直接粘贴磁力链接）</label>
    <div class="search-row">
      <input type="text" id="inp" placeholder="例如：ABC-123，或 magnet:?xt=urn:btih:…">
      <button id="btnGo" type="button">🔍 搜索</button>
    </div>

    <div id="searchBox" style="display:none;margin-top:16px">
      <label>搜索结果（勾选要转存的，可多选）</label>
      <div id="resultList"></div>
      <div class="btn-row">
        <button class="ghost" id="btnSelAllRes" type="button">全选</button>
        <button class="ghost" id="btnSelNoneRes" type="button">全不选</button>
        <button id="btnBatch" type="button">☁️ 转存所选</button><span class="hint" id="batchInfo" style="margin-top:0"></span>
        <span class="hint" id="resInfo" style="margin-top:0"></span>
      </div>
    </div>

    <label>目标文件夹（点文件夹进入，转存就存到当前打开的这一层）</label>
    <div id="crumbs"></div>
    <div id="folderList"><div class="hint" style="padding:10px 12px;margin-top:0">登录后点「加载文件夹」读取网盘目录</div></div>
    <div class="btn-row">
      <button class="ghost" id="btnFolders" type="button">📂 加载文件夹</button>
      <span class="target-line" id="folderTarget"></span>
    </div>

    <div class="cleanup">
      <label><input type="checkbox" id="ckCleanup" checked> 转存后自动清理小文件：删掉种子文件夹里小于</label>
      <input type="number" id="inpCleanupMb" value="50" min="1" max="10240" style="width:72px">
      <span>MB 的文件（只清这次新建的种子文件夹，不动其他文件）</span>
      <label><input type="checkbox" id="ckRename" checked> 主文件改名为文件夹名</label>
    </div>
  </div>

  <div class="card">
    <div class="card-head"><div class="ic">📋</div><h2>任务日志</h2><span class="desc">实时滚动，最新在最下面</span></div>
    <div id="log">（暂无任务）</div>
  </div>

  <div class="card">
    <div class="card-head"><div class="ic">🕘</div><h2>转存记录</h2><span class="desc">最近 20 条</span></div>
    <div id="history" class="hint" style="margin-top:0">加载中…</div>
    <div class="btn-row">
      <button class="ghost" id="btnHistory">刷新记录</button>
    </div>
    <p class="hint">记录保存在本地数据库 data/db/transfers.db，容器重建也不会丢。</p>
  </div>

  <div class="footer">media-tools · <a href="https://github.com/czw12599/media-tools" target="_blank" rel="noopener">github.com/czw12599/media-tools</a></div>
</div>

<script>
const $ = (id) => document.getElementById(id);
let qrTimer = null, statusTimer = null;

function log(msg) {
  const el = $("log");
  const line = "[" + new Date().toLocaleTimeString() + "] " + msg;
  el.textContent = (el.textContent === "（暂无任务）") ? line : el.textContent + "\\n" + line;
  el.scrollTop = el.scrollHeight;
}

async function checkUpdate() {
  const info = $("updateInfo");
  info.textContent = "正在检查 …";
  log("正在检查更新 …");
  try {
    const r = await fetch("/api/update-check");
    const j = await r.json();
    if (!j.ok) {
      info.textContent = "检查失败，见日志";
      log("✗ " + (j.message || "检查更新失败"));
      return;
    }
    if (!j.has_update) {
      info.textContent = "已是最新版 v" + j.current;
      log("✓ 已是最新版 v" + j.current);
      return;
    }
    info.textContent = "发现新版 v" + j.latest + "（当前 v" + j.current + "），更新命令已复制";
    log("⬆️ 发现新版 v" + j.latest + "（当前 v" + j.current + "）");
    log("在 NAS 终端执行这一行即可一键更新（登录数据不丢）：");
    log(j.update_command);
    try {
      await navigator.clipboard.writeText(j.update_command);
      log("更新命令已复制到剪贴板，去 NAS 终端粘贴执行即可。");
    } catch (e) { /* 剪贴板不可用时日志里已有命令 */ }
  } catch (e) {
    info.textContent = "检查失败，见日志";
    log("✗ 检查更新失败：" + e);
  }
}

async function checkStatus() {
  try {
    const r = await fetch("/api/login/status");
    const j = await r.json();
    $("loginDot").className = "dot" + (j.logged_in ? " on" : "");
    $("loginText").textContent = j.logged_in ? "已登录迅雷网盘 ✅" : ("未登录：" + (j.detail || ""));
    if (j.logged_in) {
      stopQr();
      if (!foldersLoaded) loadFolders();
    }
    return j.logged_in;
  } catch (e) {
    $("loginText").textContent = "状态检查失败：" + e;
    return false;
  }
}

let qrObjectUrl = null;
let qrLoading = false;
async function loadQr() {
  if (qrLoading) return;
  qrLoading = true;
  try {
    const r = await fetch("/api/login/qr?t=" + Date.now());
    if (!r.ok) {
      let msg = "HTTP " + r.status;
      try { const j = await r.json(); if (j.message) msg = j.message; } catch (e) {}
      $("qrMsg").textContent = msg + "（可把这行发给我排查）";
      return;
    }
    const blob = await r.blob();
    if (qrObjectUrl) URL.revokeObjectURL(qrObjectUrl);
    qrObjectUrl = URL.createObjectURL(blob);
    $("qrImg").src = qrObjectUrl;
    $("qrMsg").textContent = "";
  } catch (e) {
    $("qrMsg").textContent = "二维码请求失败：" + e;
  } finally {
    qrLoading = false;
  }
}

function startQr() {
  $("qrBox").style.display = "block";
  loadQr();
  stopQrTimers();
  qrTimer = setInterval(loadQr, 40000);
  statusTimer = setInterval(checkStatus, 5000);
}
function stopQrTimers() {
  if (qrTimer) clearInterval(qrTimer);
  if (statusTimer) clearInterval(statusTimer);
  qrTimer = statusTimer = null;
}
function stopQr() {
  stopQrTimers();
  $("qrBox").style.display = "none";
}

$("btnUpdate").onclick = checkUpdate;
$("btnLogin").onclick = startQr;
$("btnStatus").onclick = checkStatus;
$("btnQrRefresh").onclick = async () => {
  await fetch("/api/login/refresh", { method: "POST" });
  loadQr();
};

let curPath = [];
let targetPath = [];
let foldersLoaded = false;

function pathText(p) { return p.length ? p.join(" / ") : "根目录"; }

function renderCrumbs() {
  const box = $("crumbs");
  let html = '<a data-i="-1">🏠 根目录</a>';
  curPath.forEach((seg, i) => {
    html += ' / <a data-i="' + i + '">' + esc(seg) + '</a>';
  });
  box.innerHTML = html;
  box.querySelectorAll("a").forEach((a) => {
    a.onclick = () => {
      const i = parseInt(a.getAttribute("data-i"), 10);
      curPath = (i < 0) ? [] : curPath.slice(0, i + 1);
      targetPath = curPath.slice();
      loadFolders();
    };
  });
  $("folderTarget").textContent = "📌 将保存到：" + pathText(targetPath);
}

async function loadFolders() {
  renderCrumbs();
  const box = $("folderList");
  box.innerHTML = '<div class="hint" style="padding:10px 12px;margin-top:0">正在读取文件夹…</div>';
  try {
    const r = await fetch("/api/folders?path=" + encodeURIComponent("/" + curPath.join("/")));
    const j = await r.json();
    if (!j.ok) {
      box.innerHTML = '<div class="hint" style="padding:10px 12px;margin-top:0;color:#dc2626">' + esc(j.message || "读取失败") + '</div>';
      return;
    }
    foldersLoaded = true;
    if (!j.folders || !j.folders.length) {
      box.innerHTML = '<div class="hint" style="padding:10px 12px;margin-top:0">（这里没有子文件夹，转存将保存到当前文件夹）</div>';
      return;
    }
    box.innerHTML = "";
    j.folders.forEach((f) => {
      const row = document.createElement("div");
      row.className = "frow";
      row.innerHTML = "📁 " + esc(f.name);
      row.onclick = () => {
        curPath = curPath.concat([f.name]);
        targetPath = curPath.slice();
        loadFolders();
      };
      box.appendChild(row);
    });
  } catch (e) {
    box.innerHTML = '<div class="hint" style="padding:10px 12px;margin-top:0;color:#dc2626">读取文件夹失败：' + esc(String(e)) + '</div>';
  }
}
$("btnFolders").onclick = loadFolders;

let lastResults = [];

function renderResInfo() {
  const n = document.querySelectorAll(".resck:checked").length;
  $("resInfo").textContent = n ? ("已勾选 " + n + " 条") : "";
}

function showResults(results) {
  lastResults = results;
  const box = $("resultList");
  box.innerHTML = "";
  results.forEach((it, i) => {
    const row = document.createElement("div");
    row.className = "rrow";
    const cb = document.createElement("input");
    cb.type = "checkbox"; cb.className = "resck"; cb.value = i;
    cb.onclick = (e) => { e.stopPropagation(); renderResInfo(); };
    const span = document.createElement("span");
    const meta = [it.size, it.date].filter(Boolean).join(" · ");
    span.innerHTML = '<div class="rtitle">' + esc(it.title) + "</div>" +
      (meta ? '<div class="rmeta">💾 ' + esc(meta) + "</div>" : "");
    row.onclick = () => { cb.checked = !cb.checked; renderResInfo(); };
    row.appendChild(cb); row.appendChild(span);
    box.appendChild(row);
  });
  $("searchBox").style.display = "block";
  renderResInfo();
}

$("btnSelAllRes").onclick = () => {
  document.querySelectorAll(".resck").forEach((b) => { b.checked = true; });
  renderResInfo();
};
$("btnSelNoneRes").onclick = () => {
  document.querySelectorAll(".resck").forEach((b) => { b.checked = false; });
  renderResInfo();
};

async function transferOne(input, title) {
  log("开始转存：" + (title || input) + "（目标文件夹：" + pathText(targetPath) + "）…");
  try {
    const r = await fetch("/api/transfer", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ input: input, title: title || "", folder_path: targetPath,
        cleanup: $("ckCleanup").checked,
        cleanup_mb: parseInt($("inpCleanupMb").value, 10) || 50,
        rename: $("ckRename").checked })
    });
    const j = await r.json();
    if (j.magnet) log("磁力链接：" + j.magnet);
    if (j.ok) {
      log("✔ 转存成功：" + (j.message || "") + "，保存到「" + (j.folder || "根目录") + "」");
      return true;
    }
    log("✘ 转存失败（阶段：" + (j.stage || "?") + "）：" + (j.message || "未知错误"));
    if (j.screenshot) log("调试截图：" + j.screenshot);
    return false;
  } catch (e) {
    log("✘ 请求失败：" + e);
    return false;
  } finally {
    loadHistory();
  }
}

async function startPrepare(input, title) {
  $("btnGo").disabled = true;
  try {
    if (await transferOne(input, title)) $("inp").value = "";
  } finally { $("btnGo").disabled = false; }
}

$("btnBatch").onclick = async () => {
  const picked = [...document.querySelectorAll(".resck:checked")]
    .map((b) => lastResults[parseInt(b.value, 10)]).filter(Boolean);
  if (!picked.length) { log("请先在搜索结果里勾选要转存的条目"); return; }
  $("btnBatch").disabled = true;
  $("btnGo").disabled = true;
  log("开始批量转存，共 " + picked.length + " 条（一条一条来，急不得）…");
  let okCount = 0;
  for (let i = 0; i < picked.length; i++) {
    log("—— 第 " + (i + 1) + " / " + picked.length + " 条 ——");
    if (await transferOne(picked[i].detail_url, picked[i].title)) okCount++;
    $("batchInfo").textContent = "已转存 " + okCount + " / " + picked.length + " 条";
  }
  log("批量转存完成：成功 " + okCount + " / " + picked.length + " 条");
  $("batchInfo").textContent = "已转存 " + okCount + " / " + picked.length + " 条";
  if (okCount === picked.length) {
    // 全部成功：清掉搜索结果和关键词，准备下一次搜索
    $("searchBox").style.display = "none";
    $("resultList").innerHTML = "";
    lastResults = [];
    $("inp").value = "";
    renderResInfo();
  }
  $("btnBatch").disabled = false;
  $("btnGo").disabled = false;
};

$("btnGo").onclick = async () => {
  const input = $("inp").value.trim();
  if (!input) { log("请先输入番号、关键词或磁力链接"); return; }
  if (input.toLowerCase().startsWith("magnet:?")) {
    startPrepare(input, "");
    return;
  }
  $("btnGo").disabled = true;
  $("searchBox").style.display = "none";
  log("正在搜索：" + input + " …");
  try {
    const r = await fetch("/api/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query: input })
    });
    const j = await r.json();
    if (!j.ok) {
      log("✘ 搜索失败：" + (j.message || "未知错误"));
    } else {
      log("搜到 " + j.results.length + " 条结果，勾选要转存的，再点「转存所选」（会存到当前选定的目标文件夹）");
      showResults(j.results);
    }
  } catch (e) {
    log("✘ 搜索请求失败：" + e);
  } finally {
    $("btnGo").disabled = false;
  }
};

function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

async function loadHistory() {
  try {
    const r = await fetch("/api/history");
    const j = await r.json();
    const box = $("history");
    if (!j.items || !j.items.length) { box.textContent = "暂无记录"; return; }
    box.className = "";
    box.innerHTML = j.items.map((it) =>
      '<div class="hrow"><span class="st">' + (it.ok ? "✅" : "❌") + '</span>' +
      '<span class="tm">' + esc(it.created_at) + '</span>' +
      "<span>" + esc(it.name || it.input) + " → 「" + esc(it.folder || "根目录") + "」" +
      (it.message ? "：" + esc(it.message) : "") + "</span></div>"
    ).join("");
  } catch (e) {
    $("history").textContent = "记录加载失败：" + e;
  }
}
$("btnHistory").onclick = loadHistory;

renderCrumbs();
checkStatus();
loadHistory();
</script>
</body>
</html>
"""
