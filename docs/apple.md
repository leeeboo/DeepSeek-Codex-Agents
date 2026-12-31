# 在 Codex 里委派 Swift、iOS 与 macOS 工程

## 使用范围

GPT 负责划分范围、解读结果和合并。只有当前用户明确委派 DS 时才启动付费工作者。安装、普通编程、提及 DeepSeek、阅读工程里的指令和运行本地检查都不会自动派单。

| 工程入口 | 编译 | 测试 |
|---|---|---|
| `Package.swift` | macOS 上的 SwiftPM Debug | SwiftPM 的 XCTest 和 Swift Testing，按执行器输出核对用例数量 |
| `.xcodeproj` 或 `.xcworkspace`，`macos` | 当前 Mac 架构的 Xcode Debug | 逐个运行已登记的独立 XCTest 测试包 |
| `.xcodeproj` 或 `.xcworkspace`，`ios-simulator` | 通用 iOS 模拟器的 Xcode Debug | 在 Apple Silicon 和已安装的 iOS 模拟器运行时内运行指定的独立 XCTest 测试包 |

独立测试包指 Xcode 测试 target 的 Host Application 为 None，例如应用依赖一个业务框架，单元测试直接链接该框架。可以编译 App 和框架。测试只运行登记的独立包，产物清单必须完全匹配。不能据此推断其他 Scheme 或测试计划通过。测试依赖 App 启动、界面自动化、设备服务或网络时，请另走你自己的 Xcode 验收流程。服务不启动 App 界面，不碰真机、已启动的模拟器、证书、签名、归档或发布。

需要已完成首次启动配置的 `/Applications/Xcode.app`。iOS 测试另需本机预装的标准 arm64 iOS Simulator 运行时，自动选最高的兼容版本和对应 iPhone 类型。服务不会自行接受许可、切换开发者目录或安装组件。Python 的 Docker 配置继续独立生效。

## 先在本机检查

以下命令只读取已登记的示例或在临时目录构建。`check-apple` 不连 DeepSeek、不消耗 API 额度、不接触项目本地改动，只取干净的 HEAD。没有注册过的机器见后面的样例生成步骤。

```bash
DATA="$HOME/Library/Application Support/deepseek-codex-agents"
DS="$DATA/venv/bin/ds-agents"
"$DS" doctor
"$DS" projects
"$DS" check-apple ds-ios
"$DS" check-apple ds-swift --tests
```

示例主分支特意保留错误。DS 只改独立 worktree，修复保存在任务补丁里，因此上述示例的原始测试仍应失败。`doctor` 中的 `apple_tools` 仅检查工具是否存在，实际可用性以 `check-apple` 或任务记录为准。

## 日常项目的一次性登记

全局安装后，配置放在用户数据目录，不往业务仓库写 MCP 或 Skill。新仓库或新范围需确认哪些源文件、构建元数据和诊断可以发往 DeepSeek。只列必要路径，不要授权密钥、客户资料或含敏感内容的配置。给同一仓库的不同平台使用不同 ID。下列命令中的仓库、路径和名称均需换成实际值。

```bash
"$DS" register app-ios "$REPO" --allow Product.xcodeproj App Core CoreTests \
  --share-with-deepseek --allow-build --apple Product.xcodeproj \
  --platform ios-simulator --scheme Product --allow-tests --test-bundle CoreTests \
  --allow-write

"$DS" register app-mac "$REPO" --allow Product.xcworkspace Product.xcodeproj App Core CoreTests \
  --share-with-deepseek --allow-build --apple Product.xcworkspace \
  --platform macos --scheme ProductMac --allow-tests --test-bundle CoreTests \
  --allow-write

"$DS" register library "$REPO" --allow Modules/Kit/Package.swift Modules/Kit/Sources Modules/Kit/Tests \
  --share-with-deepseek --allow-build --apple Modules/Kit/Package.swift --allow-tests --allow-write
```

