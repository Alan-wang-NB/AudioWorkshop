"""编码参数映射表 —— 唯一的参数来源。

所有 ffmpeg 参数都从这里取，业务代码不许散写。
对应文档：out/PARAM_SPEC.md
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Profile:
    """一个输出配置。"""
    key: str
    label: str
    ext: str
    args: list[str] = field(default_factory=list)
    note: str = ""

    def as_list(self) -> list[str]:
        return list(self.args)


# ---------------------------------------------------------------------------
# 采样率
# ---------------------------------------------------------------------------
# MP3 / WAV 默认跟随源采样率，不再强制 44.1kHz（48k 的源白白重采样一遍）。
# 需要老设备兼容时在设置页选 44100，这里给 build_args 用。
# 值为 None 表示"不加 -ar，交给 ffmpeg 沿用源采样率"。
SAMPLE_RATE_CHOICES = {
    "source": None,
    "44100": "44100",
    "48000": "48000",
    "96000": "96000",
}

# 只有这两类格式接受采样率覆盖；其余格式的 -ar 保持 profile 里的原样
SAMPLE_RATE_EXTS = (".mp3", ".wav")


# ---------------------------------------------------------------------------
# 全部 profile
# ---------------------------------------------------------------------------
PROFILES: dict[str, Profile] = {
    "mp3_320": Profile(
        key="mp3_320", label="MP3 320kbps（最高）", ext=".mp3",
        args=["-c:a", "libmp3lame", "-b:a", "320k", "-ac", "2",
              "-id3v2_version", "3", "-write_id3v1", "1"],
        note="跟随源采样率",
    ),
    "mp3_192": Profile(
        key="mp3_192", label="MP3 192kbps", ext=".mp3",
        args=["-c:a", "libmp3lame", "-b:a", "192k", "-ac", "2",
              "-id3v2_version", "3", "-write_id3v1", "1"],
    ),
    "mp3_128": Profile(
        key="mp3_128", label="MP3 128kbps", ext=".mp3",
        args=["-c:a", "libmp3lame", "-b:a", "128k", "-ac", "2",
              "-id3v2_version", "3", "-write_id3v1", "1"],
    ),
    "mp3_vbr": Profile(
        key="mp3_vbr", label="MP3 VBR q4", ext=".mp3",
        args=["-c:a", "libmp3lame", "-q:a", "4", "-ac", "2",
              "-id3v2_version", "3", "-write_id3v1", "1"],
        note="可变码率，约 165kbps",
    ),
    "mp3_car": Profile(
        key="mp3_car", label="车载 MP3（兼容优先）", ext=".mp3",
        args=["-c:a", "libmp3lame", "-b:a", "128k", "-ac", "2",
              "-write_xing", "0", "-id3v2_version", "3"],
        note="关闭 Xing 头，兼容老款车机",
    ),
    "flac": Profile(
        key="flac", label="FLAC（无损）", ext=".flac",
        args=["-c:a", "flac", "-compression_level", "5"],
        note="保持源采样率与位深",
    ),
    "wav": Profile(
        key="wav", label="WAV（PCM 16bit）", ext=".wav",
        args=["-c:a", "pcm_s16le", "-ac", "2"],
    ),
    "m4a": Profile(
        key="m4a", label="M4A（AAC 256k）", ext=".m4a",
        # 显式只取音频流：不加 -map 时 ffmpeg 会把内嵌封面当视频流塞进 mp4 容器，
        # 与 ipod muxer 的 codec tag 冲突，导致带封面的源直接转换失败。
        args=["-c:a", "aac", "-b:a", "256k", "-ar", "44100", "-ac", "2",
              "-map", "0:a:0", "-map", "0:v?", "-c:v", "copy",
              "-disposition:v", "attached_pic",
              "-movflags", "+faststart"],
        note="保留内嵌封面；无封面时自动忽略",
    ),
    "ogg": Profile(
        key="ogg", label="OGG（Vorbis q6）", ext=".ogg",
        args=["-c:a", "libvorbis", "-q:a", "6", "-ar", "44100", "-ac", "2"],
    ),
    "opus": Profile(
        key="opus", label="OPUS（128k）", ext=".opus",
        args=["-c:a", "libopus", "-b:a", "128k", "-ar", "48000", "-ac", "2"],
        note="Opus 固定 48kHz",
    ),
}

DEFAULT_KEY = "mp3_320"


# ---------------------------------------------------------------------------
# WAV 位深
# ---------------------------------------------------------------------------
WAV_DEPTH = {
    "s16le": "pcm_s16le",
    "s24le": "pcm_s24le",
    "s32le": "pcm_s32le",
    "f32le": "pcm_f32le",
}

# 声道
CHANNEL_MODES = {
    -1: None,      # 跟随源
    1: "1",
    2: "2",
}

# 音量归一化滤镜
LOUDNORM_FILTER = "loudnorm=I=-16:TP=-1.5:LRA=11"


def get(key: str) -> Profile:
    return PROFILES.get(key) or PROFILES[DEFAULT_KEY]


def all_profiles() -> list[dict]:
    """给前端用的列表。"""
    return [
        {"key": p.key, "label": p.label, "ext": p.ext, "note": p.note}
        for p in PROFILES.values()
    ]


def build_args(
    key: str,
    *,
    keep_metadata: bool = True,
    volume_normalize: bool = False,
    channels: int = -1,
    wav_bit_depth: str = "s16le",
    sample_rate: str = "source",
) -> list[str]:
    """组合最终参数。

    顺序：profile 基础参数 → 覆盖项（位深/采样率/声道）→ 滤镜 → 元数据
    """
    p = get(key)
    args = p.as_list()

    # WAV 位深覆盖
    if p.ext == ".wav" and wav_bit_depth in WAV_DEPTH:
        codec = WAV_DEPTH[wav_bit_depth]
        # 替换 -c:a 的值
        for i, a in enumerate(args):
            if a == "-c:a" and i + 1 < len(args):
                args[i + 1] = codec
                break

    # 采样率覆盖（仅 MP3 / WAV）：source 时不加 -ar，沿用源采样率；
    # 其它格式（m4a/flac/ogg/opus）的 -ar 保持 profile 原样，不受此参数影响。
    if p.ext in SAMPLE_RATE_EXTS:
        sr = SAMPLE_RATE_CHOICES.get(str(sample_rate))
        if "-ar" in args:
            idx = args.index("-ar")
            del args[idx:idx + 2]
        # MPEG Layer III 最高支持 48 kHz，96 kHz 仅应用于 WAV。
        if p.ext == ".mp3" and sr == "96000":
            sr = "48000"
        if sr:
            args += ["-ar", sr]

    # 声道覆盖（-1 表示跟随源，需删掉原 -ac）
    if channels in CHANNEL_MODES and CHANNEL_MODES[channels] is not None:
        if "-ac" in args:
            idx = args.index("-ac")
            args[idx + 1] = CHANNEL_MODES[channels]
        else:
            args += ["-ac", CHANNEL_MODES[channels]]
    elif channels == -1 and "-ac" in args:
        idx = args.index("-ac")
        del args[idx:idx + 2]

    # 音量归一化
    if volume_normalize:
        args += ["-af", LOUDNORM_FILTER]

    # 元数据
    if not keep_metadata:
        args += ["-map_metadata", "-1"]

    return args
