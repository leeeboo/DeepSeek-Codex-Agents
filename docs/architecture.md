# 架构和兼容性

## 本机验证与技术选择

历史验证使用 Apple Silicon、macOS 和支持本机 stdio MCP 的 Codex 客户端。服务不切换 Provider 或登录。具体环境要求见[兼容性矩阵](compatibility.md)。

- [Codex 官方 MCP 手册](https://developers.openai.com/codex/mcp/) 描述了 stdio、环境变量、工作目录和超时。默认启动 10 秒、工具 60 秒。本服务显式设为 20 秒和 60 秒。一次 GUI 探针使用独立的 3 秒超时。未配置 cwd 时，该次探针收到项目对话的工作目录。服务始终用白名单里的绝对路径，避免把客户端目录当成授权。
- 核对了 [Codex GitHub 配置结构](https://github.com/openai/codex/blob/main/codex-rs/core/config.schema.json)（文件对象 `2dcbc80c`）和 [stdio 客户端](https://github.com/openai/codex/blob/main/codex-rs/rmcp-client/src/rmcp_client.rs)（文件对象 `20dc9f68`）。前者的 WireApi 只列出 responses，后者传递 cwd 和 env_vars。公开 main 分支与本机发行版分别验证，未假定两者完全一致。
- DeepSeek 已提供 [Responses API](https://api-docs.deepseek.com/zh-cn/guides/responses_api/) 和 [Codex 接入指南](https://api-docs.deepseek.com/zh-cn/quick_start/agent_integrations/codex/)。本机独立 CLI 通过本地适配器接收过真实 `/responses` 流式响应。适配器只发送固定无敏感输入，未转发 CLI 的主提示、工具或仓库。CLI 正常退出，输出未精确复现探针短语。未验证 CLI 直接直连的完整编程循环。未运行修改默认 Provider 的供应商安装脚本。
- 服务使用[官方 Python MCP SDK](https://github.com/modelcontextprotocol/python-sdk) 和独立的 [Chat Completions 工具调用](https://api-docs.deepseek.com/zh-cn/guides/tool_calls/)。每个任务先向 [GET /models](https://api-docs.deepseek.com/zh-cn/api/list-models/) 检查模型。实测 `deepseek-flash` 与 `deepseek-v4-pro` 的上下文均为 1,048,576，最大输出 393,216。默认使用 Flash，禁用思考模式，避免使用未配置计价的模型。本机用 Flash 编码并用 Pro 只读审核。
- [Chat Completions](https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/) 支持 SSE 和工具调用。其流终止标志为 `[DONE]`，Responses 流用最终事件。本实现使用非流式请求，等待完整工具参数与 usage，再由本机验证执行。取消时中断 HTTP 协程。计费根据[官方价格表](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)高峰费率估算，空闲时段可能低于显示金额。

## 调度和状态

```text
Codex GUI / GPT
    │  stdio MCP
    ├─ Scheduler ─ SQLite WAL ─ 作业、事件、消息、请求与费用
    │     ├─ Worker A ─ 独立消息序列 ─ DeepSeek API
    │     ├─ Worker B ─ 独立消息序列 ─ DeepSeek API
    │     └─ Worker C ─ 独立消息序列 ─ DeepSeek API
    │           └─ 本地工具策略 ─ Git 快照或 worktree ─ 可选 Python 容器或 Apple 沙箱
    └─ 结果、退出码与本地补丁交给 GPT 审核
```

每个 stdio 实例拥有自己的 asyncio 任务。多个实例在同一数据目录共享并发上限和日预算，使用 SQLite 写事务原子认领任务及预留费用。默认最多同时运行 3 项。单批最多 12 项，活动或排队合计最多 64 项。以同一文件系统仓库标识为准，同批和跨连接活动写路径禁止重叠。检查和入队在同一写事务内完成。结束后的补丁另行检测冲突并由 GPT 审查。

工作流的前置未完成时为 `waiting_for_dependencies`，失败后下游为 `skipped`，有文件输入时还需在 `waiting_for_handoff` 等候 GPT 审查。可执行任务从 `queued` 进入 `running`。当 DS 提问时，`running → waiting_for_parent → resuming → running`，等待中可取消。最终结束为 `succeeded` 或 `failed`。排队任务可直接取消，运行任务经 `cancelling` 进入 `cancelled`。进程持有独占文件锁。关闭或下一次启动检测到原进程退出时，遗留任务成为 `interrupted`，不会重播 API 请求或补丁。其他仍存活的 GUI 实例不会被误判。服务不驻留为守护进程，请保留发起任务的对话直到终态。

v0.8 在写任务建立工作区和每次成功编辑后保存差异和工作区指纹。`interrupted` 结束本次运行。原任务只有在当前用户明确要求恢复并通过检查后，才重新认领为 `queued`。含输入补丁的节点必须重新等待 GPT 审核交接。Web 服务以独立进程按需启动，只读元数据、校验并预览补丁，可发送暂停与取消标志，不能启动工作者。详见[恢复协议](recovery.md)。

### MCP 调用表

| 工具 | 必要输入及常用可选项 | 返回 |
|---|---|---|
| `interrupt_agent` | `job_id` | 请求在安全边界暂停，需轮询确认 |
| `inspect_recovery` | `job_id` | 本地检查结果、检查点编号或拒绝原因 |
| `resume_agent` | `job_id, user_request, checkpoint_id, continuation`，有预留时需 `acknowledge_reserved_cny` | 沿用原编号、工作流和剩余额度 |
| `get_dashboard` | 可选 `project_id, limit` | 状态计数、最近任务元数据、全局 UTC 当日用量，不包含补丁正文和登录链接 |
| `spawn_agent` | `user_request, project_id, task, allowed_paths`，可选 `role, mode, write_paths, model, budget, use_head, run_build, run_tests, test_filter, scheme` | `job_id, status` |
| `spawn_agents` | 共用 `user_request`，`tasks` 为上面其余字段的数组 | `job_ids, status` |
| `get_agent_status` | `job_id` | 状态、当前轮次、用量、更新时间、错误 |
| `list_agents` | 可选 `project_id, status, limit` | 最近任务，最多 100 条 |
| `send_message` | `job_id, message` | `accepted, message_id`。在下一次模型调用前接收，等待答疑、重新排队或终态时拒绝 |
| `wait_any` | `job_ids, timeout_seconds` | 一次等待 1 至 12 个不同任务，最多 15 秒。`ready` 包含所有待答问题、等待交接的任务及终态，`pending` 为其余任务。超时返回状态快照 |
| `wait_agent` | `job_id, timeout_seconds` | 默认 10 秒，上限 15 秒，有待答问题、等待交接或到达终态时提前返回 |
| `answer_agent` | `job_id, question_id, answer` | 在原连接一次性答复，返回 `accepted` 和 `resuming`。不改权限 |
| `get_agent_result` | `job_id` | 摘要、工作区、基准提交、分支、文件、补丁路径和摘要值、编译和测试记录、费用和错误 |
| `get_agent_logs` | `job_id`，可选 `cursor, limit` | `redacted_logs, next_cursor`，每页最多 200 条 |
| `cancel_agent` | `job_id` | `cancellation_status`，再查询终态 |
| `cleanup_agent` | `job_id`，有改动时需 `acknowledge_diff_sha256` | `cleanup_status`，保留补丁与任务记录 |

| 工具 | 输入 | 本地行为 |
|---|---|---|
| `check_conflicts` | `job_ids` | 校验权限、路径、基准和补丁，在临时索引试应用 |
| `preview_integration` | `job_ids` | 生成可审查的组合差异和绑定输入的预览凭据 |
| `integrate_patches` | `preview_sha256` | 复核后创建独立源码目录，同一预览重复调用不会创建第二份 |
| `verify_integration` | `integration_id`，可选 `timeout_seconds, cancel` | 仅启动一次无过滤、无共享缓存的本地复验，短轮询至终态 |
| `rollback_integration` | `integration_id, acknowledge_diff_sha256` | 保留补丁，仅撤销未改动的隔离目录 |

工作流入口 `spawn_workflow` 接受节点、用户委派短语、整批上限及可选模型名单与角色路由。`get_workflow`、`cancel_workflow` 管理整批。`share_artifact` 只向已声明的接收者交接 GPT 审查过的文件。依赖等待、交接等待均不占模型执行名额。详见[工作流](workflow.md)。

详见[集成流程与失败处理](integration.md)。`user_request` 只取当前用户明确委派的短语，在本地校验，不作为模型输入。`budget` 为人民币金额。时间戳为 Unix 秒，`progress` 代表模型轮次。工作者可主动调用 `report_progress(stage, update)`。每任务最多 12 次，正文上限 240 字符。只有原连接能读取运行中的最新正文 `stage_update`。数据库只保存阶段枚举 `stage` 和计数 `reports`。正文可能出现在上游 API 和 Codex 工具记录里。`usage.requests` 统计生成尝试，含重试，不含 GET 模型查询。补丁位于 `results/<job_id>.patch`，使用 `git apply --check` 可以独立验证。任务成功表示循环正常结束，启用测试时还要求最后一次编辑之后测试成功。结果仍需人工或 GPT 复核。

### 主 Agent 答疑

`ask_parent` 是 DeepSeek 侧的函数工具，`answer_agent` 是 GPT 侧的 MCP 工具。等待时取回问题，回复通过匹配的 `tool_call_id` 进入原会话。只有发起任务的服务进程持有可完成的 Future，SQLite 只协调状态和并发。详见[协议、边界及客户端示例](ask-parent.md)。

### Apple 工程

项目记录中的 `apple` 固定入口、平台、可选 Scheme、对应的测试包清单、离线依赖和资源范围，`allow_build` 单独控制原生执行。工作者可见的 `run_build` 和 `run_tests` 都不接收参数。它们使用本轮最新的受限快照，分别向 `builds` 和 `tests` 追加证据。启用两项时，最后一次编辑必须早于两项最后一次成功。完整配置和执行路径见 [Swift 和 Xcode 指南](apple.md)。

### 可选的本地插件

[Codex Skill](https://developers.openai.com/codex/skills/) 默认可隐式选择。本项目在 `agents/openai.yaml` 设置 `allow_implicit_invocation: false`，另由全局 AGENTS.md 指定用户明确要求 DS 时才读取 Skill。普通安装是本次 GUI 实测路径。

本机 CLI 支持本地 marketplace。可移植版清单测试中，应用服务只发现 Skill，未发现 stdio 服务。因此脚本生成 Codex 原生兼容清单 `.codex-plugin/plugin.json` 和 `.mcp.json`。仅引用当前 Mac 已安装的运行时，不带密钥，不适合上传分享。以下示范只影响隔离的 Codex 配置。

```bash
DATA="$HOME/Library/Application Support/deepseek-codex-agents"
TEMP_ROOT="$(mktemp -d)"
"$DATA/venv/bin/python" scripts/package_plugin.py "$TEMP_ROOT/market"
(
  export CODEX_HOME="$TEMP_ROOT/codex"
  mkdir -p "$CODEX_HOME"
  codex plugin marketplace add "$TEMP_ROOT/market"
  codex plugin add deepseek-codex-agents@local-deepseek
  codex plugin list --marketplace local-deepseek --json
)
```

插件路径适合已配置共享钥匙串的本机测试。插件不会自动配置全局 AGENTS.md。不要在已经注册相同 MCP 的默认配置中重复安装。未发布插件或外部服务。
