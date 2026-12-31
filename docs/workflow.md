# 依赖、共享预算与分工

仅在用户对当前工作明确委派 DS 且项目已获外发授权时使用。用户只需说明目标、可用模型和预算，GPT 在授权内拆解任务、设置顺序、处理提问和核验结果。下例只展示参数，不会触发执行。

> 委派 DS，Flash 编程，Pro 只读审核。修复已登记的 ds-demo 中 alpha 的失败测试，只改 alpha/calc.py，修好后让审核者看你核准的代码。整批最多 0.30 元，不写回。

```json
{
  "user_request": "委派 DS，Flash 编程，Pro 只读审核",
  "total_budget": 0.30,
  "allowed_models": ["deepseek-flash", "deepseek-v4-pro"],
  "model_routes": [
    {"role":"coder","mode":"write","model":"deepseek-flash"},
    {"role":"reviewer","mode":"read","model":"deepseek-v4-pro"}
  ],
  "tasks": [
    {"node_id":"fix","project_id":"ds-demo","task":"复现失败，只修实现，重跑测试",
     "role":"coder","mode":"write","allowed_paths":["alpha"],"write_paths":["alpha/calc.py"],
     "run_tests":true,"budget":0.15},
    {"node_id":"audit","project_id":"ds-demo","task":"用 read_file 审核算术实现和边界条件",
     "role":"reviewer","mode":"read","allowed_paths":["alpha/calc.py"],"budget":0.15,
     "depends_on":["fix"],"receive_patches_from":["fix"]}
  ]
}
```

## 控制流程

1. 以以上结构调用 `spawn_workflow`。允许 1 至 12 项，节点名由字母、数字、连字符和下划线组成。未知前置、重复、环、冲突写范围和非法路由会使整批在发起前被拒绝。独立节点可并行，服务并发和 Apple 构建并发依旧生效。保存 `workflow_id` 以及 `nodes` 中的任务 ID。
2. GPT 用 `wait_any` 轮询未完成的任务，先处理 [ask_parent](ask-parent.md)。`waiting_for_dependencies` 只等待前置全部成功，任一前置失败、取消或中断，下游成为 `skipped`。其他分支继续。边本身不传递文本、代码、命令或权限。
3. 需要读取前置修改时，必须在派单时显式列出 `receive_patches_from`。它只能包含同一项目中写任务的直接前置，完整包括递归输入。等到 `waiting_for_handoff`，用返回的 `input_jobs` 单独执行 `check_conflicts` 和 `preview_integration`，审核完整差异和接收路径。只有确认在原授权内，才在原连接用 `share_artifact(job_id, preview_sha256)` 向该接收节点放行。错误摘要、其他连接、范围外文件、换基准、换授权、超时、重复放行均拒绝。无需先集成。
4. 接收者的 `read_file` 和测试快照读取合成后的文件，不能改写接收文件。自己的工作树与补丁只保存本人的改动。集成下游补丁时必须同时包含它接收的上游补丁。正式仓库始终由 GPT 按授权另行处理。未经审查不共享整段日志、模型回复或主会话。
5. 用 `get_workflow(workflow_id)` 查整批状态、节点模型和费用，逐项 `get_agent_result` 看测试、错误和差异。叫停整批用 `cancel_workflow(workflow_id)`，个别任务用 `cancel_agent`，继续读回到终态。CLI 也有 `ds-agents workflow ID`、`ds-agents cancel-workflow ID`。断开原 MCP 连接不会自动重派，重新委派前先查状态和已花费用。

## 预算和模型

- 省略模型名单时只允许本机默认模型。每个角色只能绑定一个已定价模型，可固定读写模式。显式指定的节点模型必须符合角色路由。非默认模型还需在用户当前委派短语中点名。模型不可用时停止，不做静默替换。`model` 表示请求的模型，`provider_model` 是接口回报的标识。
- 每次生成和重试前，SQLite 写事务同时校验整批、单项、当日和令牌限制。`budget` 省略时使用单项上限，`total_budget` 必填，均为人民币。共享额度按实际需求分配，不能保证给某个下游保留额度。若要为审核留钱，可把其他节点的单项上限之和限制在总额减审核额度之内。
- `budget.estimated_cny` 按返回的 token 用量和本机价格表估计，`reserved_cny` 为未结算预留，`remaining_cny` 已扣除两者。预估使用请求字节数加余量、输出上限和未命中价格。其他正在运行的请求暂占额度时可等待结算，确定不足则在生成前停止。超时、断线等计费不明的请求会保留预留。请用供应商账单核对最终收费。独立工作流各有总额，另受全局当日上限约束。
