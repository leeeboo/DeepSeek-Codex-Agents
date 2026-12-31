# Changelog

## 1.4.0 · 多服务商与菜单栏修复 / Provider profiles and menu bar fix

- 在控制中心管理 DeepSeek、OpenAI 兼容中转和本地模型。可自定义 API 地址、获取模型列表、选择默认模型并设置单价。各服务商使用独立钥匙串条目，监控与 MCP 共享配置。
- 保留既有配置、账本和共享预算。切换服务商不会转移项目授权，仍须明确委派。活动任务期间锁定配置。
- 修复菜单栏监控重开时停在设置页或任务详情的问题。每次打开回到「全部」列表顶部并清空搜索，面板内刷新保留当前页面。

- Manage DeepSeek, OpenAI-compatible gateways and local models in Control Center. Set an API base URL, fetch models and configure defaults and prices. The monitor and MCP share settings with a separate Keychain item per provider.
- Existing settings, history and shared budgets are preserved. Switching providers does not transfer project approvals. Explicit delegation is still required. Active tasks lock provider settings.
- Reopening the menu bar monitor now returns to the top of All and clears the previous search. Refreshing an open panel keeps your current view.

## 1.3.1 · License update

- Adopt [MITNC-1.1](LICENSE) for the project and its distribution metadata.
  Earlier packages retain their original license files. Third-party licenses are unchanged.
- 项目源码和安装包改用 MITNC-1.1。旧版交付包与第三方许可保持原样。

## 1.3.0 · macOS distribution

- Added an arm64 DMG build with a relocatable CPython runtime and dedicated Keychain host.
- Added bilingual setup, offline demo, registration and revocation, strict per-batch
  confirmation and read-only restrictions. GPT still requires explicit delegation.
- Added signed local upgrades and an optional daily release check with signer,
  Gatekeeper, version, idle state, backup and rollback checks.
- 新增图形化安装、项目授权、委派保护、中英文切换和签名镜像升级。保留源码安装与独立升级。

## 1.2.0 · Local source candidate

- Fixed intermittent L2 review rejection when a valid SHA-256 contains a run of digits.
  Commands must exactly match the inspected input. Ordinary answers retain sensitive-data checks.
- Added `ds-agents demo` with disposable Git worktrees, two scripted workers, a parent
  decision, conflict inspection and isolated integration. No network or credential required.
- Added a clean-home installation check, source-only packaging and macOS CI definition.
  Both components now report 1.2.0. No live project grants or data migrations are needed.
- 新增无密钥演示、干净安装验收、中英指南与独立源码包。修复合法审批摘要误判，保持默认 L1 和明确委派。

## 1.1 series

Supervised native interaction, shared Keychain, menu bar history, local upgrades and rollback.

## 1.0 series

Fixed browser and CLI scenarios, regression checks, native controls and experimental VM support.

## 0.x series

Scoped workspaces, Apple builds, parent questions, patch integration, workflows, budgets,
recovery, the dashboard and verification receipts.
