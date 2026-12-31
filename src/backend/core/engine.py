from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import profiles


def supported_exts():
    return [".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac", ".wma", ".opus",
            ".ape", ".amr", ".aiff", ".aif", ".wv", ".ac3", ".alac", ".mka"]


def find_ffmpeg() -> Path:
    """按优先级查找 ffmpeg。"""
    here = Path(__file__).resolve()
    # audio-studio\src\backend\core\engine.py -> audio-studio\vendor\ffmpeg
    root = here.parent.parent.parent.parent
    cands = [
        root / "vendor" / "ffmpeg" / "ffmpeg.exe",
        root / "vendor" / "ffmpeg" / "ffmpeg",
    ]
    for c in cands:
        if c.exists():
            return c
    found = shutil.which("ffmpeg")
    if found:
        return Path(found)
    raise FileNotFoundError("找不到 ffmpeg，请放到 vendor\\ffmpeg\\ffmpeg.exe")


def find_ffprobe() -> Path | None:
    here = Path(__file__).resolve()
    root = here.parent.parent.parent.parent
    cands = [
        root / "vendor" / "ffmpeg" / "ffprobe.exe",
        root / "vendor" / "ffmpeg" / "ffprobe",
    ]
    for c in cands:
        if c.exists():
            return c
    found = shutil.which("ffprobe")
    if found:
        return Path(found)
    # ffprobe 缺失时用 ffmpeg -i 兜底
    return None


# ---------------------------------------------------------------------------
# 结果
# ---------------------------------------------------------------------------
@dataclass
class Result:
    ok: bool
    src: str
    dst: str = ""
    elapsed: float = 0.0
    cmd: list[str] = field(default_factory=list)
    stderr_tail: str = ""
    error: str = ""
    cancelled: bool = False
    size: int = 0


class Cancelled(Exception):
    pass


# ---------------------------------------------------------------------------
# 日志
# ---------------------------------------------------------------------------
_LOG_PATH: Path | None = None
_LOG_MAX = 1 * 1024 * 1024      # 1 MB 轮转一份 .1，避免长期使用把日志堆到几百 MB


def set_log_path(p: Path) -> None:
    global _LOG_PATH
    _LOG_PATH = Path(p)
    _LOG_PATH.parent.mkdir(parents=True, exist_ok=True)


def _log(line: str) -> None:
    if _LOG_PATH is None:
        return
    try:
        try:
            if _LOG_PATH.exists() and _LOG_PATH.stat().st_size > _LOG_MAX:
                bak = _LOG_PATH.with_name(_LOG_PATH.name + ".1")
                try:
                    bak.unlink()
                except OSError:
                    pass
                _LOG_PATH.replace(bak)
        except OSError:
            pass
        with _LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {line}\n")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 错误翻译
# ---------------------------------------------------------------------------
# ffmpeg 的错误全是英文，直接甩给用户等于没提示。这里把高频错误映射成人话，
# 完整 stderr 仍然通过 Result.stderr_tail 带回，供日志与悬停查看。
_ERR_HINTS = (
    ("invalid data found when processing input", "源文件损坏或不是有效的音频文件"),
    ("failed to read frame size", "源文件不是有效的音频（读取帧失败）"),
    ("is a directory", "选中的是一个文件夹"),
    ("no such file or directory", "找不到文件（可能被移动、被占用或路径过长）"),
    ("permission denied", "没有权限读写该路径"),
    ("no space left on device", "磁盘空间不足"),
    ("unknown encoder", "当前引擎不支持该编码器"),
    ("does not contain any stream", "源文件里没有可转换的音频流"),
    ("could not find codec parameters", "无法识别源文件的编码参数"),
    ("error initializing output stream", "输出流初始化失败（多为源文件里含有无法写入目标格式的流）"),
    # 这条最泛，放最后，避免抢在更具体的原因前面
    ("invalid argument", "编码参数与源文件不兼容"),
)


def _friendly_error(stderr_text: str, code: int) -> str:
    low = (stderr_text or "").lower()
    for needle, msg in _ERR_HINTS:
        if needle in low:
            return f"{msg}（ffmpeg {code}）"
    first = ""
    for line in (stderr_text or "").splitlines():
        if line.strip():
            first = line.strip()
            break
    return f"转换失败（ffmpeg {code}）：{first[:120]}" if first else f"转换失败（ffmpeg 返回 {code}）"


# ---------------------------------------------------------------------------
# 转换
# ---------------------------------------------------------------------------
def _read_progress_us(prog_file: Path) -> int:
    """从 ffmpeg -progress 输出文件里取最近一次的 out_time_us，失败返回 0。"""
    try:
        with prog_file.open("r", encoding="utf-8", errors="replace") as f:
            last = 0
            for line in f:
                line = line.strip()
                if line.startswith("out_time_us="):
                    try:
                        last = int(line.split("=", 1)[1])
                    except ValueError:
                        pass
            return last
    except Exception:
        return 0


