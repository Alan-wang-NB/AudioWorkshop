# 公共 KGG 密钥库

这是音频工坊的公开酷狗 `.kgg` ekey 仓库，供已安装的客户端匿名读取。

## 文件

- `kugou-keys.json`：`audio_hash -> ekey` 的最终可用密钥库，客户端只读此文件。
- `latest.json`：条数、更新时间、`kugou-keys.json` 的 SHA-256。
- `seed.json`：维护者控制的初始密钥，优先级高于自动汇总。
- `inbox/*.json`：客户端提交的密钥分片。每份分片只包含本机新发现、公共库还没有的 ekey。
- `tools/validate_submission.py`：不依赖第三方库的 ekey 校验器（检查 32 位 audio hash，验证 ekey 可解出主密钥）。
- `tools/aggregate.py`：把 `seed.json`、现有库和 `inbox/*.json` 合并成最终库并生成 `latest.json`。

## 客户端读取

客户端从以下地址匿名下载（无需 GitHub 登录）：

```text
https://raw.githubusercontent.com/Alan-wang-NB/AudioWorkshop/main/keys/latest.json
https://raw.githubusercontent.com/Alan-wang-NB/AudioWorkshop/main/keys/kugou-keys.json
```

下载后客户端会核对 `count`、`sha256`，并逐条验证 ekey 能否解出主密钥，再合并到本机 `data/ekeys.json`。本机已有密钥优先保留，不会被远端覆盖。

## 公共提交

安装音频工坊的 1.0.0.14 及以上版本，在「偏好设置 → 加密音乐密钥库」点“上传新密钥到公共库”。软件只提交本机新发现、公共库里还没有的密钥，并打开 GitHub 新建文件页；确认后会创建一个只含 `keys/inbox/aw-<device>-<time>.json` 的 PR。

- 上传者只需登录自己的 GitHub 账号，客户端内不保存任何 GitHub Token。
- `keys-pr.yml` 在受信任的 base 分支代码上校验 PR：只允许**新增** `keys/inbox/*.json`，拒绝任何代码、工作流或其他路径改动，不执行 PR 中的代码。工作流使用只读的 `pull_request` 事件；首次贡献者提交 PR 时，GitHub 可能要求维护者先批准运行工作流。
- 校验通过后由维护者在 GitHub 上合并（公共只读 Token 不具备写权限）。
- 合并进 `main` 后，`keys-publish.yml` 自动汇总并更新 `kugou-keys.json` 与 `latest.json`，所有客户端下次“更新网络密钥”或下次启动时即可拿到。

## 合并规则

1. 只接受能解出主密钥的 ekey，audio hash 必须为 32 位十六进制。
2. `seed.json` 由维护者维护，冲突时优先。
3. 同一个 audio hash 在 inbox 中重复出现时保留已有有效值，不被后来的分片覆盖；如确需纠正，由维护者修改 `seed.json` 或最终库后重新运行汇总。
4. 读取/合并全程不执行密钥内容，只当数据校验。
