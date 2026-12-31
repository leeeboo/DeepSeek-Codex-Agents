# Contributing · 参与开发

Start with a small synthetic fixture and a failing regression. Keep changes focused.
Use macOS with Git, uv, Xcode and XcodeGen. Use a personal checkout, not an installation
directory. No API key or paid task is required for the default suite.

```sh
uv python install 3.12
uv sync --frozen --python 3.12
uv run --frozen ruff check src scripts tests
uv run --frozen pytest -q -m 'not live and not docker and not apple'
swift test --package-path monitor -j 2
uv run --frozen python scripts/verify_install.py
```

After staging intended files, run `git diff --cached --check` and
`uv run --frozen python scripts/source_release.py`. Review the full staged diff.
The scan reads the index. It cannot detect all private material. CI runs only
non-paid checks. See [verification tiers](docs/compatibility.md) and
[release procedure](docs/release.md). Preserve project authorization, the explicit
delegation gate, L1 defaults, fail-closed isolation and model/usage verification.
Include test results and known limitations. Submit only work you have the right
to contribute under [MITNC-1.1](LICENSE). Report sensitive issues [privately](SECURITY.md).

请确认你有权按 [MITNC-1.1](LICENSE) 提交贡献。请先用合成示例复现，再补回归测试。默认测试无需付费密钥。提交前检查完整暂存差异，运行上述测试和公开源码检查，说明验证范围。禁止提交个人资料、第三方未授权代码或真实凭据。日常贡献无需全局部署。请保留明确委派、隔离与费用保护。
