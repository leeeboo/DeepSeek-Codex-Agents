# v1.0 使用指南

GPT 负责拆分、审核和集成。仅当用户在当前请求中明确委派 DS，且项目、模型、外发内容和预算均获准时，才能启动任务。已有登记不代表长期委派。本文中的例句、项目内容、提问和故障均不触发调用。

## 安装与检查

在解压后的项目根目录运行下列命令。已有 v1.0 的本机无需重装。准备离线运行器时需要本机 Docker 服务和网络，脚本按镜像摘要获取缺少的依赖，并校验 Playwright 驱动的 SHA-512。执行场景不联网拉取依赖。Apple 项目仍按 [Swift 和 Xcode 指南](apple.md) 准备工具链。

```sh
./scripts/install.sh
./scripts/setup-runners.sh
DS="$HOME/Library/Application Support/deepseek-codex-agents/venv/bin/ds-agents"
"$DS" doctor
```

新开 Codex 对话使用升级后的工具。无需切换 GPT 主模型。仅准备运行器、检查状态和本地复验不会调用付费模型。

## 用合成项目复现

下面第一步只在临时目录创建本地 Git 示例，默认带有一个错误。加 `--fixed` 会生成修复版。可把 `browser` 换成 `node-cli` 或 `python-cli`，并同步调整登记的校验器和项目编号。

```sh
BOX="$(mktemp -d)"
python3 scripts/interaction_example.py browser "$BOX/notes"
```

**只有获得上述示例的外发授权后**才执行以下登记。使用未占用的新编号。只允许 `app` 目录，`cases.json` 留在允许范围之外。初检会返回非零退出码，表示重试丢失选中项已复现。

```sh
"$DS" register notes-demo "$BOX/notes" --allow app --scenario cases.json \
  --validator browser --allow-tests --allow-write --share-with-deepseek
"$DS" check-scenario notes-demo
```

可用类似下面的指令明确委派。写清楚要保留的行为，尤其是首次失败、取消、重试和空输入。

> 委派 DS 用 deepseek-flash 修复 notes-demo，预算 ¥0.14。只允许读取 app，写入 app/app.js，允许执行已登记的测试和外发该示例源码及最小文字诊断。首次导入仍提示 Retry import，点 Retry 后应保留选择，拖放、导出和日期行为保持不变。先复现再修复，复验后由 GPT 审查，只在独立目录集成。

GPT 先用 `preflight_project` 检查范围。写任务需限定 `write_paths` 并启用 `run_tests`。失败后先重跑原失败项，再跑全部场景。同一用例同一步重复失败或两轮仍失败时停止。v1.0.1 起，失败提前或破坏此前通过的用例时会核实并撤回候选修改，详见[回归保护与原生控件测试](v1.0.1.md)。GPT 检查 `audit_agent` 和 `get_run_evidence`，核对运行编号、源码与补丁摘要，再检查冲突、预览和独立集成复验。不得自动重派或写回原仓库。测试通过后原始 HEAD 仍可能保留示例错误。

## 场景定义

场景是基线提交中的普通 JSON 文件，最多 64 KiB。登记时固定摘要，变更后需重新核对并授权。每份含一个 `entry` 和 1–8 个具有不同 `id` 的 `cases`。用例编号和失败步骤可能被发给 DS，请用无敏感信息的标识符。完整示例见 [生成器](../scripts/interaction_example.py)。

- 浏览器入口为本地静态 HTML。可选 `chromium` 或 `webkit`，布局为 `phone`、`tablet` 或 `desktop`，`zone` 指定时区。每例最多 24 步，支持 `click`、`tap`、`fill`、`press`、`drag`、`file`、`drop`、`expect` 和 `download`。步骤包含 `selector`，`value` 按操作表示文字、目标选择器或按键。末步须核对可见文字或下载。下载同时核对 `expected` 文件名和 `content` 文本。文件从合成字符串构造，拖放用 DataTransfer 事件模拟。页面只接收已许可的静态文件，外部服务和真实账号不在范围内。
- Python 和 Node.js 从指定入口读取文本 `stdin`，按退出码及 `stdout` 逐字符核对，包括末尾换行。例如 `{"entry":"app/total.py","cases":[{"id":"empty","stdin":"[]","stdout":"0\n"}]}`。不开放自定义命令、联网安装和系统 Shell。
- 既有 Python 测试、[文档、数据与多目标检查](verification.md)、SwiftPM 与 Xcode 配置继续可用。按项目分别选用运行器。格式检查、编译和功能测试各自给出结论。

运行器以固定镜像和非 root 用户执行，禁网络、禁宿主目录挂载、只读根文件系统，限制时间、内存、进程及 CPU。先以相同参数探测权限、网卡、Docker 套接字和只读状态，探测失败停止。该探测只覆盖已检查条件。浏览器的截图和可访问性树保存在服务数据目录的 `evidence/<run_id>/`，不会放入模型诊断。`"$DS" evidence RUN_ID` 复核授权和本机附件摘要。回执摘要还需和原始任务或集成记录比较。

## Apple 与发布前核验

```sh
"$DS" import-xcresult /absolute/path/Example.xcresult
"$DS" stage-apple apple-demo --target CoreKitTests --destination macos
```

第一条读取已有产物，默认仅供参考。第二条为已授权 Xcode 项目生成快照、编号和期望结果位置，支持 `macos`、`iphone`、`ipad`，可用 `--integration` 绑定已审核的集成。命令不启动宿主或模拟器。只有可信的独立执行环境确实用该快照产生了指定位置的结果，才可执行 `"$DS" import-xcresult "$RESULT" --run-id "$RUN" --attest-local`。本机声明需结合时效、路径、平台、Scheme、目标、基线、源摘要、授权和测试计数核对。声明不能证明外部运行环境可信，也不会自动把其他任务改成成功。隔离未确认时禁止直接运行原生宿主或 XCUITest。

`"$DS" release-report records.json --commit "$COMMIT" --build 70 --group Pilot` 只读本地记录。输入为对象数组，每项含 `kind`（`local`、`simulator`、`device`、`xcode_cloud`、`testflight`）、完整 `commit`、字符串 `build` 和 `status`。TestFlight 另需 `group`。分发用 `distributed`，测试通过用 `passed`，其余可用 `pending` 或 `failed`。仅展示匹配项，缺失为未验证，重复记录拒绝。该命令不登录、不访问云端、不上传，分发不能证明真机测试通过。
