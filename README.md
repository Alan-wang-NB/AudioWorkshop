# 音频工坊

Windows 本地音频批量转换工具。支持 MP3、FLAC、WAV、M4A、OGG、Opus 共六类输出、十种预设。可设置声道、音量归一化和 WAV 位深，支持深浅主题、批量导入、进度查看和取消任务。

## 下载和运行

[下载最新正式版](https://github.com/Alan-wang-NB/AudioWorkshop/releases/latest)

- **windows.zip** 是可独立部署的公开源码版。准备 Windows 10/11、[Python 3.11 或更高版本](https://www.python.org/downloads/windows/) 和 [FFmpeg](https://ffmpeg.org/download.html)。将 ffmpeg.exe 放入 vendor/ffmpeg 目录或加入 PATH。解压完整目录，双击 Start.cmd。应用在本机浏览器打开，退出时关闭命令行窗口。也可把 Python 放在 runtime/python.exe。
- **desktop.zip** 是已支持在线更新的桌面版专用补丁，需要已有桌面程序和运行环境。退出程序，备份原目录，将补丁中的 src 和 build 合并到原目录并替换同名文件。请勿直接运行补丁中的单个文件。
- **latest.json** 供应用查询版本和校验文件使用，无需手动下载。

输入为用户有权处理的普通本地音频。实际支持范围由 FFmpeg 构建决定。仓库不含媒体文件、账户信息、平台专用组件、桌面宿主、第三方运行时或 FFmpeg 二进制文件。

## 更新

在「关于」中点「检查更新」。检测到新版后点「下载更新」。软件只从本仓库最新正式版获取清单和对应的版本包，核对长度和 SHA-256 后保存在数据目录的 updates 子目录。更新包不自动执行。下载校验可发现文件损坏，无法替代发布者签名。

公开版安装更新时先退出，在新文件夹中解压 windows 包。按需复制旧版 data/settings.json 和本地运行时。保留旧版直到确认能正常启动。请勿将音频、设置、日志或证书提交到 Git。

## 发布新版

在本仓库维护代码，先用 GitHub CLI 登录有发布权限的账号。版本号采用四段数字。

1. 修改代码。将 build/version.json 中的 version 和 build 递增，例如 1.0.0.14 和 14。
2. 执行 `python -B tools/release.py --notes "此次更新说明"`。测试通过后在 dist 下检查两个 ZIP 和 latest.json。
3. 检查 `git status`，提交审核过的文件并推送到 main。新增源文件需同时维护 .gitignore 和 tools/release.py 白名单。
4. 执行 `python -B tools/release.py --notes "此次更新说明" --publish`。脚本确认工作区干净且与远程 main 一致，上传草稿附件后发布正式版。如果 gh 不在 PATH，可追加 `--gh "GitHub CLI 的完整路径"`。
5. 从旧版本实测检查和下载。请勿覆盖已发布的同版本包，修复请递增版本号。

桌面补丁只包含前端、版本文件、更新模块、队列和预设。若要替换桌面宿主或第三方运行时，请另行构建匹配的安装程序。

## 公共 KGG 密钥库

`keys/` 是公开的酷狗 `.kgg` ekey 密钥分片仓库。完整版客户端启动时会自动扫描本机酷狗数据库并把新密钥合并到本机 `data/ekeys.json`，也可以匿名从 `keys/latest.json`、`keys/kugou-keys.json` 拉取公共库更新。

安装了 1.0.0.14 及以上完整版的用户，可以在「偏好设置 → 加密音乐密钥库」里点“上传新密钥到公共库”。客户端只生成 `keys/inbox/aw-<设备>-<时间>.json` 分片并打开 GitHub 新建文件页，由上传者登录自己的 GitHub 账号确认提交；仓库内不存放任何 Token。`keys-pr.yml` 用只读 Token 校验纯密钥分片 PR，校验通过后由维护者合并；合并后 `keys-publish.yml` 自动汇总成客户端读取的最终库。规则和文件说明见 [keys/README.md](keys/README.md)。

## 隐私

转换在本机运行。仅手动检查和下载更新时由更新模块连接 GitHub。不要将本地服务转发到公网。
