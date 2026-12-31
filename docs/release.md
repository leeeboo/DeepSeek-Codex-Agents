# Local source release · 本地源码候选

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
cd dist/releases/deepseek-codex-agents-1.3.1
shasum -a 256 -c SHA256SUMS
tar -tzf deepseek-codex-agents-1.3.1.tar.gz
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
outside the checkout. No release script publishes or submits the package.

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
