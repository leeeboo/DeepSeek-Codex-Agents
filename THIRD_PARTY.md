# Source and dependency inventory · 来源与依赖

The source archive contains the project's Python service, C launcher, Swift app,
scripts, fixtures and documentation. No virtual environment, SDK, vendor tree,
container image, model, icon bundle or prebuilt executable is redistributed.
The Swift package uses system frameworks and has no external Swift packages.
The icon is generated locally by [Icon.swift](monitor/Icon.swift).

The Python packages are installed separately from [uv.lock](uv.lock).
Installed macOS distribution metadata for the 1.3.1 source candidate lists these terms.

| License expression | Packages, including development tools |
| --- | --- |
| MIT | annotated-types, anyio, attrs, h11, httpx-sse, iniconfig, jsonschema, jsonschema-specifications, mcp, pluggy, pydantic, pydantic-core, pydantic-settings, PyJWT, pytest, PyYAML, referencing, rpds-py, ruff, typing-inspection |
| MIT-0 | cffi |
| BSD-3-Clause | click, httpcore, httpx, idna, pycparser, python-dotenv, sse-starlette, starlette, uvicorn |
| BSD-2-Clause | Pygments |
| Apache-2.0 | pytest-asyncio, python-multipart |
| Apache-2.0 OR BSD-3-Clause | cryptography |
| Apache-2.0 OR BSD-2-Clause | packaging |
| MPL-2.0 | certifi |
| PSF-2.0 | typing-extensions |

The lock also records Windows-only colorama and pywin32, outside the macOS target.
Hatchling is a build tool. Consult installed package notices for complete terms.
Git, uv, Xcode, XcodeGen, Docker, Playwright, Tart, Codex and provider services are
separate prerequisites or integrations. Their names belong to their respective owners.
This is an independent project. No endorsement is implied.

公开源码包不含第三方运行时、模型、SDK、镜像或编译好的 App。依赖由使用者另行安装，版本见锁文件。发布二进制或捆绑依赖前需要重新核对来源与许可。

## Apple Silicon DMG

The optional binary distribution includes a relocatable CPython 3.12 runtime
from the uv-managed python-build-standalone distribution and non-development
packages from the lock. The standard library license is in
`Contents/Resources/Kit/Runtime/lib/python3.12/LICENSE.txt`. See the included
`site-packages/*.dist-info` metadata and license files for individual dependencies.
The image excludes developer tools, local project data and credentials.

DMG 内含独立的 CPython 3.12 及运行依赖。相应许可和元数据随运行时保留。