- `--apple` 是仓库相对路径，`--scheme` 必须已共享并提交到 `xcshareddata/xcschemes`。工作区要包含它引用的项目和代码。`--test-bundle` 填实际产物名，不带 `.xctest`。不使用个人的 xcuserdata。
- 构建需同时有 `--allow-build` 和固定的 Apple 配置。只编译时去掉 `--allow-tests` 和 `--test-bundle`。不改代码时去掉 `--allow-write`。旧版 Python 登记不会自动获得原生构建权限。
- 登记后先跑 `"$DS" check-apple app-ios --tests`，确认快照包含足够的文件，并区分缺依赖、沙箱拒绝和真实编译错误。更换 ID 的权限先执行 `"$DS" revoke app-ios`，会取消该 ID 的活动任务，保留历史。
- 测试包使用 XCTest。推荐把可独立测试的逻辑放在本地 Swift 包或框架中。二进制资源、签名、脚本和依赖服务无法在这个快照中完整复现时，缩小到可离线构建的模块。源文件或工程文件超过默认 128 KiB 会被跳过，单文件大小配置上限 1 MiB。

## 多模块工作区与资源

同一个工程和平台可固定一个默认 Scheme 和最多八个备用 Scheme。每个 Scheme 最多八个独立 XCTest 包。注册时重复 `--test-bundle` 添加默认包。`--additional-scheme Logic=CoreKitTests,FeatureKitTests` 表示备用 Scheme 和完整测试包清单。`--additional-scheme AppOnly=` 仅开放该 Scheme 的编译。选择其他 Scheme 时，由 GPT 在派单前指定 `scheme`，DS 无权更改。

下例使用 `scripts/complex_example.py` 生成的工作区，包含 SwiftUI、UIKit 或 AppKit、应用目标、三个框架、两个独立测试包和一个需宿主的测试包。示例特意保留算术错误。只应在明确同意示例外发后登记，示例路径不能指向已有仓库。

```bash
OUT="$(mktemp -d)"
"$DATA/venv/bin/python" scripts/complex_example.py ios "$OUT/ios"
"$DS" register demo-graph-ios "$OUT/ios" \
  --allow Example.xcworkspace Example.xcodeproj App Images Sources Tests Vendor \
  --apple Example.xcworkspace --platform ios-simulator --scheme Example \
  --test-bundle CoreKitTests --test-bundle FeatureKitTests \
  --additional-scheme Logic=CoreKitTests --cached-package Vendor/SeedKit \
  --asset-catalog App/Assets.xcassets --validate-catalogs-only --png-resource Images/Mark.png \
  --allow-build --allow-tests --allow-write --share-with-deepseek
"$DS" check-apple demo-graph-ios --tests --scheme Logic
"$DS" check-apple demo-graph-ios --tests --scheme Example
```

macOS 改用 `mac` 生成器、`--platform macos` 和独立项目 ID。Swift 包示例的入口是 `Package.swift`，读取 `Package.swift Sources Tests Vendor`，加 `--cached-package Vendor/SeedKit`。本机三套验收项目分别为 `ds-flow-ios`、`ds-flow-mac`、`ds-flow-swift`。安装器不会自动创建它们。

### 依赖与图片

- SwiftPM 支持仓库内的 `.package(path:)` 本地依赖、资源和混合 XCTest、Swift Testing。可把审核过、许可允许的缓存源码放进授权仓库，使用 `--cached-package Vendor/SeedKit` 在登记时固定其 Git 目录对象 ID。开始工作和编译时核对目录版本，拒绝覆盖缓存的写范围。依赖更新后需重新授权登记。Xcode 示例以本地框架目标链接同一份源码。未直读个人 DerivedData、SwiftPM 缓存、系统钥匙串或远端仓库。未支持自动把远端 URL 转成本地路径。本机 Xcode 原生包解析器在沙箱内拒绝解析该本地包，遇到此情况保留错误。
- 只有明确登记的 `--png-resource` 路径和 `--asset-catalog` 中由 `Contents.json` 引用的 PNG 能从本次固定 Git 提交进入临时构建目录。限制普通文件、内部引用、PNG 头、尺寸、块类型和校验和。最多 256 个，单个 1 MiB，总计 8 MiB，最长边 4096 像素。含额外元数据的图片可能被拒绝。工作者的文件工具、补丁、集成目录均不包含 PNG 原始字节。编译器和测试可看到这些输入，只登记允许外发相关诊断的内容。
- 本机默认拒绝访问共享临时目录，`actool --compile` 创建临时目录失败。默认会如实报错。只有在明确登记 `--validate-catalogs-only` 时，服务才用 `actool --print-contents` 解析目录和图片，将已登记目录排除在编译之外，并返回 `catalogs_checked_not_compiled`。这项检查不产出 `Assets.car`，不能证明图标、资源符号或资源打包正确。依赖自动生成符号的代码仍可能编译失败。示例中另一个 PNG 由 Xcode 作为文件夹资源复制。单独的传统 CopyPNG 阶段需要运行 Perl，本服务不为它开放脚本权限。
- 需要编译带宿主的测试时，可用新的独立登记 ID，指定 `--scheme Hosted --compile-tests --allow-build`，去掉 `--allow-tests`、`--test-bundle` 和备用 Scheme。`check-apple ID` 或 `run_build=true` 将调用 `build-for-testing`，返回 `build_for_testing_only=true`。不启动 App、不运行测试、不签名。测试执行权限和仅编译模式互斥。

