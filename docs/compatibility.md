# Compatibility and verification · 兼容性与验证

| Component | Requirements | Verification boundary |
| --- | --- | --- |
| CLI demo | Git, uv, managed CPython 3.12 | Terminal only. No Docker, key or real service required |
| [Signed DMG](desktop.md) | Apple Silicon, macOS 14+, Git and Codex | Bundled CPython 3.12, Keychain host and service. No checkout or uv required |
| Global MCP from source | macOS, Git, uv, Apple command line tools, Clang and a Codex client with local stdio MCP | Installer builds a local Keychain host. Python package metadata permits 3.12–3.14, installer targets 3.12 |
| DS Monitor | macOS 14+, Swift 5.9+ toolchain | Source build uses ad hoc signing. Both distributions support English and Simplified Chinese |
| Python worker tests | Local Docker engine and pinned Python image | No host execution fallback. The project's own pytest suite runs separately |
| Browser and CLI checks | Approved fixed scenarios, local container images and pinned browser runtime where applicable | See [scenarios](v1-guide.md) |
| Swift and Xcode | Full Xcode, selected SDK, registered build or test profile | Some fixtures require XcodeGen. iOS needs an installed simulator runtime |
| L2 supervised UI | Apple Silicon setup with Xcode, XcodeGen at `/opt/homebrew/bin/xcodegen`, active session, separately approved scenario | Real desktop interaction. Never enabled by the demo or CI |
| L3 hosted UI | Independently prepared dedicated Tart VM | Experimental. Unavailable without a verified baseline |

The 1.2.0 preparation host uses Apple Silicon, macOS 27.3.1, uv 0.14.0,
Xcode 27.3, Swift 6.4.4 and XcodeGen 2.49.1. The minimum app target is a build
setting. Other macOS releases, Intel, Windows and Linux are unverified.
A compatible Codex session should discover the tools listed by the
[handshake check](../src/deepseek_agents/doctor.py) after a fresh chat.

## Verification tiers

1. Run the [offline suite](../CONTRIBUTING.md) and clean-home install check. CI also
   builds the app. A clean home reuses host tools and caches.
2. Run opt-in container or Apple checks with the required local dependencies.
   Compiling and simulated UI review do not establish on-device results.
3. On a trusted Mac, verify the installed app, login item, a fresh Codex chat
   and the offline doctor. Avoid exposing private task names or identifiers.
4. Paid provider tests, real native UI and VM work require distinct current
   authorization. Each has its own evidence and cost boundary.

默认测试不需要外发或付费。临时用户目录复用当前 Mac 的工具链，不等同于另一台机器。CI 不调用付费模型，不进行真实桌面操作。专项测试见[开发与复验](../README.zh-CN.md#开发与复验)。