def convert(
    src: Path,
    dst: Path,
    profile_key: str,
    *,
    keep_metadata: bool = True,
    volume_normalize: bool = False,
    channels: int = -1,
    wav_bit_depth: str = "s16le",
    sample_rate: str = "source",
    cancel_flag=None,
    progress_cb=None,
    timeout: int = 3600,
) -> Result:
    """Convert an ordinary local audio file with FFmpeg."""
    t0 = time.time()
    src = Path(src)
    dst = Path(dst)

    if not src.exists():
        return Result(ok=False, src=str(src), error="文件不存在")
    try:
        if src.stat().st_size == 0:
            return Result(ok=False, src=str(src), error="文件是空的（0 字节），无法转换")
    except OSError:
        pass

    try:
        ffmpeg = find_ffmpeg()
    except FileNotFoundError as e:
        return Result(ok=False, src=str(src), error=str(e))

    dst.parent.mkdir(parents=True, exist_ok=True)

    real_src = orig_src = src

    args = profiles.build_args(
        profile_key,
        keep_metadata=keep_metadata,
        volume_normalize=volume_normalize,
        channels=channels,
        wav_bit_depth=wav_bit_depth,
        sample_rate=sample_rate,
    )

    cmd = [str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error"]

    # 让 ffmpeg 把进度写进临时文件（用文件而不是管道：不用额外线程去读 stdin/stdout，
    # 也不影响下面 communicate() 取消/超时的轮询逻辑）
    prog_file: Path | None = None
    if progress_cb is not None:
        try:
            fd, name = tempfile.mkstemp(prefix="as_prog_", suffix=".txt",
                                        dir=str(dst.parent))
            os.close(fd)
            prog_file = Path(name)
            cmd += ["-progress", str(prog_file), "-nostats"]
        except Exception:
            prog_file = None

    cmd += ["-i", str(real_src)] + args + [str(dst)]

    _log("CMD: " + subprocess.list2cmdline(cmd))

    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
    except Exception as e:
        if prog_file is not None:
            try:
                prog_file.unlink()
            except OSError:
                pass
        return Result(ok=False, src=str(orig_src), cmd=cmd, error=f"启动 ffmpeg 失败: {e}")

    total_us = 0          # 总时长（微秒），0 表示未知
    probed = False        # 是否已经探测过时长（延迟探测，短文件不付这次开销）
    try:
        while True:
            try:
                out, err = proc.communicate(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                if cancel_flag is not None and cancel_flag.is_set():
                    proc.kill()
                    try:
                        proc.wait(timeout=3)
                    except Exception:
                        pass
                    _cleanup_partial(dst)
                    _log(f"CANCELLED: {orig_src.name}")
                    return Result(ok=False, src=str(orig_src), cmd=cmd,
                                  cancelled=True, error="已取消")
                if time.time() - t0 > timeout:
                    proc.kill()
                    _cleanup_partial(dst)
                    return Result(ok=False, src=str(orig_src), cmd=cmd,
                                  error=f"超时（>{timeout}s）")

                if prog_file is not None:
                    us = _read_progress_us(prog_file)
                    if us > 0:
                        if not probed:
                            probed = True
                            try:
                                total_us = int(probe_duration(real_src) * 1_000_000)
                            except Exception:
                                total_us = 0
                        if total_us > 0:
                            try:
                                # 留 1% 给收尾，避免 100% 卡住却还没写完
                                progress_cb(min(99.0, us * 100.0 / total_us))
                            except Exception:
                                pass

        elapsed = time.time() - t0
        stderr_text = (err or b"").decode("utf-8", "replace")

        if proc.returncode != 0:
            tail = "\n".join(stderr_text.strip().splitlines()[-20:])
            _log(f"FAIL({proc.returncode}): {orig_src.name}\n{tail}")
            _cleanup_partial(dst)
            return Result(ok=False, src=str(orig_src), dst=str(dst), elapsed=elapsed,
                          cmd=cmd, stderr_tail=tail,
                          error=_friendly_error(stderr_text, proc.returncode))

        if not dst.exists() or dst.stat().st_size == 0:
            _cleanup_partial(dst)
            return Result(ok=False, src=str(orig_src), dst=str(dst), elapsed=elapsed,
                          cmd=cmd, error="输出文件为空")

        size = dst.stat().st_size
        _log(f"OK: {orig_src.name} -> {dst.name}  {size} bytes  {elapsed:.2f}s")
        return Result(ok=True, src=str(orig_src), dst=str(dst), elapsed=elapsed,
                      cmd=cmd, size=size)
    finally:
        if prog_file is not None:
            try:
                prog_file.unlink()
            except OSError:
                pass


def _cleanup_partial(dst: Path) -> None:
    """删除半成品。"""
    try:
        if dst.exists():
            dst.unlink()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 探测
# ---------------------------------------------------------------------------
def probe_duration(path: Path) -> float:
    """返回时长（秒），失败返回 0。"""
    try:
        ffprobe = find_ffprobe()
        if ffprobe and ffprobe.exists():
            proc = subprocess.run(
                [str(ffprobe), "-v", "error", "-show_entries", "format=duration",
                 "-of", "default=nw=1:nk=1", str(path)],
                capture_output=True, timeout=30,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
            txt = (proc.stdout or b"").decode("utf-8", "replace").strip()
            return float(txt) if txt else 0.0
        else:
            ffmpeg = find_ffmpeg()
            proc = subprocess.run(
                [str(ffmpeg), "-hide_banner", "-i", str(path)],
                capture_output=True, timeout=30,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
            txt = (proc.stderr or b"").decode("utf-8", "replace")
            import re
            m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)", txt)
            if m:
                h, mi, s = int(m.group(1)), int(m.group(2)), float(m.group(3))
                return h * 3600 + mi * 60 + s
    except Exception:
        pass
    return 0.0


def ffmpeg_version() -> str:
    try:
        ffmpeg = find_ffmpeg()
        proc = subprocess.run(
            [str(ffmpeg), "-hide_banner", "-version"],
            capture_output=True, timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        txt = (proc.stdout or b"").decode("utf-8", "replace")
        return txt.splitlines()[0] if txt else "unknown"
    except Exception:
        return "unknown"
