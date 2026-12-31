# DeepSeek Codex Agents for macOS

[简体中文](README.zh-CN.md) · [Compatibility](docs/compatibility.md) · [Security](SECURITY.md) · [Changes](CHANGELOG.md)

Keep GPT in charge in Codex. Explicitly delegate selected tasks to DeepSeek workers
that can edit files, run approved checks, ask their parent for decisions and repair
failures. Inspect changes in separate Git worktrees before integrating them.
The optional **DS 监控** menu bar app shows progress, questions, elapsed time and estimated cost.

## License

Starting with v1.3.1, this project uses the [MIT + No Capture License (MITNC-1.1)](LICENSE)
(`LicenseRef-MITNC-1.1`). This source-available license excludes certain parties
under Section 2 and falls outside the OSI Open Source Definition. See the
[upstream license](https://github.com/the-shop/mitnc/blob/main/LICENSE) and
[third-party notices](THIRD_PARTY.md).

## Install from a signed DMG

[Download the latest signed DMG](https://github.com/leeeboo/DeepSeek-Codex-Agents/releases/latest/download/DeepSeek-Codex-Agents-arm64.dmg) · [Releases and checksums](https://github.com/leeeboo/DeepSeek-Codex-Agents/releases)

For automatic updates, open **Control Center → Updates**, enter
`leeeboo/DeepSeek-Codex-Agents` and enable **Automatically check and install daily**.

On Apple Silicon with macOS 14 or later, drag **DS 监控** to Applications and open it
there. Select **DS → Control Center → Setup**. Install the MCP service, run the
offline demo, then optionally configure the shared Keychain item. If Git is missing,
the setup screen offers Apple's command line tools installer. The image contains
Python and runtime dependencies. No source checkout or uv is needed.

**Permissions** lists existing grants and supports adding a scoped L1 project
or revoking a grant. **Updates** accepts signed images and offers optional daily
updates from a public GitHub Releases repository. No repository is configured by default.
See [setup and updates](docs/desktop.md) for safeguards and limitations.

## Try it without a key

From the extracted source directory on a Mac with Git, command line developer tools
and [uv](https://docs.astral.sh/uv/), run this command.

```sh
uv run --frozen --python 3.12 ds-agents demo
```

Initial dependency setup can use the network. The demo itself runs offline, with no
Codex configuration changes, Keychain access, Docker or account. Model responses,
the parent decision and token usage are scripted. Two concurrent jobs edit real
temporary worktrees. The service checks conflicts, previews the combined diff,
integrates in a separate directory and checks both edits against expected contents.
The temporary ledger and repository disappear on exit.

```text
sum.py       read → ask parent → apply patch → succeeded
product.py   read → apply patch              → succeeded
integration  2 files · 0 conflicts · originals unchanged · ¥0 charged
```

## How live work runs

```mermaid
flowchart LR
  U[User] -->|Explicit delegation| G[GPT in Codex]
  G --> M[Local MCP scheduler]
  M --> A[Worker A]
  M --> B[Worker B]
  A -->|Question| G
  A --> P[Isolated patches]
  B --> P
  P -->|Review and verify| G
  M --> L[Local ledger]
  L --> D[DS Monitor]
```

The service supports shared budget limits, dependent jobs, model selection, opt-in
artifact handoff, interruption and explicit resume. L1 is the default. Testing real
native windows requires separate L2 consent, a registered scenario and GPT review.
L3 requires an explicitly configured VM. See [execution levels](docs/v1.1.md).

## Install from source

Use a trusted checkout. Inspect the installer and [managed rules](AGENTS.example.md).
The installer backs up existing files, adds marked blocks to the user's Codex config
and instructions and installs the explicit-only skill. It keeps the current login
and main model. No project is automatically registered.

```sh
uv python install 3.12
./scripts/install.sh
DATA="$HOME/Library/Application Support/deepseek-codex-agents"
DS="$DATA/venv/bin/ds-agents"
"$DS" demo
```

For a first local build of the optional monitor, use macOS 14+ and Swift 5.9+.
Run the following only when the destination does not exist and Applications is writable.

```sh
./monitor/build.sh "/Applications/DS 监控.app"
open "/Applications/DS 监控.app"
```

In v1.4 use **Providers** to add an OpenAI-compatible endpoint, local model server or relay. Select its models, set CNY pricing and explicitly approve each project before switching. See [provider setup](docs/desktop.md#providers).

In **DS → Control Center → Providers → DeepSeek → Manage key**, store a DeepSeek key in the shared local
Keychain item. Without the app, use Keychain Access with service
`local.codex.deepseek.monitor.health` and account `api`. The service never falls back
to an environment variable. Run `"$DS" doctor` for offline checks. A missing credential
makes the live readiness check fail even when the demo works. Open a fresh Codex chat
to discover the tools. Local builds have ad hoc signatures and use the source checkout
for upgrades. Keep that directory. See the [monitor guide](monitor/README.md).

## First real task · optional and billable

DeepSeek charges separately. A task can send its prompt, approved file contents,
tool results and diagnostics to DeepSeek. Review the scope first. Create a synthetic
fixture once and register only the label file if you consent to sharing it.

```sh
"$DATA/venv/bin/python" scripts/example.py "$DATA/fixture"
"$DS" register demo-read "$DATA/fixture" --allow sample.txt --share-with-deepseek
```

Send this in a new Codex chat **only if you want a paid call**.

> Delegate to DS. Read only sample.txt in demo-read and report its label. Limit the estimated cost to CNY 0.10. No edits or tests.

Afterwards, revoke access with `"$DS" revoke demo-read`. The default estimates
are CNY 0.20 per job and 0.90 per UTC day per data directory. Check the model and
price date in [the example](config.example.toml) against your provider before use.
Actual billing can differ. Review pending reservations before retrying failed work.

## Upgrade and uninstall

Review local changes first. With no active jobs or verifications, use
`./scripts/upgrade.sh mcp`, `./scripts/upgrade.sh monitor` or `./scripts/upgrade.sh all`
for installed components. Each runs tests, backs up the installation, verifies the
result and attempts rollback on failure. For a manual MCP rollback use
`./scripts/maintenance.sh rollback` after checking the automatic rollback result.

Run `./scripts/uninstall.sh` and start a fresh chat to remove the managed registration,
rules and skill. Local data, worktrees, credentials and runtime are retained. Quit
the monitor and disable launch at login before removing its app bundle. A shared
Keychain deletion affects both components.

## Development and support

- [Compatibility and test tiers](docs/compatibility.md) · [Contributing](CONTRIBUTING.md) · [Private security reports](SECURITY.md)
- [Chinese operations guide](README.zh-CN.md) · [Workflows](docs/workflow.md) · [Multi-language fixtures](examples/languages/README.md)
- [Source packaging](docs/release.md) · [Dependency inventory](THIRD_PARTY.md) · [MITNC-1.1](LICENSE)

Independent project. The service trusts the local user and Codex client. It cannot independently prove who authored a delegation phrase.
