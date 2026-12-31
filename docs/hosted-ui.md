# 用一次性 macOS 虚拟机运行 XCUITest

**实验性功能，默认关闭。** 此版在无镜像的 Mac 上验证了阻断行为、双端编译和共享逻辑修复。客机启动、网络隔离、系统自动化许可及真实手势尚待有基线的环境验收。不要将它直接用于业务资料。

## 运行边界

- 用户决定是否授权某个项目外发、哪些源码可见、哪些用例可运行。GPT 只能在本次明确委派后调用 DS。DS 只可请求执行登记好的用例，不接收桌面、shell、任意坐标、任意 XCTest 名称或目标设备的控制接口。
- 每个设备和共享 Scheme 组合各从关机基线克隆一台临时 Mac。主机仅向固定 Tart 程序发命令。虚拟网卡连接没有转发端的 Unix 数据报套接字，禁用剪贴板、图形窗口、宿主音频和 USB 配件。不挂载主机目录，不启用 VNC、SSH、端口映射或默认 NAT。传输走 Guest Agent 的 virtio-vsock。参见 [Tart 运行选项源码](https://github.com/openai/tart/blob/2.43.0/Sources/tart/Commands/Run.swift) 和 [exec 实现](https://github.com/openai/tart/blob/2.43.0/Sources/tart/Commands/Exec.swift)。
- 发送源码前，先检查客机硬件型号、非 root 前台登录会话、默认路由、共享挂载、Xcode 和所需的关机模拟器。执行前再次检查。没有放行宿主 Xcode UI 测试的分支。无需改动主机 TCC、SIP 或辅助功能。
- 封存使用本机受信任的 Tart 软件包、配置和磁盘。检查软件签名、文件属性与元数据，磁盘按设备号、inode、大小和变更时间检测漂移，不计算全盘哈希。管理员必须独立核实镜像来源和磁盘内容。信任边界包含本机用户、虚拟化软件、客机基础系统和固定测试。回执无硬件远程证明能力，不能防御已被攻陷的客机或恶意基线。不得用此流程自动发布或签署发行版本。

## 有授权且已有独立基线时

要求 Apple 芯片、macOS 14 以上、Tart 2.43.0、专用 macOS 虚拟机、已完成首次初始化的 Xcode 及对应模拟器运行时。基线须为全新离线测试账号，能自动进入图形桌面，Guest Agent 在该普通用户下运行，Xcode 在客机中具备正常执行 UI 测试的许可。禁用 iCloud、个人账号和共享功能。在基线内提前安装离线依赖。对照 [Tart 快速入门](https://tart.run/quick-start/) 准备本地资产，本服务不会自动下载或配置账号。

以下步骤只供本机管理员在另行授权后执行。变量 `LOCAL_APP` 指向已验证的 tart.app，`LOCAL_ARCHIVE` 指向可信、已关机且不含个人资料的 Tart 导出包。只用于**初次**准备。已有专用环境时直接探测，勿覆盖。磁盘需留出基线、工作副本与 Xcode 构建空间。

```bash
set -eu
umask 077
D="$HOME/Library/Application Support/deepseek-codex-agents"
DS="$D/venv/bin/ds-agents"
B="$D/hosted"
test ! -e "$B/tart.app" && test ! -e "$B/store/vms/ds-golden" || exit 1
mkdir -p -m 700 "$B/store"
codesign --verify --strict --deep "$LOCAL_APP"
ditto "$LOCAL_APP" "$B/tart.app"
env -i HOME="$B" TART_HOME="$B/store" PATH=/usr/bin:/bin:/usr/sbin:/sbin \
  "$B/tart.app/Contents/MacOS/tart" import "$LOCAL_ARCHIVE" ds-golden
"$DS" seal-hosted --trust-local-baseline
"$DS" probe-hosted macos
"$DS" probe-hosted iphone
```

仅支持独立的普通磁盘 `disk.img`，不接受链接、共享快照或挂起状态。基线变更后会阻断。封存是单独的本机信任决定，无 MCP 入口。若出现 `dedicated macOS baseline not sealed`，停在这里。探测成功只证明成功启动和清理副本。GUI 的探测限时 48 秒，本地 CLI 限时 180 秒。超时先查客机启动、登录和 Guest Agent。若宿主异常退出，管理员应检查专用 `store/vms` 内的残留 `ds-ui-` 目录，核实没有运行中的任务后再按确切名称处理，切勿批量删除。

## 建立合成应用并验收

安装 XcodeGen 后，从源码根目录执行。生成器创建全新 Git 仓库，默认故意保留重试丢失选择的问题，`--fixed` 可另建正确对照。生成器不会登记或外发。下列登记命令只适用于用户已经授权对该合成示例外发和运行虚拟机测试时。

```bash
python3 scripts/hosted_example.py "$PWD/Cards"
"$DS" register cards-ui "$PWD/Cards" \
  --allow Shared --build-only Cards.xcodeproj App UITests \
  --validator xcuitest --scenario hosted.json \
  --allow-build --allow-tests --allow-write --share-with-deepseek
"$DS" preflight cards-ui
"$DS" check-scenario cards-ui
```

预期首次全量执行 macOS 的窗口移动与关闭、卡片拖动与点击重试，以及 iPhone 的左滑与点按重试。两端重试应在第 5 步失败，窗口用例通过。若只得到编译、启动、权限或模拟器错误，不能当作业务失败。确认此行为后，才可明确委派 DS 修改 `Shared/Selection.swift`，保留初始选择、滑动选择及重试计数。只使用 `run_tests=true`，不要设 `run_build`。修复后应先通过两条定向用例，再通过全部三条，最后 GPT 审查并独立集成复验。

## 适配现有工程

`hosted.json` 必须位于外发范围之外。`entry` 是允许读取的 Swift 入口，`project` 是相对路径的 .xcodeproj 或 .xcworkspace。每项使用一个公开的简短代号、预先共享的 Scheme、指定平台及准确的 XCTest 标识。

```json
{
  "entry": "Shared/Selection.swift",
  "project": "Cards.xcodeproj",
  "cases": [
    {"id":"mac-window","destination":"macos","scheme":"Desk","test":"DeskUITests/CardUITests/testWindow"},
    {"id":"phone-retry","destination":"iphone","scheme":"Mobile","test":"MobileUITests/CardUITests/testRetry"}
  ]
}
```

- 支持 macos、iphone、ipad，最多 24 条用例、4 组设备及 Scheme。只选择客机中已安装、已关机的同类型模拟器。分组顺序执行。建议用 `continueAfterFailure = false`，让每个可修复断言使用唯一的 `DS_STEP_1` 至 `DS_STEP_999` 顺序标记。没有标记、跳过、重试副本、设备不符、命令退出码与用例汇总矛盾时，拒绝作为修复依据。
- 仅授权读取 Swift 文本，写入只限准确列出的现有 Swift 文件。把工程、共享方案、UI 测试及其余只读源文件放入 `--build-only`。这些输入和场景都随登记锁定，改动后旧授权失效。不可带符号链接、构建脚本、联网包、二进制资源、需要账号的能力或真实数据。当前适用于离线、文本型测试工程或专用测试目标，尚未覆盖所有生产工程。
- 全局任务截止时间适用于整个修复过程，单组副本受 `apple_timeout` 限制。冷启动和多端复测可能超过默认 300 秒总限时，按本机实测另行配置，最大分别为 3600 秒和 600 秒。超时、取消或异常均尝试结束副本并清理，清理未确认时不签发成功回执。
- `get_run_evidence` 返回用例状态、步骤、目标、源码、补丁、基线和结果摘要。原始测试树和汇总仅作为私有 `*.xcresult.json` 保存在本机。完整 xcresult、截图和附件随客机副本销毁。向 DS 只提供用例代号、步骤及计数，业务诊断须由 GPT 按授权范围选取。请不要把敏感信息嵌入用例代号。
