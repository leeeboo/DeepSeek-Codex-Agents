# DS Control Center · DS 控制中心

## Setup

1. Use an Apple Silicon Mac running macOS 14 or newer, with Codex and a writable
   Applications folder. Drag **DS 监控.app** into Applications without renaming it,
   eject the disk and launch the installed copy. On first use the control center
   opens automatically. Reopen it from the **DS** menu bar button. Choose System,
   简体中文 or English in the language picker.
2. Under **Setup**, install Apple's command line tools if needed, then select
   **Install MCP**. This installs a private runtime and merges only managed
   sections of the default Codex configuration, delegation rules and skill.
   Keep custom Codex or data roots on the [source workflow](../README.md).
   Run **Offline demo** for a local exercise using simulated responses. Open a
   new Codex conversation to see the tools.
3. **Manage key** stores one local Keychain item for the app and service. An
   older ad hoc build may have a different Keychain identity. Check the requesting
   program before allowing access. **Verify API** makes a separate authenticated
   network request. Setup, demo and upgrades never request completions.
4. **Permissions** lists grants and their scope. Select the exact Git root, enter
   shareable relative paths one per line and review the confirmation. Start with a
   small non-sensitive file. Each change resets consent. New grants default to
   read-only L1. Worktree writes, builds and tests need additional permission.
   Use the CLI for advanced profiles, local-only build inputs, pinned scenarios
   and separately authorized L2 or L3. Revocation preserves past results.
5. **Uninstall MCP** removes managed registration, rules and skill. It leaves
   the app, runtime, grant records, Keychain, backups and history in place.
   Quit the monitor before removing the app itself.

## 本机保护

安装包只使用默认的 Codex 和服务数据目录。安装会先备份。检测到同名非托管配置、已手改的托管 Skill 或活动任务时，请先处理冲突。安装和项目登记均不会启动模型任务。修改或撤销授权前请等待当前任务及集成结束。撤销不会撤回已经发出的内容，卸载服务不等于撤销项目。

- **标准** 保持原有的明确委派、项目授权和默认 L1。提及 DS 或查看面板都不会触发任务。
- **严格确认** 在标准规则之上，每次新建批次和恢复都需要本机再次确认。核对项目、模型、允许外发和写入的范围、测试权限与预算。默认拒绝，40 秒无响应也拒绝。批准只适用于本次请求。
- **只读** 拒绝新建或恢复写入、编译、测试任务，阻止应用补丁和启动集成复验。仍允许在已明确委派时，将已登记的只读范围发给模型。需要停止外发时应撤销登记。
- 保护模式对本机 MCP 生效。CLI 和本地管理文件仍由当前 macOS 用户控制。模式不替代操作系统账号隔离。详见[信任边界](security.md)。

## Updates · 升级

Choose **Updates** and a component to install a local signed DMG. A same-version
image can repair an installation. For optional online updates enter a public
`owner/repo`, then choose **Check & install** or opt in to daily checks. Changing
the repository turns automatic updates off. The monitor checks on launch and
hourly while running, at most once per 24 hours for scheduled attempts. Leave the
repository empty to keep update checks offline. No GitHub account or token is used.

The source must expose the latest stable release with a three-part numeric tag
(optional leading v) and an asset named `DeepSeek-Codex-Agents-arm64.dmg`.
Only GitHub release hosts are allowed. The updater checks the Developer ID team
and bundle identities, Gatekeeper assessment of the disk image, embedded
application signature, expected version and installed component versions.
Automatic updates require a newer component and prevent downgrades. MCP upgrades
need an idle service. Monitor replacement requires a writable Applications
directory and an active, unlocked desktop for the window test. Review the local
progress record after an interruption. Keep the original backup until verification.

本地升级可单独选择 MCP、监控或全部。远程检查仅按已配置的公开仓库查找正式版本，不携带 DeepSeek 密钥、账本或项目文件。未设置更新源时可继续使用本地签名 DMG。自动更新默认关闭，开启后发现新版会尝试安装。任务占用或检查未通过时请查看最近结果。安装阶段失败会尝试回滚，回滚失败时先检查备份和实际版本。

源码开发版仍走本机源码测试与构建流程。正式签名版使用内置运行时做离线演示和安装验证，不要求终端或开发目录。开发版和签名版切换可能触发新的系统凭据许可提示。
