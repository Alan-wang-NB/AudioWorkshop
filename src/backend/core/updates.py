"""Manual GitHub Releases checks. Downloads are verified ZIPs, never executed."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

REPO = "Alan-wang-NB/AudioWorkshop"
RELEASES = "https://github.com/" + REPO + "/releases"
MANIFEST = RELEASES + "/latest/download/latest.json"
MAX_BYTES = 256 * 1024 * 1024
HOSTS = {"github.com", "release-assets.githubusercontent.com",
         "objects.githubusercontent.com", "github-releases.githubusercontent.com"}


class UpdateError(Exception):
    pass


def version_tuple(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,6}(\.[0-9]{1,6}){3}", value):
        raise UpdateError("版本号格式无效，请检查版本配置。")
    return tuple(map(int, value.split(".")))


def validate_url(url):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc.lower() not in HOSTS:
        raise UpdateError("更新地址不在 GitHub 下载域名范围内。")


class GitHubRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url, timeout):
    validate_url(url)
    request = Request(url, headers={"User-Agent": "AudioWorkshop-Updater/1",
                                    "Cache-Control": "no-cache", "Accept-Encoding": "identity"})
    return build_opener(GitHubRedirect()).open(request, timeout=timeout)


def parse_manifest(raw, variant):
    try:
        if len(raw) > 65536:
            raise ValueError
        doc = json.loads(raw)
        if doc["schema"] != 1:
            raise ValueError
        version = doc["version"]
        version_tuple(version)
        asset = doc["packages"][variant]
        size, digest = asset["size"], asset["sha256"]
        if type(size) is not int or not 0 < size <= MAX_BYTES or not re.fullmatch("[a-f0-9]{64}", digest):
            raise ValueError
        name = f"AudioWorkshop-{version}-{variant}.zip"
        if asset["name"] != name or not isinstance(doc["notes"], str):
            raise ValueError
        return dict(version=version, size=size, sha256=digest, name=name, notes=doc["notes"][:1200])
    except (KeyError, ValueError, TypeError, RecursionError) as e:
        raise UpdateError("GitHub 版本清单格式有误，请稍后重试。") from e


class Updater:
    def __init__(self, current, variant, folder):
        self.current = current
        self.variant = variant
        self.folder = Path(folder)
        self.mutex = threading.Lock()
        self.status = {"received": 0, "total": 0}
        self.offer = None

    def check(self):
        self.offer = None
        with fetch(MANIFEST, 12) as r:
            info = parse_manifest(r.read(65537), self.variant)
        available = version_tuple(info["version"]) > version_tuple(self.current)
        ahead = version_tuple(info["version"]) < version_tuple(self.current)
        if available:
            self.offer = info
        return dict(info, available=available, ahead=ahead, current=self.current, variant=self.variant)

    def download(self, version):
        item = self.offer
        if not item or item["version"] != version:
            raise UpdateError("版本信息已变化，请先重新检查更新。")
        url = RELEASES + "/download/v" + version + "/" + item["name"]
        self.folder.mkdir(parents=True, exist_ok=True)
        target = self.folder / item["name"]
        self.status = {"received": 0, "total": item["size"]}
        digest = hashlib.sha256()
        n = 0
        tmp = None
        try:
            with fetch(url, 25) as response, tempfile.NamedTemporaryFile(
                    dir=self.folder, prefix="workshop-", suffix=".part", delete=False) as f:
                tmp = Path(f.name)
                deadline = time.monotonic() + 600
                while chunk := response.read(65536):
                    if time.monotonic() > deadline:
                        raise UpdateError("下载超时，请稍后重试。")
                    n += len(chunk)
                    if n > item["size"]:
                        raise UpdateError("下载大小超过清单记录，已停止。")
                    digest.update(chunk)
                    f.write(chunk)
                    self.status = {"received": n, "total": item["size"]}
            if n != item["size"] or digest.hexdigest() != item["sha256"] or not zipfile.is_zipfile(tmp):
                raise UpdateError("更新包校验失败，临时文件已丢弃，请重试。")
            # Do not overwrite an existing file with unrelated content.
            if target.exists():
                with target.open("rb") as f:
                    if hashlib.file_digest(f, "sha256").hexdigest() != item["sha256"]:
                        raise UpdateError("更新目录已有同名文件且内容不同，请先将它移走。")
            else:
                os.replace(tmp, target)
            return {"path": str(target), "version": version, "sha256": item["sha256"]}
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)

    def handle(self, action, data):
        if not self.mutex.acquire(blocking=False):
            return {"error": "已有更新操作正在进行。"}
        try:
            if action == "check":
                return self.check()
            if action == "download" and isinstance(data, dict):
                return self.download(data.get("version"))
            raise UpdateError("不支持的更新操作。")
        except UpdateError as e:
            return {"error": str(e)}
        except HTTPError as e:
            if e.code == 404:
                return {"error": "GitHub 上暂时找不到正式版或更新文件。"}
            return {"error": f"GitHub 暂时无法访问（HTTP {e.code}），请稍后重试。"}
        except (URLError, TimeoutError, ConnectionError):
            return {"error": "连接 GitHub 失败，请检查网络后重试。"}
        except OSError:
            return {"error": "更新文件读写失败，请检查目录权限和磁盘空间。"}
        finally:
            self.mutex.release()