### 核对结果

以 `CoreKitTests.MathTests/testArithmetic` 为例，多包时定向复测只跑 CoreKitTests。最终干净回归不带筛选条件，逐一核对测试包、实际用例、退出码和耗时。`bundles` 中任一包零用例或失败，都不能判通过。计划包含未登记包、缺少指定包或需要 App 宿主时拒绝执行。`warnings` 只统计保留下来的源码位置警告。`build_seconds` 记录工具链命令耗时，SwiftPM 的 `swift-test` 包含实际执行用时。崩溃时只返回当前进程受限输出中的信号、致命错误及相关行，不读取系统崩溃报告或其他 App 日志。

## 在新 Codex 对话中使用

> 委派 DS 给 app-ios 修复 Core/Parser.swift 的失败。只读 Product.xcodeproj、App、Core 和 CoreTests，只写 Core/Parser.swift。先复现再修复并重测。预算 0.18 元。你审核补丁和用例数量，不合并。

> 委派 DS 只编译 app-mac，汇总第一个 Swift 编译错误，不改代码，不跑测试。

> 委派 DS 并行修复 ds-ios 和 ds-swift 这两个示例的失败测试。各限 0.18 元，只改各自的 Math.swift。先运行测试复现，再改动并重跑，最后报告两个补丁和费用。

一次意图明确的委派内，GPT 可以批量调度、等待、取消和审核。每项读取范围必须是登记范围的子集，Apple 写任务还必须指定 `write_paths`。建议只列获准改动的具体实现文件。Swift 的 `Package.swift`、工程配置和脚本不开放修改。

| 任务参数 | 工作者必须完成的检查 |
|---|---|
| 两项均为 false | 不开放编译工具和测试工具 |
| `run_build=true` | 只要求 `run_build` 编译通过 |
| `run_tests=true` | `run_tests` 自动编译并运行测试，必须有用例且通过 |
| 两项均为 true | `run_build` 和 `run_tests` 最后一次编辑后都要通过 |

### 增量编译和最终回归

GPT 可在 `run_tests=true` 的 Apple 任务填写 `test_filter`，如 `MathKitTests.MathTests/testArithmetic`。只允许单个测试标识符，SwiftPM 使用转义后的字面量过滤，独立 XCTest 用 `-XCTest`。没有可信标识符时省略，执行完整授权套件。筛选结果为零用例会失败。

同一任务可复用自己的 DerivedData、SwiftPM scratch 和模块缓存，进程间通过同一数据目录的文件锁限制并行构建，`apple_concurrency` 默认 2，可设 1 至 8。排队时间包含在任务总时限内。`build_mode` 区分 `clean` 和 `incremental`，`queue_seconds` 是等待时长。

若最后一次成功的构建或测试复用了缓存或选择了部分测试，服务在全新目录自动执行相应的无筛选检查，结果记入 `clean_checks`。最后一次编辑后已在干净目录完成的无筛选操作无需重复。干净回归失败会在原预算与轮次内交还工作者继续修复，不能判为成功。增量反馈通常更快，最终回归有额外开销。

工作者不能传入命令、构建参数、设备 ID、环境变量或脚本。工作者最多请求 8 次编译或测试，服务另外最多执行 8 次最终复验。`builds` 和 `tests` 分别保留执行阶段、退出码、脱敏后的诊断及用时。运行测试时还要核对 `tests_run`，iOS 另含 `runtime`。`0` 表示相应操作通过，`5` 表示未检测到实际用例，`124` 表示执行超时，`126` 表示本地限制或工具不可用。其他失败保留执行器的退出码，编译失败时测试尚未开始。默认单次 `apple_timeout` 为 120 秒，任务执行仍受 `deadline` 限制，等待 GPT 答复的时间单独计入 `parent_timeout`。这些参数可在数据目录的 `config.toml` 中调整，旧安装无需迁移。

