"""音频工坊 后端服务 —— 本地 HTTP，手动检查 GitHub 更新。

启动: python app.py
端口: AUDIO_STUDIO_PORT（默认 8790）
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parent.parent.parent      # audio-studio\
sys.path.insert(0, str(ROOT / "src" / "backend"))

from core import updates, engine, profiles, queue as qmod, settings   # noqa: E402

def _read_version() -> str:
    """从 build/version.json 读版本，缺失时回落。"""
    for cand in (ROOT / "build" / "version.json",
                 Path(__file__).resolve().parent.parent.parent / "build" / "version.json"):
        try:
            if cand.exists():
                import json as _j
                d = _j.loads(cand.read_text(encoding="utf-8"))
                v = d.get("version")
                if v:
                    return str(v)
        except Exception:
            pass
    return "1.0.0.0"


VERSION = _read_version()
FRONTEND = ROOT / "src" / "frontend"

# 全局状态
QUEUE: qmod.Queue | None = None
SETTINGS: dict = {}
LOCK = threading.RLock()
UPDATER = None


def init() -> None:
    global QUEUE, SETTINGS, UPDATER
    UPDATER = updates.Updater(VERSION, "windows", settings.data_dir() / "updates")
    SETTINGS = settings.load()
    engine.set_log_path(settings.log_path())
    QUEUE = qmod.Queue(concurrency=SETTINGS.get("concurrency", 4))
    apply_settings_to_queue()
    try:
        cleanup_uploads(3600)          # 启动时清一次历史残留，避免上传目录越积越大
    except Exception:
        pass


def _as_int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def apply_settings_to_queue() -> None:
    if QUEUE is None:
        return
    # 设置已由 settings.coerce 收敛过；这里再兜一层，避免历史 settings.json 里的脏值把接口打 500
    QUEUE.concurrency = max(1, min(32, _as_int(SETTINGS.get("concurrency"), 4)))
    QUEUE.keep_metadata = bool(SETTINGS.get("keepMetadata", True))
    QUEUE.volume_normalize = bool(SETTINGS.get("volumeNormalize", False))
    QUEUE.channels = _as_int(SETTINGS.get("channels"), -1)
    QUEUE.wav_bit_depth = str(SETTINGS.get("wavBitDepth", "s16le"))
    QUEUE.sample_rate = str(SETTINGS.get("sampleRate", "source"))


# ---------------------------------------------------------------------------
# 文件信息
# ---------------------------------------------------------------------------
def file_info(p: Path) -> dict:
    return {
        "path": str(p),
        "name": p.name,
        "size": p.stat().st_size if p.exists() else 0,
        "duration": round(engine.probe_duration(p), 2) if p.exists() else 0,
    }


def file_infos(paths: list[Path]) -> list[dict]:
    """批量探测文件信息。

    每个文件都要起一次 ffmpeg 拿时长，串行处理 100 个文件会让前端"正在导入…"
    卡上十几秒。这里并发探测，保持顺序返回。
    """
    if not paths:
        return []
    if len(paths) == 1:
        return [file_info(paths[0])]
    workers = min(8, len(paths))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        return list(ex.map(file_info, paths))


# ---------------------------------------------------------------------------
# multipart 解析（拖拽上传用）
# ---------------------------------------------------------------------------
def _parse_multipart(content_type: str, body: bytes) -> tuple[dict, list[tuple[str, bytes]]]:
    m = re.search(r'boundary="?([^";]+)"?', content_type)
    if not m:
        raise ValueError("缺少 boundary")
    boundary = m.group(1).encode()
    delim = b"--" + boundary
    parts = body.split(delim)
    fields: dict[str, str] = {}
    files: list[tuple[str, bytes]] = []

    for part in parts:
        # 只剥掉分隔符两侧各一个 CRLF。之前对整个二进制载荷做 rstrip(b"\r\n")，
        # 文件末尾恰好是 0x0D/0x0A 的字节会被一起裁掉（实测 10244 → 10240）。
        if part.startswith(b"\r\n"):
            part = part[2:]
        if part.endswith(b"\r\n"):
            part = part[:-2]
        if not part or part == b"--":
            continue
        if b"\r\n\r\n" not in part:
            continue
        head, payload = part.split(b"\r\n\r\n", 1)
        headers = head.decode("utf-8", "replace")
        disp = ""
        for line in headers.split("\r\n"):
            if line.lower().startswith("content-disposition"):
                disp = line
                break
        name_m = re.search(r'name="([^"]*)"', disp)
        file_m = re.search(r'filename="([^"]*)"', disp)
        if file_m:
            files.append((file_m.group(1), payload))
        elif name_m:
            fields[name_m.group(1)] = payload.decode("utf-8", "replace")
    return fields, files


def uploads_dir() -> Path:
    p = settings.data_dir() / "uploads"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _safe_name(name: str) -> str:
    """去掉路径分隔符和非法字符。"""
    name = Path(name).name
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    return name or "unnamed"


def cleanup_uploads(keep_seconds: int = 3600) -> int:
    """清理超过 keep_seconds 的上传文件。"""
    import time
    d = uploads_dir()
    now = time.time()
    n = 0
    try:
        for f in d.iterdir():
            if f.is_file() and now - f.stat().st_mtime > keep_seconds:
                try:
                    f.unlink()
                    n += 1
                except Exception:
                    pass
    except Exception:
        pass
    return n


# ---------------------------------------------------------------------------
# 请求处理
# ---------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "AudioStudio/1.0"

    def log_message(self, fmt, *args):
        pass   # 不打印访问日志（避免噪音）

    # ---------- 响应 ----------
    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _json(self, data, code: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8")

    def _err(self, msg: str, code: int = 400) -> None:
        self._json({"ok": False, "error": msg}, code)

    def _read_json(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0:
                return {}
            raw = self.rfile.read(n)
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

    # ---------- GET ----------
    def _local_request(self):
        host = self.headers.get("Host", "")
        allowed = {f"{name}:{self.server.server_port}" for name in ("127.0.0.1", "localhost")}
        origin = self.headers.get("Origin")
        return host in allowed and (origin is None or origin == "http://" + host)

    def do_GET(self):
        if not self._local_request():
            return self._err("仅接受本机请求", 403)
        try:
            path = urlparse(self.path).path

            if path in ("/", "/index.html"):
                return self._file(FRONTEND / "index.html", "text/html; charset=utf-8")
            if path == "/app.js":
                return self._file(FRONTEND / "app.js", "application/javascript; charset=utf-8")
            if path == "/style.css":
                return self._file(FRONTEND / "style.css", "text/css; charset=utf-8")
            if path == "/api/update/progress":
                return self._json(UPDATER.status)
            if path == "/api/state":
                return self._json({
                    "version": VERSION,
                    "updateRepo": updates.REPO,
                    "variant": UPDATER.variant,
                    "profiles": profiles.all_profiles(),
                    "settings": SETTINGS,
                    "engine": engine.ffmpeg_version(),
                    "dataDir": str(settings.data_dir()),
                    "portable": settings.is_portable(),
                    "dataFallback": settings.fallback_reason(),
                    "defaultOutputDir": str(settings.default_output_dir()),
                    "qishui": False,
                    "inputExts": engine.supported_exts(),
                })
            if path == "/api/queue":
                return self._json(QUEUE.status() if QUEUE else {"tasks": [], "stats": {}})
            return self._err("not found", 404)
        except Exception:
            traceback.print_exc()
            self._err("server error", 500)

    def _file(self, p: Path, ctype: str) -> None:
        if not p.exists():
            return self._err("not found", 404)
        return self._send(200, p.read_bytes(), ctype)

    # ---------- POST ----------
    def do_POST(self):
        if not self._local_request():
            return self._err("仅接受本机请求", 403)
        try:
            path = urlparse(self.path).path

            # multipart 上传单独处理（不吃 JSON body）
            if path == "/api/upload":
                return self._upload()

            data = self._read_json()

            if path in ("/api/update/check", "/api/update/download"):
                if self.headers.get("X-AudioWorkshop") != "update":
                    return self._err("请从关于页操作", 403)
                return self._json(UPDATER.handle(path.rsplit("/", 1)[-1], data))
            if path == "/api/pick-files":
                return self._pick_files()
            if path == "/api/pick-dir":
                return self._pick_dir()
            if path == "/api/add-files":
                return self._add_files(data)
            if path == "/api/start":
                return self._start(data)
            if path == "/api/cancel":
                return self._cancel(data)
            if path == "/api/cancel-all":
                n = QUEUE.cancel_all() if QUEUE else 0
                return self._json({"ok": True, "count": n})
            if path == "/api/clear-done":
                n = QUEUE.clear_finished() if QUEUE else 0
                return self._json({"ok": True, "count": n})
            if path == "/api/settings":
                return self._save_settings(data)
            if path == "/api/open":
                return self._open_path(data)
            return self._err("not found", 404)
        except Exception:
            traceback.print_exc()
            self._err("server error", 500)

    # ---------- 动作 ----------
    def _upload(self) -> None:
        """接收拖拽上传的文件，存到 data\\uploads，返回路径列表。"""
        try:
            ctype = self.headers.get("Content-Type") or ""
            if "multipart/form-data" not in ctype:
                return self._err("需要 multipart/form-data")

            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0:
                return self._err("空请求")
            if n > 512 * 1024 * 1024:
                return self._err("文件过大（>512MB）")

            body = self.rfile.read(n)
            try:
                fields, files = _parse_multipart(ctype, body)
            except ValueError as ve:
                # 客户端格式错误，不是服务端异常：返回 400，别把 traceback 写进 stderr
                return self._err(f"上传格式错误: {ve}")
            if not files:
                return self._err("没有文件")

            udir = uploads_dir()
            saved = []
            for fname, blob in files:
                safe = _safe_name(fname)
                dst = udir / safe
                i = 2
                while dst.exists():
                    dst = udir / f"{Path(safe).stem} ({i}){Path(safe).suffix}"
                    i += 1
                dst.write_bytes(blob)
                saved.append(dst)
            out = file_infos(saved)

            # 顺带清理旧上传
            try:
                cleanup_uploads(3600)
            except Exception:
                pass

            return self._json({"ok": True, "files": out})

        except Exception as e:
            traceback.print_exc()
            return self._err(f"上传失败: {type(e).__name__}: {e}")

    def _pick_files(self) -> None:
        # 用 PowerShell 的文件对话框（不依赖 tkinter）
        ps = (
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; Add-Type -AssemblyName System.Windows.Forms;"
            "$d=New-Object System.Windows.Forms.OpenFileDialog;"
            "$d.Multiselect=$true;"
            "$d.Filter='音频文件|*.wav;*.mp3;*.flac;*.aac;*.ogg;*.oga;*.m4a;*.wma;*.amr;*.ape;*.aiff;*.aif;*.opus;*.alac;*.mka|所有文件|*.*';"
            "if($d.ShowDialog() -eq 'OK'){$d.FileNames -join \"`n\"}"
        )
        try:
            r = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                capture_output=True, timeout=120,
                creationflags=subprocess.CREATE_NO_WINDOW)
            txt = (r.stdout or b"").decode("utf-8", "replace").strip()
            paths = [l for l in txt.splitlines() if l.strip() and Path(l).exists()]
            return self._json({"files": file_infos([Path(p) for p in paths])})
        except Exception as e:
            return self._json({"files": [], "error": str(e)})

    def _pick_dir(self) -> None:
        ps = (
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; Add-Type -AssemblyName System.Windows.Forms;"
            "$d=New-Object System.Windows.Forms.FolderBrowserDialog;"
            "if($d.ShowDialog() -eq 'OK'){$d.SelectedPath}"
        )
        try:
            r = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                capture_output=True, timeout=120,
                creationflags=subprocess.CREATE_NO_WINDOW)
            txt = (r.stdout or b"").decode("utf-8", "replace").strip()
            return self._json({"dir": txt})
        except Exception as e:
            return self._json({"dir": "", "error": str(e)})

    def _add_files(self, data: dict) -> None:
        paths = data.get("paths") or []
        ok_paths = []
        for p in paths:
            fp = Path(p)
            if fp.exists() and fp.is_file():
                ok_paths.append(fp)
        return self._json({"files": file_infos(ok_paths)})

    def _start(self, data: dict) -> None:
        files = data.get("files") or []
        if isinstance(files, str):
            files = [files]
        fmt = data.get("format") or SETTINGS.get("format", "mp3_320")
        out_dir_raw = data.get("outputDir")
        if out_dir_raw is None:
            out_dir_raw = ""
        elif not isinstance(out_dir_raw, str):
            return self._err("outputDir 必须是路径字符串")
        out_dir_raw = out_dir_raw.strip()

        if not files:
            return self._err("没有文件")

        # 未知格式直接拒绝：之前会静默回落到默认 profile，用户选的格式被悄悄换掉
        if fmt not in profiles.PROFILES:
            return self._err(f"未知的输出格式: {fmt}")

        if out_dir_raw:
            out_dir = Path(out_dir_raw)
        else:
            out_dir = settings.resolve_output_dir(SETTINGS)

        # 输出目录可写检查
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            # 不要覆盖目录中碰巧同名的文件。
            from tempfile import NamedTemporaryFile
            with NamedTemporaryFile(dir=out_dir):
                pass
        except Exception as e:
            return self._err(f"输出目录不可写: {out_dir} ({e})")

        prof = profiles.get(fmt)
        count = 0
        skipped = 0
        for p in files:
            src = Path(p)
            # 只接受真实文件：之前只判断 exists，文件夹也会被塞进队列再失败
            if not (src.exists() and src.is_file()):
                skipped += 1
                continue
            # 输出名排重交给队列（它能看到"已入队但还没落盘"的任务），这里只给期望名
            with LOCK:
                QUEUE.add(src, out_dir / (src.stem + prof.ext), fmt)
            count += 1

        # 无论是否新增，都确保 worker 在跑（start 是幂等的）
        if count:
            QUEUE.start()

        return self._json({"ok": True, "count": count, "skipped": skipped})

    def _cancel(self, data: dict) -> None:
        try:
            tid = int(data.get("id") or 0)
        except (TypeError, ValueError):
            return self._err("任务 id 必须是数字")
        ok = QUEUE.cancel(tid) if QUEUE else False
        return self._json({"ok": ok})

    def _save_settings(self, data: dict) -> None:
        global SETTINGS
        with LOCK:
            SETTINGS = settings.save(data)
            apply_settings_to_queue()
            if QUEUE and QUEUE.stats()["pending"]:
                QUEUE.start()
            saved = SETTINGS.copy()
        return self._json({"ok": True, "settings": saved})

    def _open_path(self, data: dict) -> None:
        p = data.get("path") or ""
        try:
            if p and Path(p).exists():
                if Path(p).is_file():
                    subprocess.Popen(["explorer", "/select,", str(Path(p))])
                else:
                    subprocess.Popen(["explorer", str(Path(p))])
                return self._json({"ok": True})
            # 退而打开所在目录
            parent = Path(p).parent if p else None
            if parent and parent.exists():
                subprocess.Popen(["explorer", str(parent)])
                return self._json({"ok": True})
            return self._json({"ok": False})
        except Exception as e:
            return self._json({"ok": False, "error": str(e)})


# ---------------------------------------------------------------------------
def pick_port(preferred: int) -> int:
    import socket
    for p in [preferred] + list(range(preferred + 1, preferred + 40)):
        try:
            s = socket.socket()
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("127.0.0.1", p))
            s.close()
            return p
        except OSError:
            continue
    return preferred


def _arg_port(default: int = 8790) -> int:
    """端口来源：--port N > --port=N > 环境变量 > 默认。"""
    argv = sys.argv[1:]
    for i, a in enumerate(argv):
        if a == "--port" and i + 1 < len(argv):
            try:
                return int(argv[i + 1])
            except ValueError:
                pass
        if a.startswith("--port="):
            try:
                return int(a.split("=", 1)[1])
            except ValueError:
                pass
    try:
        return int(os.environ.get("AUDIO_STUDIO_PORT", default))
    except ValueError:
        return default


def main() -> None:
    # 启动器用 -X utf8 调用；这里再兜一层，保证中文路径/日志不会因控制台编码变成乱码
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    init()
    port = pick_port(_arg_port())

    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.daemon_threads = True
    if "--open" in sys.argv:
        import webbrowser
        webbrowser.open(f"http://127.0.0.1:{port}/")

    print(f"AUDIO_STUDIO_READY http://127.0.0.1:{port}", flush=True)

    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if QUEUE:
            QUEUE.shutdown(wait=False)


if __name__ == "__main__":
    main()
