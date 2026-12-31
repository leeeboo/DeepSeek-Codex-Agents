# Release guide · 发布手册

## 维护者一键发布

正式源为 [leeeboo/DeepSeek-Codex-Agents](https://github.com/leeeboo/DeepSeek-Codex-Agents)。
普通开发只运行本地检查。不要在公开克隆里运行正式命令。脚本未接入 CI 发布、登录启动或监控的自动更新任务。
本地演练读取暂存快照，依赖缺失时 uv 可能下载依赖。它不会访问发布账号、申请正式签名或公证、推送或全局安装。

```sh
./scripts/release.sh
```

正式维护机使用 Apple Silicon、受管理的 Python 3.12、uv、Xcode、XcodeGen、已登录的 gh 和可用的桌面会话。需要现有签名监控、空闲的全局 MCP、上次正式目录中的源码归档、镜像与校验文件。签名团队取自与 GitHub 摘要相符、已验签的上次正式 DMG，兼容本机临时运行开发版的情况。多张证书时在本机环境指定 `DS_SIGN_IDENTITY` 指纹。公证优先使用 `DS_NOTARY_PROFILE` 指定的 notarytool 钥匙串配置。也支持维护机已有的 Apple API 配置。私有文件 `dist/release-auth.path` 仅存仓库外配置文件的绝对路径，权限 0600。脚本只解析其中的 ASC_PRIVATE_KEY_PATH、ASC_KEY_ID 和 ASC_ISSUER_ID，不执行文件，不复制私钥。密钥、密码、令牌和公证配置不入库。

审核版本和差异、提交到无远端的开发 main 后，**仅在明确要求正式发布时**执行一条命令。下方版本为占位符。执行前须确认授权包含提交 Apple、GitHub 写入和本机签名升级。

```sh
./scripts/release.sh --publish vX.Y.Z
```

- 核对仓库 ID、账号、私密漏洞报告、上个 Latest、公开 main 和标签、旧源码树、版本与构建号。已有目标标签、草稿、正式目录或未同步的公开提交都会阻止重复发布。
- 临时仓库仅获取公开历史，从审核索引逐文件生成新树，核对路径、模式与内容。检查锁文件、Ruff、临时安装与卸载、Swift 和离线 Python 测试。Apple、Docker、真实模型或其他专项验收按变更另做。
- 从同一快照签名并检查安装资源。分别提交 App ZIP 和签名 DMG，记录两个任务编号，等待 Accepted 后装订。只读挂载验签并比较应用，再对最终镜像计算 SHA-256。
- 先推公开 main，按提交和分支等候 macOS 检查，再推同一提交的版本标签并等候对应检查。本机安装签名版并验证成功后，创建草稿，只上传 `DeepSeek-Codex-Agents-arm64.dmg` 和 `SHA256SUMS`。逐项核对 GitHub 摘要与大小，转为 Latest。变更说明取自 CHANGELOG 首节。
- 通过匿名更新接口重新下载，检查本机与远端一致。上版签名运行时在临时目录中真实执行发现、下载、验签、挂载和版本判断。把最终部署调用替换为临时应用的原子交换并核对备份，二次检查须返回 current。桌面窗口和真实 MCP 由前面的全局签名升级验证。定时触发、用户偏好和新 Codex 会话需另行核对。
- 结果保留在 `dist/releases/vX.Y.Z-public/`。本机 `release.jsonl` 只记录关键步骤，禁止上传。安装阶段的额外详情见服务数据目录中的 `upgrade-status.json` 和备份。若流程中断，核对已完成步骤后再处理，不自动重试外部写入。可用 notarytool info 查询已登记的 Apple 编号。公开 main 或标签已推进时禁止回退覆盖。若已发布只需复验，不再运行发布命令。

复验当前 Latest 和已安装签名版本时，指定保留的上一版镜像。首发使用本地留存的 v1.3.0 基线。以下示例适用于 v1.4.0 为 Latest 时。

```sh
./scripts/release.sh --verify v1.4.0 --previous v1.3.1
```

## Local source candidate · 本地源码候选

Keep the development repository private. Do not mirror its Git history, branches,
tags or local configuration. Only the reviewed source archive is a candidate for
a new public repository. This process neither publishes nor creates a remote.

1. Review source provenance and [dependency notices](../THIRD_PARTY.md). Check the
   [license](../LICENSE), version in pyproject.toml, uv.lock and monitor/Info.plist,
   monitor build number, changes and supported toolchains. Inspect rate dates.
2. Run the [test suite](../CONTRIBUTING.md). Stage only reviewed files. Check
   `git status --short`, `git diff --cached --check` and the complete staged diff.
3. Run the commands below from the checkout. Packaging reads Git index blobs, never
   working copies, untracked files or commit metadata. The scan rejects unexpected
   paths, non-regular entries, binary data, some credential patterns, personal
   addresses, conversation IDs, inconsistent versions and missing local links.
   Historical acceptance reports, raw receipts and patch examples stay private.
4. Inspect the archive list and checksum. Extract in a new directory and run
   `uv run --frozen python scripts/verify_install.py` and `uv run --frozen ds-agents demo`.
   Repeat on a separate Mac before claiming cross-machine compatibility.

```sh
uv run --frozen python scripts/source_release.py
uv run --frozen python scripts/source_release.py --build
cd dist/releases/deepseek-codex-agents-1.4.0
shasum -a 256 -c SHA256SUMS
tar -tzf deepseek-codex-agents-1.4.0.tar.gz
```

The archive omits .git entirely. The script refuses to overwrite a different existing
candidate. A checksum detects accidental changes and is not a publisher signature.
The scanner supplements human review. Before a separately authorized public launch,
enable private vulnerability reporting, verify owner attribution and use a clean
initial commit with a public author identity. Run hosted CI before tagging a release.
Do not distribute the development app binary. Its updater points to the build checkout.

维护仓库保留原始历史。仅将已审查的源码快照用作独立公开仓库的起点。打包不读取私人归档，不发布，不推送。正式公开、创建远端、打标签与二进制签名分发均为独立操作。发布前复核贡献来源与许可、公开身份、费率、私密漏洞报告渠道、全新 Mac 和托管 CI 实测结果。

## Apple Silicon application and disk image

Build from reviewed, clean inputs on arm64 with the managed CPython 3.12 from uv.
Use a new absolute staging directory and set DS_SIGN_IDENTITY to a local Developer
ID Application certificate fingerprint. Keep signing and notarization credentials
outside the checkout. The build-only commands below never submit to Apple or publish a release.

1. Run `scripts/build_dmg.sh "$STAGE" build`. Inspect DSMonitor.zip for local paths,
   personal content, secrets and unintended dependencies. Check the included notices.
2. With distribution approval, submit that ZIP to Apple using notarytool. After
   acceptance run `xcrun stapler staple "$STAGE/DS 监控.app"` and check Gatekeeper.
3. Run `scripts/build_dmg.sh "$STAGE" image`. Submit the signed DMG separately.
   Staple and validate it, verify its signature, run Gatekeeper's open assessment,
   mount read-only and verify the app and Applications shortcut. Hash the final image.
4. For a maintenance Mac with both components already installed, use
   `./scripts/upgrade.sh all --signed-app "$STAGE/DS 监控.app"`. The local workflow
   reruns the source tests, checks signer and version, deploys the independent
   runtime and compares installed Python modules with this checkout. Inspect the
   backup, login status, fresh Codex tool list and [desktop flow](desktop.md).
   Do not substitute an ad hoc build when testing the signed updater.
