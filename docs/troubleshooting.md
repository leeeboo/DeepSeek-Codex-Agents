# 排错与恢复

先在终端设置变量。

```bash
DATA="$HOME/Library/Application Support/deepseek-codex-agents"
DS="$DATA/venv/bin/ds-agents"
"$DS" doctor
codex mcp get deepseek_agents
```

| 症状 | 检查和处理 |
|---|---|
| 当前 GUI 看不到服务或工具不全 | 安装前的对话可能使用缓存。新开一个本机 Codex 对话，检查 `doctor` 是否列出 `wait_any` 和 `verify_integration` 并显示 `parent_reply=true`。若仍未刷新，先完成或取消运行中的任务再重启客户端 |
| 工具缺少 `spawn_workflow` | 新开本机对话，检查 `doctor` 的 `workflow_budget`、`registered_scheme_option` 及当前工具清单。不要重复提交正在运行的工作流 |
| `waiting_for_dependencies`、`skipped` | 查 `get_workflow` 中的前置状态，任一前置失败会跳过依赖分支 |
| `waiting_for_handoff` | GPT 用原连接检查和预览 `input_jobs` 的补丁，审核无误且未过期再交接。超出授权时停止该步 |
| `shared workflow cost limit` | 剩余额度小于本次生成需要的保守预留。查 `estimated_cny` 和 `reserved_cny`，不自动拆批规避上限 |
| `offline package tree changed` | 登记的离线依赖版本变化。对照已审核的 Git 版本和外发范围，未获准时不要重登记 |
| `test plan differs` 或 `hostless` | 查看所选共享 Scheme 的测试目标。登记必须覆盖全部独立包。宿主测试仅能另行授权编译 |
| `Failed to create temporary directory` 或 `copypng` | 保持沙箱，先区分目录打包和 PNG 复制。见 [Apple 资源限制](apple.md#依赖与图片)，不要自动跳过资源或开放宿主脚本 |
| `overlapping write scopes` | 同一仓库已有交叠的写入范围。把任务拆到独立文件或等上一项结束，不能用不同项目名绕过 |
| `same_file` / `file_directory_collision` | 同一组合写同一个文件或出现文件与目录碰撞。核对版本后再预览无冲突组合，不自动丢弃一方 |
| `authorization changed or pre-0.5 job` | 授权版本已变或旧任务没有权限记录。保留历史结果供审查，不自动重派或给旧结果补授权 |
| `verification process exited` | 连接中断后不自动重跑。先审查留存的快照、补丁和进程状态，确需新一轮复验再创建新预览 |
| `integration workspace changed` | 有追加修改或快照身份不符，服务拒绝删除。保留现场，核对文件后再由 GPT 按授权处理 |
| 任务为 `waiting_for_parent` | 由发起任务的 GPT 调用 `wait_agent` 或 `get_agent_status` 查看 `pending_question`。借助 `answer_agent` 按编号回复，普通消息无法解锁 |
| `parent_connection_required`、重复或过期问题 | 切回发起任务的连接并重新取状态。不要从其他连接重发或推测问题 ID。已被取消或中断的任务不能再回答 |
| `resuming` | 答复已收，正在等待并发名额。继续轮询同一任务，不要重复回答 |
| `parent response timeout` | 本次等待额度用尽。核验已有费用和补丁。后续任务可调整 `parent_timeout`，不得因超时自行重新委派 |
| 提及 DS 无动作 | 需要直接要求委派，例如「请委派 DS 只读分析 my-lib 的 src/parser」。引用示例、讨论定价、过去的授权和单纯提及服务均不启动 |
| `explicit user instruction required` | 只引用当次用户真正发出的短委派指令。禁止编造授权。遇到否定或歧义先澄清 |
| `missing shared credential` | 打开 DS 监控 → 版本与升级 → 管理密钥。没有密钥时可以使用 `"$DS" demo`。密钥不写入配置或聊天。仅在明确允许联网时使用 `doctor --online` |
| `models HTTP 401` 或 `provider HTTP 401` | 检查凭据来源、有效期和钥匙串访问授权。402 检查供应商账户余额。不要循环重试 |
| 429、5xx 或网络异常 | 仅对 429 或未连接成功做有限退避。5xx 和响应读取超时等计费不明的请求保留预留，停止自动重发并阻止集成。核对原始账单，切勿把预留当成实扣或手工改账 |
| 项目未注册或越界 | 先用 `"$DS" projects` 核对项目 ID、项目级路径和授权。服务不会按 GUI 当前目录推断权限。路径从 Git 根目录开始，不含前导 `./` 和结尾斜线 |
| `dirty repository` | 保留用户现有改动。明确同意忽略它们后用 `use_head=true`，或等待用户按自己的工作流处理完改动 |
| 预算或 token 上限 | 用 `"$DS" usage` 查看 UTC 日估算和未结算预留。缩小文件范围、缩短输出，或在用户授权下调整 `$DATA/config.toml` 后启动新服务。不要通过重建目录规避限额 |
| 未显示编译权限 | 检查 `doctor` 的 `handshake.apple_build_option`，安装或升级后新开对话。旧的 Python 注册没有本机执行权限 |
| Xcode 找不到工程或 Scheme | 对照 [Apple 指南](apple.md) 核对已提交的共享 Scheme、工作区引用和授权范围，检查文件是否超过大小上限或包含被拒绝的构建步骤 |
| Apple 退出 5 或 126 | 检查测试包产品名、Host Application 是否为 None、实际执行数量和 iOS 运行时。隔离失败时停止，不要关闭沙箱 |
| Apple 退出 65 或 124 | 先读 `phase` 和首个编译诊断。超时需区分单次 `apple_timeout` 和全任务 `deadline`，可先本地执行 `check-apple` |
| Docker 不可用或测试退出 5 | 核对 Docker 已启动、固定摘要镜像存在、已授权测试和被测文件，目录符合 Python unittest 的发现规则。子目录通常要有 `__init__.py`。测试环境不含第三方库 |
| 返回 `interrupted` | 原进程已退出。查看 `"$DS" status JOB_ID`、日志和保留的工作树，核对实际执行到哪一步。不会自动继续写入或重复计费 |
| 无法清理 | 检查补丁 SHA-256、额外文件、暂存区、分支和工作树。缺少可信记录或已有新的修改时停止清理，保留现场供审核 |
| 安装遇到冲突 | 同名非托管服务、修改过的托管 Skill、不完整标记或符号链接会阻止替换。检查 `$DATA/backups` 与当前差异，只处理本项目区块，不要整份覆盖其他配置 |

## 复核补丁

在与 `base_commit` 对应的干净副本内执行下面两条只读命令。将 `PATCH` 设置为结果里的 `diff_ref`。检查完整差异、文件范围、退出码和测试内容，不能只依赖模型的文字结论。

```bash
shasum -a 256 "$PATCH"
git apply --check "$PATCH"
```

取消可在 GUI 中要求停止指定 DS 任务，或执行 `"$DS" cancel JOB_ID`。看到 `cancelling` 时用 `status` 继续核对终态。在途请求已经消耗的额度无法保证退回。
