"""115-STRM 模块：选目录树生成 STRM（源自 115-strm-auto）。"""

import json
import os
import re
import time
import urllib.parse
import urllib.request

from fastapi import APIRouter
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

ALIST_URL = os.getenv("ALIST_URL", "http://192.168.110.200:5244").rstrip("/")
ALIST_MOUNT = "/" + os.getenv("ALIST_MOUNT", "/115").strip("/")
ALIST_TOKEN = os.getenv("ALIST_TOKEN", "").strip()
STRM_DIR = os.getenv("STRM_DIR", "/strm")
INTERVAL_MIN = int(os.getenv("INTERVAL_MIN", "0"))  # 0=不定时，面板手动生成
EXCLUDE_LEVELS = int(os.getenv("EXCLUDE_LEVELS", "1"))
DELETE_ABSENT = os.getenv("DELETE_ABSENT", "1") not in ("0", "false", "no")
MEDIA_EXTENSIONS = {
    e.strip().lower().lstrip(".")
    for e in os.getenv(
        "MEDIA_EXTENSIONS",
        "mp4,mkv,avi,mov,wmv,flv,webm,mpg,mpeg,vob,iso,ts,m2ts,"
        "mp3,flac,wav,aac,ogg,wma,m4a,ape",
    ).split(",")
    if e.strip()
}

_last_tree_key = ""
_state = {"last_sync": "", "last_result": "尚未同步", "tree": "", "running": False}