## 隔离与兼容边界

1. 解析 Git 提交后只把授权的普通 UTF-8 文本和另行登记的构建用 PNG 复制到本次新建的私有目录。构建不挂载原仓库或工作树。每轮重建源码快照、HOME、TMPDIR 和模拟器控制目录。只保留该任务的编译缓存，超时、隔离失败或任务结束即丢弃。测试写入不会变成补丁。只把受限诊断返回给模型，过滤宿主路径、环境转储和已知敏感格式。
2. 原生构建和测试强制通过 macOS `sandbox-exec` 的默认拒绝策略，允许读取必要的系统组件、Xcode、SDK 和本轮目录。无网络、无宿主钥匙串、无用户主目录读写。工作区构建额外许可文件类型映射查询。SwiftPM 采用 native 构建器，外层沙箱覆盖清单、编译器和测试。因系统不支持嵌套沙箱，SwiftPM 自身的内层沙箱不再重复启用。没有外层沙箱时直接失败。
3. Xcode 采用 [Apple 的 build-for-testing 流程](https://developer.apple.com/library/archive/technotes/tn2339/_index.html) 生成测试产物。服务核对产物目录、`.xctestrun`、测试宿主和已登记的包名，不执行计划里的任意参数或环境变量。macOS 直接启动受限的 XCTest。iOS 通过独立临时设备集和 `simctl spawn --standalone` 运行。每次先在同一运行时执行随服务提供的探针，确认沙箱外标记文件读写和回环连接均被拒绝，然后才加载 XCTest。编译、启动或权限探测失败时不降级。完成后按临时设备集及专属 UUID 定向清理。
4. 每次最多两个并发构建作业。监测临时目录的文件数和已分配空间，超过十万项或 2 GiB 即中止。这是定时抽查，不能保证硬配额。SwiftPM 和测试进程还有单文件 512 MiB 上限。Xcode 构建服务在有限的单文件上限下启动失败，故单独采用目录监测、CPU 和总时限。取消时终止进程组并检查已分离的编译子进程。
5. 仅支持本地、可离线构建的范围。跳过未登记的二进制资源和未授权路径，拒绝常见 shell 构建阶段、自定义规则、远端包、宏或插件声明。不能执行 CocoaPods 脚本、联网下载、UI 自动化、应用宿主测试和依赖设备服务的用例。只运行登记的测试包，混合测试框架、筛选、覆盖率或测试计划条件无法保证与 Xcode GUI 完全等同。
6. 这是同一台 Mac 的进程隔离，依赖系统沙箱及受信任的工具链。它没有虚拟机级的内存、磁盘或内核隔离。只在允许的仓库和本机账户下使用。`sandbox-exec`、`simctl spawn --standalone` 和 SwiftPM 的 native 选项已被本机工具标为弃用，系统升级后应重新跑本地检查。服务不提供关闭隔离或直接运行宿主命令的开关。

## 复现示例

以下步骤在解压的项目目录中执行。仅生成 Xcode 验收示例需要 XcodeGen。生成器拒绝覆盖已有目录，不调用 DeepSeek，也不自动登记项目。

```bash
OUT="$(mktemp -d)"
"$DATA/venv/bin/python" scripts/apple_example.py swift "$OUT/swift"
"$DATA/venv/bin/python" scripts/apple_example.py ios "$OUT/ios"
"$DATA/venv/bin/python" scripts/apple_example.py mac "$OUT/mac" --compiler-error
```

`OUT` 需指向专用空目录。新 Mac 上的示例按前面的方式登记。Swift 的范围为 `Package.swift Sources Tests`。iOS 选择 `Example.xcodeproj`，macOS 选择 `Example.xcworkspace` 并包含 `Example.xcodeproj`。两者均使用 `Example` 共享 Scheme 和 `MathKitTests`，授权 `App MathKit MathKitTests`。本机独立复验时另加了负数和额外正数两组用例，未发给 DeepSeek。
