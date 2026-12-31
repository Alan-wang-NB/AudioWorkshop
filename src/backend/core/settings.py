"""配置读写。"""
from __future__ import annotations

import json
import os
from pathlib import Path

DEFAULT = {
    "outputDir": "",
    "format": "mp3_320",
    "concurrency": 4,
    "keepMetadata": True,
    "volumeNormalize": False,
    "channels": -1,
    "wavBitDepth": "s16le",
    "sampleRate": "source",
    "fileNameMode": "source",
    "theme": "dark",
}


_DATA_DIR: Path | None = None
_FALLBACK_REASON = ""


def app_root() -> Path:
    """程序根目录（绿色版即 exe 所在目录）。

    优先 AUDIO_STUDIO_HOME（允许把数据指到别处做测试/多副本），
    否则用源码位置上溯：dist\\音频工坊\\src\\backend\\core\\settings.py -> dist\\音频工坊
    """
    env = os.environ.get("AUDIO_STUDIO_HOME")
    if env:
        try:
            return Path(env).expanduser().resolve()
        except Exception:
            pass
    here = Path(__file__).resolve()
    return here.parent.parent.parent.parent


def data_dir() -> Path:
    """数据目录：程序目录\\data 优先，只读介质才回落本机。

    便携版的卖点是"配置跟着文件夹走"，所以程序目录排第一；
    程序目录不可写（写保护 U 盘、Program Files）时才退回 LOCALAPPDATA，
    并把回落原因记下来，供 /api/state 与日志显示。
    """
    global _DATA_DIR, _FALLBACK_REASON
    if _DATA_DIR is not None:
        return _DATA_DIR

    app = app_root()
    primary = app / "data"

    cands: list[tuple[Path, str]] = []
    env_data = os.environ.get("AUDIO_STUDIO_DATA")
    if env_data:
        cands.append((Path(env_data).expanduser(), "AUDIO_STUDIO_DATA 指定"))
    cands.append((primary, ""))
    if os.environ.get("LOCALAPPDATA"):
        cands.append((Path(os.environ["LOCALAPPDATA"]) / "AudioStudio", "程序目录不可写"))
    cands.append((Path(os.environ.get("TEMP", str(Path.home()))) / "AudioStudio", "程序目录不可写"))

    for c, reason in cands:
        try:
            c.mkdir(parents=True, exist_ok=True)
            probe = c / ".__probe"
            probe.write_bytes(b"1")
            probe.unlink()
            _DATA_DIR = c
            _FALLBACK_REASON = "" if c == primary else reason
            _migrate_legacy(c)
            return c
        except Exception:
            continue

    # 全部失败，退回当前目录
    _DATA_DIR = app
    _FALLBACK_REASON = "所有候选目录都不可写"
    return app


def fallback_reason() -> str:
    """空串 = 数据就在程序目录里；非空 = 已回落到本机，原因见文字。"""
    data_dir()
    return _FALLBACK_REASON


def is_portable() -> bool:
    """数据是否真的落在程序目录（U 盘可搬走的判断依据）。"""
    try:
        return data_dir().resolve() == (app_root() / "data").resolve()
    except Exception:
        return False


def _migrate_legacy(target: Path) -> None:
    """把老位置（%LOCALAPPDATA%\\AudioStudio）的配置搬到新位置，只在新位置没有配置时做一次。"""
    if (target / "settings.json").exists():
        return
    legacy = os.environ.get("LOCALAPPDATA")
    if not legacy:
        return
    old = Path(legacy) / "AudioStudio" / "settings.json"
    try:
        if old.exists() and old.resolve() != (target / "settings.json").resolve():
            (target / "settings.json").write_bytes(old.read_bytes())
    except Exception:
        pass


def settings_path() -> Path:
    return data_dir() / "settings.json"


def log_path() -> Path:
    p = data_dir() / "logs" / "app.log"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def default_cpu() -> int:
    try:
        n = os.cpu_count() or 4
        return max(1, n // 2)
    except Exception:
        return 4


_TEXT_KEYS = ("outputDir", "format", "wavBitDepth", "sampleRate", "fileNameMode", "theme")
_BOOL_KEYS = ("keepMetadata", "volumeNormalize")
_INT_KEYS = ("concurrency", "channels")


def coerce(key: str, value):
    """把前端传来的值收敛到正确类型；类型不对返回 None（调用方跳过这一项）。

    以前直接写进文件，前端或第三方脚本发个 "abc" 就会让 /api/settings 500。
    """
    if key in _INT_KEYS:
        try:
            n = int(value)
        except (TypeError, ValueError):
            return None
        if key == "concurrency":
            return max(1, min(32, n))
        return n
    if key in _BOOL_KEYS:
        if isinstance(value, str):
            return value.strip().lower() not in ("0", "false", "no", "off", "")
        return bool(value)
    if key in _TEXT_KEYS:
        if isinstance(value, (str, int, float)):
            return str(value)
        return None
    return value


def load() -> dict:
    p = settings_path()
    out = dict(DEFAULT)
    out["concurrency"] = default_cpu()
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for k, v in data.items():
                    if k in DEFAULT:
                        cv = coerce(k, v)
                        if cv is not None:
                            out[k] = cv
        except Exception:
            pass
    return out


def save(s: dict) -> dict:
    cur = load()
    if isinstance(s, dict):
        for k, v in s.items():
            if k in DEFAULT:
                cv = coerce(k, v)
                if cv is not None:
                    cur[k] = cv
    cur["concurrency"] = max(1, min(32, int(cur.get("concurrency") or 4)))
    settings_path().write_text(
        json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
    return cur


def default_output_dir() -> Path:
    """便携默认输出目录：程序目录\\output。

    绿色版把产物也留在 U 盘里，拔盘即走；只有程序目录不可写时才退回桌面。
    """
    p = app_root() / "output"
    try:
        p.mkdir(parents=True, exist_ok=True)
        probe = p / ".__probe"
        probe.write_bytes(b"1")
        probe.unlink()
        return p
    except Exception:
        return _desktop() / "音频工坊输出"


def resolve_output_dir(s: dict) -> Path:
    v = (s.get("outputDir") or "").strip()
    if v:
        p = Path(v)
    else:
        p = default_output_dir()
    p.mkdir(parents=True, exist_ok=True)
    return p


def _desktop() -> Path:
    """取真实桌面路径。OneDrive 接管桌面后 Path.home()/"Desktop" 会指向一个空壳目录。"""
    # 1) 注册表里的 Desktop（跟随 OneDrive 重定向）
    try:
        import winreg
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders")
        val, _ = winreg.QueryValueEx(key, "Desktop")
        winreg.CloseKey(key)
        p = Path(os.path.expandvars(val))
        if p.exists():
            return p
    except Exception:
        pass
    # 2) 常见中文/英文桌面名
    home = Path.home()
    for name in ("Desktop", "桌面"):
        p = home / name
        if p.exists():
            return p
    return home / "Desktop"
