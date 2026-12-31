# Security policy · 安全策略

The current 1.4.x line is the maintenance target. The project is for a trusted macOS
account and trusted Codex client. Keep your OS, tools and dependencies current.

## Reporting privately

Use **Security → Report a vulnerability** on the official repository when enabled.
For an unpublished checkout or if that option is unavailable, contact the maintainer
privately through the channel that supplied the source. Do not open a public issue
with exploit details. Send versions, the affected boundary, impact and a minimal
synthetic reproduction. Never attach secrets, local logs, databases or private code.

## Trust boundaries

- Only the user's current explicit delegation may start or resume live work. The MCP
  checks the supplied phrase, but cannot independently authenticate its origin.
  Local processes running as you are part of the trust boundary.
- Project registration covers specific paths for DeepSeek. Each additional provider
  needs separate project approval. Check the active destination, file content
  and possible diagnostics first. An allowlist or secret scanner may miss private data.
  No environment or plaintext credential fallback is supported.
- Treat repository content, patches, model output and tool responses as untrusted.
  Review before integration. Worktrees separate changes. Code execution needs its
  own protection. L1 is the default. L2 uses a real desktop and requires project
  opt-in, explicit per-run consent and review of the exact inputs. L3 is experimental
  and requires a separately provisioned VM. Never silently fall back between levels.
- Estimated caps apply to one data directory. Errors may leave pending reservations.
  Check the provider bill before retrying. Disable a suspect MCP with
  `./scripts/maintenance.sh disable`, stop active work and revoke exposed API keys
  with the provider. Removing a local Keychain item only removes local access.

## 私下报告

公开仓库开启私密漏洞报告后，请通过 Security 页提交。尚未公开或入口不可用时，请通过取得源码的原渠道私下联系维护者。不要在公开 Issue 披露漏洞细节。只提供版本、影响、权限边界和无敏感信息的复现步骤。请勿提供密钥、业务资料或真实日志。详见[权限边界](docs/security.md)与[分级执行](docs/v1.1.md)。

## Desktop distribution

The signed build uses a dedicated Keychain host at a fixed account-relative path.
The service checks current local policy at admission and resume. The strict prompt
is an additional local gate. The MCP cannot independently establish the provenance
of a quoted user message. Keep the client and current macOS account trusted.
Automatic updates are off by default. Enabling them permits checks against the
specified public repository and installation of matching signed releases.
See [desktop controls](docs/desktop.md) for scope, network behavior and recovery.
