# Changelog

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
