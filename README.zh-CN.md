# DeepSeek Codex Agents · macOS

[English](README.md) · [兼容性](docs/compatibility.md) · [安全与隐私](SECURITY.md) · [版本变更](CHANGELOG.md)

在 Codex 中由 GPT 规划和审查，明确委派后让 DeepSeek 分工开发。保留原来的登录、主模型和项目目录。每个写任务有独立的 Git 工作区。DS 可以提问、按授权运行测试并修复问题，GPT 负责审查冲突和集成结果。菜单栏可查看进度、等待、用时和费用。

## 许可协议

从 v1.3.1 起，本项目采用 [MIT + No Capture License（MITNC-1.1）](LICENSE)，标识为 `LicenseRef-MITNC-1.1`。这是一份源码可用许可，第 2 节排除了特定使用方，因而不符合 OSI 的开源定义。详见[协议原文](https://github.com/the-shop/mitnc/blob/main/LICENSE)和[第三方许可](THIRD_PARTY.md)。

## 从 DMG 安装

[下载最新版签名 DMG](https://github.com/leeeboo/DeepSeek-Codex-Agents/releases/latest/download/DeepSeek-Codex-Agents-arm64.dmg) · [版本记录与校验文件](https://github.com/leeeboo/DeepSeek-Codex-Agents/releases)

启用自动升级时，打开 **控制中心 → 版本与升级**，填入 `leeeboo/DeepSeek-Codex-Agents`，勾选「每天自动检查并安装新版本」。

Apple 芯片 Mac、macOS 14 及以上。把 **DS 监控** 拖进「应用程序」，从那里打开。在菜单栏 **DS → 控制中心 → 开始** 安装 MCP 并运行离线演示。镜像内含 Python 和运行依赖，无需源码或 uv。若缺少 Git，可从向导启动 Apple 命令行工具安装。

「项目与权限」可查看、添加和撤销项目授权，支持标准、严格确认和只读模式。「版本与升级」可选择本地签名镜像，也可自行设置公开的 GitHub Releases 仓库并启用每日自动更新。默认不连接更新源。详见[安装与升级说明](docs/desktop.md)。

## 先免费体验

需要 Git、[uv](https://docs.astral.sh/uv/) 和 macOS 命令行开发工具。解压后在源码根目录运行。

```sh
uv run --frozen --python 3.12 ds-agents demo
```

首次准备 Python 和依赖可能联网。演示本身不联网，不读钥匙串，无需 Docker，不修改 Codex 配置。两个模拟工作者在临时工程内分别修复加法和乘法，一次向模拟主智能体提问。调度、Git 修改、冲突检查、预览和独立集成都使用真实服务代码。输出中两项均为 `succeeded`，`original_unchanged` 为真，`actual_cny` 为 0。演示结束后删除临时数据，监控中不会留下任务。它不能验证模型质量、API 或原生界面。

## 第一次真实委派

1. 按下方说明安装，打开[菜单栏监控](monitor/README.md)保存共享密钥。在 Codex 新建对话，先只确认工具是否加载。
2. 核对外发范围。模型可收到任务、授权代码、工具结果和诊断，按 DeepSeek API 独立计费。安装不登记业务项目。先只读一个无敏感文件，无需安装容器。
3. 在安装后执行下方命令。创建示例只需一次。首次确认授权后再执行最后一行。

```sh
DATA="$HOME/Library/Application Support/deepseek-codex-agents"
DS="$DATA/venv/bin/ds-agents"
"$DATA/venv/bin/python" scripts/example.py "$DATA/fixture"
"$DS" register demo-read "$DATA/fixture" --allow sample.txt --share-with-deepseek
```

仅在愿意发起真实付费请求时，亲自在新对话中发送以下示例。

> 委派 DS 只读 demo-read 的 sample.txt，返回其中的标签。预算上限估算 ¥0.10，不修改文件，不运行测试。

完成后可用 `"$DS" revoke demo-read` 撤销登记。默认 L1，本机桌面交互和虚拟机执行都需要额外授权。详见[信任边界](docs/security.md)。

## 功能指南

| 用途 | 文档 |
| --- | --- |
| 提问、任务依赖、共享预算与并行集成 | [父子问答](docs/ask-parent.md) · [工作流](docs/workflow.md) · [集成](docs/integration.md) |
| 费用与故障 | [模型核验](docs/verification.md) · [面板与恢复](docs/recovery.md) · [排错](docs/troubleshooting.md) |
| 通用任务 | [浏览器与命令行](docs/v1-guide.md) · [多语言示例](examples/languages/README.md) |
| Apple 应用 | [Swift 与 Xcode](docs/apple.md) · [回归检查](docs/v1.0.1.md) · [本机监督](docs/v1.1.md) · [实验性虚拟机](docs/hosted-ui.md) |
| 开发与维护 | [架构](docs/architecture.md) · [监控](monitor/README.md) · [参与贡献](CONTRIBUTING.md) · [许可](LICENSE) |

## 从源码在另一台 Mac 安装

需要 macOS、Xcode 命令行工具、Git 和 [uv](https://docs.astral.sh/uv/)。工作者要在容器内运行 Python 项目测试时还需要本机 Docker Desktop 或 OrbStack。安装器会使用 uv 管理的 Python 3.12、锁定依赖和独立虚拟环境。先进入解压后的项目根目录。

```bash
# 若缺少 uv，可先运行 brew install uv
./scripts/install.sh
DATA="$HOME/Library/Application Support/deepseek-codex-agents"
DS="$DATA/venv/bin/ds-agents"
# 若已安装 Codex CLI，可再运行 codex mcp get deepseek_agents
```

安装器先备份，再为 `~/.codex/config.toml` 和 `~/.codex/AGENTS.md` 添加带边界标记的区块，安装 `~/.codex/skills/deepseek-delegation`。不切换 Provider，不修改登录，不需要 OpenAI API Key。支持 `CODEX_HOME`、`DS_AGENTS_HOME` 的绝对路径覆盖。服务安装到用户数据目录，移走源码后仍能运行。项目中不用放置 MCP、Skill 或配置文件。

### 多服务商

v1.4 起在 **DS → 控制中心 → 服务商** 管理地址、独立密钥、模型和人民币单价。DeepSeek 官方配置默认保留。详见[服务商设置与授权](docs/desktop.md#providers)。本地模型同样需要明确委派，只有提供工具调用、模型身份与用量的兼容服务才能完成受审核的任务。

### 凭据与检查

从 MCP 1.1.1 和 DS 监控 1.1.2 起，两端使用同一个本机钥匙串条目。打开 **DS → 控制中心 → 服务商 → DeepSeek → 管理密钥** 保存一次即可。[监控使用说明](monitor/README.md#手动验证-deepseek-api)包含轮换、删除和验证流程。若已用监控 1.1.1 存入密钥，直接沿用原条目，不需要重新输入。首次升级请新开 Codex 对话以加载新版服务。之后更换密钥无需重启，在两端的下一次请求生效，已经发出的请求不会被撤回。

共享条目是本机通用密码，服务为 `local.codex.deepseek.monitor.health`，账户为 `api`。如未安装监控，可通过「钥匙串访问」管理同一条目。安装器用 Clang 和 uv 的 CPython 3.12 动态库生成本地签名的 `venv/bin/ds-keychain-host`。它只运行安装目录内的 MCP 和 doctor 入口，不提供任意脚本执行或输出密钥的接口。首次读取或签名改变时 macOS 可能要求授权，请核对申请者为本机安装的 ds-keychain-host 或 DS 升级中心。无需授权通用 Python 或 security。有关系统授权的说明见 [Apple 钥匙串访问控制](https://developer.apple.com/documentation/security/access-control-lists)。

服务不会回退到 `DEEPSEEK_API_KEY`、`api-key` 文件或旧的 `deepseek-codex-agents` 条目。旧版明文 `set-key` 命令已停用。升级不会清理其他项目可能使用的环境变量或文件。仅有旧凭据时，请先在监控中保存共享密钥，再升级 MCP。找不到条目或被拒绝访问时不发送请求。密钥可用不构成委派或外发授权。

```bash
"$DS" doctor                  # 离线检查注册、共享条目是否存在及 MCP 握手，不读取密钥内容
"$DS" doctor --online         # 读取共享密钥，向当前服务商 GET /models 请求一次，不生成内容
```

`doctor` 的 `ok` 覆盖核心服务，测试容器的可用性单独见 `container_tests`。只读分析和写补丁不需要 Docker。需要跑 Python 测试时提前准备固定镜像，服务本身禁止自动拉取。

```bash
docker pull python@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
```

### 可选的写入与测试授权

全局注册仅做一次。**新仓库首次使用要单独确认允许外发哪些路径。** 这是保存在本地的项目白名单，不会写入该仓库。先检查范围内的内容，文件名与内容扫描无法识别所有私人信息。仅支持已提交过的 Git 仓库根目录。以下命令使用前面设置的 `DS` 和 `DATA`。

```bash
# 若已创建 fixture 则跳过下一行。只有明确同意写入和测试后才登记 ds-demo
"$DATA/venv/bin/python" scripts/example.py "$DATA/fixture"
"$DS" register ds-demo "$DATA/fixture" --allow sample.txt alpha beta gamma \
  --share-with-deepseek --allow-write --allow-tests

# 业务仓库只读示范。在目标 Git 根目录执行，按实际情况缩小范围
"$DS" register my-lib "$PWD" --allow src/parser tests/parser --share-with-deepseek
"$DS" projects
```

只读为默认值。授予项目写权限需要 `--allow-write`，本次任务还需 `mode="write"`。Apple 写任务必须用 `write_paths` 指定可写范围，其他任务省略时采用 `allowed_paths`。测试需要项目 `--allow-tests` 和任务 `run_tests=true`。Python 默认使用固定 unittest 容器。原生构建另需 `--allow-build` 和 Apple 配置。只编译用 `run_build=true`，运行 Apple 测试会同时编译。不开放任意命令或临时安装依赖。

更改已有项目范围前，先完成结果审核和清理。`"$DS" revoke my-lib` 会请求取消活动任务并移除项目授权，保留历史、补丁和工作区。随后可按新的授权范围重新注册。未提交改动默认会使任务失败。只有用户明确同意忽略本地改动，才让 GPT 传 `use_head=true`。

### 日常使用

```bash
"$DS" jobs
"$DS" usage
"$DS" status JOB_ID
"$DS" cancel JOB_ID
```

用本地 `config.toml` 调整默认模型、价格、并发和限额，参考 [配置样本](config.example.toml)。默认并行 3 项，每项上限估算 ¥0.20，UTC 日上限估算 ¥0.90。按高峰价保守预留，结果根据 API 返回的 token 统计结算。超时、取消、异常断线可能留有未结算预留。账单以供应商实际记录为准。不同数据目录的限额互相独立。

### 升级与卸载

监控 App 1.1.0 起可直接从菜单栏 **DS → 控制中心 → 版本与升级** 查看两个已安装版本、分别升级或全部升级。窗口会实时显示步骤、测试进度、验证与回滚结果。更新监控自身时，升级中心独立运行。详见 [监控升级中心](monitor/README.md#版本与升级)。

已有全局安装时，在 Finder 中双击 [一键升级.command](scripts/一键升级.command) 升级两个组件，或单独选择 [仅升级 MCP](scripts/仅升级%20MCP.command) 和 [仅升级监控](scripts/仅升级监控.command)。终端中可在项目根目录执行对应命令。

```sh
./scripts/upgrade.sh mcp       # 只升级服务、Skill 和全局委派规则
./scripts/upgrade.sh monitor   # 只升级 /Applications/DS 监控.app
./scripts/upgrade.sh all       # 一起升级，省略 all 效果相同
```

使用当前工作区源码。先检查本地改动，保持 Mac 已登录且桌面解锁，升级期间不要启动新任务。首次安装仍按上方安装说明及 [监控构建说明](monitor/README.md) 操作。脚本不会请求 DeepSeek、安装测试镜像或自动授权。首次准备工具链和依赖可能需要联网。

- **MCP** 会检查活动任务与集成复验，运行 Ruff 和默认离线 Python 测试，预览变更、备份、重建独立运行环境。切换后用全局 `ds-agents doctor` 核对凭据可用性、注册、Skill、规则和握手，并比对安装副本和源码。升级仅检查共享条目的元数据，不联网验证密钥。完成后在新 Codex 对话中核对工具加载。
- **监控** 会运行 Swift 测试、构建验签，备份已有应用并原子替换。正式版会短暂打开面板，检查账本读取、菜单栏开合、刷新、可用任务详情和原有的登录启动状态，最后恢复升级前的运行状态。监控单独升级无需 uv，也不重启 MCP。
- **失败处理**。测试或准备失败时保留原安装。切换或验证报错时自动恢复本次已切换的组件，联合升级一起回滚。脚本遇到并发编辑会保留用户修改并报告冲突。强制结束进程、断电或回滚本身失败时，先检查输出的备份路径和实际安装状态。

本机私有备份保存在 `$DATA/backups/`。本次 `upgrade-*/` 下按组件保留配置、项目登记、SQLite 一致性快照或监控 App。安装器另行保存原虚拟环境、Codex 托管配置及 Skill，成功升级后可用 `./scripts/maintenance.sh rollback` 恢复上一个 MCP 版本。自动回滚不会用快照覆盖实时账本。请勿分享备份。离线检查不覆盖 Docker、Apple 工程、真实模型和 Codex GUI 端到端验收。

卸载 MCP 执行 `./scripts/uninstall.sh`，然后新开对话。它移除本服务的 MCP 区块、委派规则和托管的 Skill 文件，保留虚拟环境、配置、凭据、任务历史、补丁与工作区。

可选的本机插件由 `scripts/package_plugin.py` 生成，适合在独立 Codex 配置目录验证，见[架构说明](docs/architecture.md)。不要与普通安装重复启用。

## 开发与复验

```bash
uv sync --frozen --python 3.12
uv run --frozen ruff check src scripts tests
uv run --frozen pytest -q -m 'not live and not docker and not apple'
swift test --package-path monitor -j 2
# 仅验证 Swift 和 Xcode，需要完整 Xcode、XcodeGen、可用的 iOS 模拟器运行时
uv run --frozen pytest -q -m apple
# 安装离线运行器并启动 Docker 后，指定已校验的浏览器驱动
export DS_TEST_CORE="$HOME/Library/Application Support/deepseek-codex-agents/playwright-core-1.66.1.tgz"
# 同时具备 Apple 环境时验证完整的非付费套件
uv run --frozen pytest -q -m 'not live'
# 两项真实测试分别显式启用，可能计费，只创建临时合成仓库
DS_LIVE_TEST=1 uv run --frozen pytest -qs tests/test_live.py::test_live_read
DS_LIVE_BATCH=1 uv run --frozen pytest -qs tests/test_live.py::test_live_batch
```

真实测试使用新建的隔离数据目录，通过已安装的 MCP 使用共享钥匙串，不转发环境变量。批量测试需要 Docker。测试不会将当前项目源代码发往 DeepSeek。