def log(msg: str) -> None:
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def http_json(url: str, payload: dict) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json",
                 **({"Authorization": ALIST_TOKEN} if ALIST_TOKEN else {})},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def http_get(url: str) -> bytes:
    req = urllib.request.Request(
        url,
        headers={"Authorization": ALIST_TOKEN} if ALIST_TOKEN else {},
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read()


def list_dir(path: str) -> list[dict]:
    data = http_json(f"{ALIST_URL}/api/fs/list",
                     {"path": path, "refresh": True})
    if data.get("code") != 200:
        raise RuntimeError(f"AList 列目录失败（{path}）：{data.get('message')}")
    return (data.get("data") or {}).get("content") or []


def find_tree_candidates() -> list[str]:
    """根目录+二级文件夹里全部目录树相对路径，最新在前。"""
    """在挂载根目录及其二级文件夹里找最新的一份 *_目录树.txt，返回相对路径。"""
    candidates: list[tuple[str, dict]] = []

    def collect(prefix: str, items: list[dict]) -> None:
        for it in items:
            name = str(it.get("name", ""))
            if not it.get("is_dir") and name.endswith("目录树.txt"):
                candidates.append((f"{prefix}/{name}" if prefix else name, it))

    root_items = list_dir(ALIST_MOUNT)
    collect("", root_items)
    for it in root_items:
        if it.get("is_dir"):
            sub = str(it.get("name", ""))
            try:
                collect(sub, list_dir(f"{ALIST_MOUNT}/{sub}"))
            except Exception as exc:
                log(f"列二级文件夹 {sub} 失败，跳过：{exc}")
    if not candidates:
        return []

    def sort_key(pair: tuple[str, dict]) -> tuple:
        _rel, it = pair
        digits = re.findall(r"\d{8,}", str(it.get("name", "")))
        return (digits[-1] if digits else "", str(it.get("modified", "")))

    candidates.sort(key=sort_key, reverse=True)
    return [rel for rel, _it in candidates]


def find_latest_tree() -> str | None:
    found = find_tree_candidates()
    return found[0] if found else None


def parse_tree(text: str) -> list[str]:
    """解析 115 目录树，返回全部条目的相对路径列表。"""
    paths: list[str] = []
    stack: list[str] = []
    for raw in text.splitlines():
        line = raw.lstrip("\ufeff").strip()
        if not line:
            continue
        depth = line.count("|")
        name = line.split("|-")[-1].strip()
        if not name:
            continue
        while len(stack) > depth:
            stack.pop()
        if len(stack) == depth and stack:
            stack.pop()
        stack.append(name)
        paths.append("/".join(stack))
    return paths


def sync_once(tree_name: str | None = None) -> None:
    global _last_tree_key
    tree_name = tree_name or find_latest_tree()
    if not tree_name:
        log(f"{ALIST_MOUNT} 根目录及二级文件夹里没找到 *_目录树.txt，先在 115 里生成一份")
        return
    url = (f"{ALIST_URL}/d" + urllib.parse.quote(ALIST_MOUNT) + "/"
           + urllib.parse.quote(tree_name))  # 中文路径必须编码
    raw = http_get(url)
    key = f"{tree_name}:{len(raw)}"
    if key == _last_tree_key:
        log(f"目录树没变化（{tree_name}），跳过")
        return
    text = None
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff") or b"\x00" in raw[:200]:
        text = raw.decode("utf-16", "replace")
    for enc in (() if text else ("utf-8-sig", "gb18030", "utf-8")):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw.decode("utf-8", "replace")
    paths = parse_tree(text)
    generated: set[str] = set()
    count = 0
    for path in paths:
        parts = path.split("/")
        if len(parts) <= EXCLUDE_LEVELS:
            continue
        rel = "/".join(parts[EXCLUDE_LEVELS:])
        ext = rel.rsplit(".", 1)[-1].lower() if "." in rel else ""
        if ext not in MEDIA_EXTENSIONS:
            continue
        strm_path = os.path.join(STRM_DIR, rel + ".strm")
        os.makedirs(os.path.dirname(strm_path), exist_ok=True)
        content = (f"{ALIST_URL}/d" + urllib.parse.quote(ALIST_MOUNT)
                   + "/" + urllib.parse.quote(rel))
        old = ""
        if os.path.exists(strm_path):
            with open(strm_path, encoding="utf-8") as f:
                old = f.read()
        if old != content:
            with open(strm_path, "w", encoding="utf-8") as f:
                f.write(content)
            count += 1
        generated.add(os.path.abspath(strm_path))
    deleted = 0
    if DELETE_ABSENT and os.path.isdir(STRM_DIR):
        for root, _dirs, files in os.walk(STRM_DIR, topdown=False):
            for fn in files:
                if fn.endswith(".strm"):
                    full = os.path.abspath(os.path.join(root, fn))
                    if full not in generated:
                        os.remove(full)
                        deleted += 1
            if root != STRM_DIR and not os.listdir(root):
                os.rmdir(root)
    _last_tree_key = key
    msg = (f"已同步 {tree_name}：解析 {len(paths)} 条，"
           f"共 {len(generated)} 个 STRM，"
           f"新建/更新 {count}，删除 {deleted}")
    _state.update(last_sync=time.strftime("%Y-%m-%d %H:%M:%S"),
                  last_result=msg, tree=tree_name)
    log(msg)



router = APIRouter()


class SyncBody(BaseModel):
    tree: str = ""


@router.get("/api/strm/status")
def strm_status() -> dict:
    return {"alist": ALIST_URL, "mount": ALIST_MOUNT, **_state}


@router.get("/api/strm/trees")
def strm_trees() -> dict:
    try:
        return {"trees": find_tree_candidates()}
    except Exception as exc:
        return {"trees": [], "message": f"读取失败：{exc}"}


@router.post("/api/strm/sync")
def strm_sync(body: SyncBody) -> dict:
    global _last_tree_key
    if _state["running"]:
        return {"ok": False, "message": "正在同步中，请稍等"}
    _state["running"] = True
    try:
        _last_tree_key = ""
        sync_once(body.tree or None)
        return {"ok": True, "message": _state["last_result"]}
    except Exception as exc:
        _state["last_result"] = f"同步失败：{exc}"
        return {"ok": False, "message": _state["last_result"]}
    finally:
        _state["running"] = False


STRM_PAGE = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>media-tools · 115-STRM</title>
<link rel="icon" type="image/svg+xml" href="/favicon.ico">
<style>
:root{--blue:#2563eb;--ink:#0f172a;--muted:#64748b;--line:#e2e8f0;--bg:#eef2f7;
--radius:18px;--shadow:0 10px 30px rgba(15,23,42,.08),0 2px 6px rgba(15,23,42,.05)}
*{box-sizing:border-box}
body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;color:var(--ink);
background:radial-gradient(900px 420px at 85% -80px,rgba(6,182,212,.20),transparent 60%),
radial-gradient(800px 400px at -10% 0,rgba(37,99,235,.16),transparent 55%),var(--bg);min-height:100vh}
.wrap{max-width:860px;margin:0 auto;padding:28px 16px 56px}
.hero{position:relative;overflow:hidden;border-radius:24px;padding:28px 26px 24px;color:#fff;
background:linear-gradient(120deg,#1d4ed8 0%,#2563eb 45%,#0891b2 100%);
box-shadow:0 18px 40px rgba(37,99,235,.28);margin-bottom:18px}
.hero::after{content:"";position:absolute;right:-70px;top:-70px;width:230px;height:230px;border-radius:50%;background:rgba(255,255,255,.12)}
.hero-top{display:flex;align-items:center;gap:16px;position:relative;z-index:1}
.logo{width:58px;height:58px;flex:0 0 58px;border-radius:16px;background:rgba(255,255,255,.18);
border:1px solid rgba(255,255,255,.35);display:flex;align-items:center;justify-content:center;font-size:30px}
h1{font-size:25px;line-height:1.25;margin:0;font-weight:800;letter-spacing:.5px}
.ver{font-size:12px;font-weight:700;color:#0f172a;background:#fde68a;border-radius:999px;
padding:3px 10px;vertical-align:middle;margin-left:8px;white-space:nowrap}
.sub{color:rgba(255,255,255,.88);font-size:14px;margin-top:5px;line-height:1.6}
.tabs{display:flex;gap:10px;margin-bottom:16px}
.tabs a{flex:1;text-align:center;padding:12px;border-radius:12px;text-decoration:none;font-weight:600}
.tabs .on{background:linear-gradient(135deg,#2563eb,#0284c7);color:#fff;box-shadow:0 6px 16px rgba(37,99,235,.25)}
.tabs .off{background:#fff;color:#334155;border:1px solid #e2e8f0}
.card{background:#fff;border:1px solid rgba(226,232,240,.9);border-radius:var(--radius);
padding:20px 20px 18px;margin-bottom:16px;box-shadow:var(--shadow)}
.card-head{display:flex;align-items:center;gap:10px;margin-bottom:14px}
.card-head .ic{width:34px;height:34px;border-radius:10px;display:flex;align-items:center;
justify-content:center;font-size:17px;background:#eff6ff}
.card-head h2{font-size:16.5px;margin:0;font-weight:700}
.card-head .desc{margin-left:auto;font-size:12.5px;color:var(--muted)}
.row{display:flex;justify-content:space-between;gap:16px;padding:10px 2px;
border-bottom:1px solid #f1f5f9;font-size:14.5px}
.row span{color:var(--muted);flex:none}
.row b{font-weight:500;text-align:right;word-break:break-all}
label{display:block;font-size:13.5px;font-weight:600;color:#334155;margin:16px 0 7px}
select{width:100%;padding:12px 14px;font-size:15px;border:1.5px solid #cbd5e1;border-radius:12px;
outline:none;background:#f8fafc}
select:focus{border-color:var(--blue);background:#fff;box-shadow:0 0 0 4px rgba(37,99,235,.14)}
button{background:linear-gradient(120deg,var(--blue),#0284c7);color:#fff;border:0;border-radius:11px;
padding:12px 22px;font-size:15px;font-weight:600;cursor:pointer;width:100%;margin-top:14px;
box-shadow:0 6px 16px rgba(37,99,235,.25);transition:.15s}
button:hover:not(:disabled){transform:translateY(-1px)}
button:disabled{background:#94a3b8;box-shadow:none;cursor:wait}
#msg{margin-top:14px;font-size:14px;color:#2563eb;min-height:20px;line-height:1.6}
.footer{text-align:center;color:#94a3b8;font-size:12.5px;margin-top:6px;line-height:1.7}
.footer a{color:#2563eb;text-decoration:none}
@media (max-width:560px){.wrap{padding:16px 10px 40px}.hero{padding:22px 18px 18px;border-radius:20px}
h1{font-size:21px}.logo{width:48px;height:48px;flex-basis:48px;font-size:25px}.card{padding:16px 14px}}
</style></head><body>
<div class="wrap">
<div class="hero"><div class="hero-top">
<div class="logo">🎬</div>
<div><h1>media-tools<span class="ver">v__APP_VERSION__</span></h1>
<div class="sub">磁力转存到迅雷网盘 · 115 目录树生成 STRM</div></div>
</div></div>
<nav class="tabs">
<a class="off" href="/">🧲 磁力转存</a>
<a class="on" href="/strm">🎬 115-STRM</a>
</nav>
<div class="card">
<div class="card-head"><div class="ic">🎬</div><h2>115-STRM 自动生成</h2>
<span class="desc">选目录树文件，手动生成</span></div>
<div class="row"><span>AList</span><b id="alist">-</b></div>
<div class="row"><span>115 挂载路径</span><b id="mount">-</b></div>
<div class="row"><span>当前目录树</span><b id="tree">-</b></div>
<div class="row"><span>上次同步</span><b id="last">-</b></div>
<div class="row"><span>结果</span><b id="result">-</b></div>
<label>选择目录树文件</label>
<select id="treeSel"></select>
<button id="btn" onclick="sync()">立即生成 STRM</button>
<div id="msg"></div>
</div>
<div class="footer">media-tools · <a href="https://github.com/czw12599/media-tools" target="_blank" rel="noopener">github.com/czw12599/media-tools</a></div>
</div>
<script>
async function refresh(){
  const j=await (await fetch('/api/strm/status')).json();
  alist.textContent=j.alist; mount.textContent=j.mount;
  tree.textContent=j.tree||'未同步'; last.textContent=j.last_sync||'-';
  result.textContent=j.last_result;
  btn.disabled=j.running; btn.textContent=j.running?'生成中…':'立即生成 STRM';
}
async function loadTrees(){
  try{
    const j=await (await fetch('/api/strm/trees')).json();
    treeSel.innerHTML=j.trees.map(t=>'<option>'+t+'</option>').join('')
      ||'<option value="">没找到目录树文件</option>';
  }catch(e){ treeSel.innerHTML='<option value="">读取失败</option>'; }
}
async function sync(){
  btn.disabled=true; btn.textContent='生成中…'; msg.textContent='';
  try{
    const j=await (await fetch('/api/strm/sync',{method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({tree:treeSel.value})})).json();
    msg.textContent=j.message;
  }catch(e){ msg.textContent='请求失败：'+e; }
  refresh();
}
refresh(); loadTrees(); setInterval(refresh,5000);
</script></body></html>"""


@router.get("/strm", response_class=HTMLResponse)
def strm_page() -> str:
    from .main import APP_VERSION
    return STRM_PAGE.replace("__APP_VERSION__", APP_VERSION)
