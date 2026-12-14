
------------------------------------------------------------------------------

下面先为您输出包含完整详尽注释的 `pyproject.toml`(保留了原文件的全部有效配置与原始注释), 随后结合 `uv` 工具, 针对该项目当前的配置特点, 详细拆解依赖管理、测试检查、打包构建与发布的完整工程流.

---

### 一、完整带注释的 `pyproject.toml`

```toml
```

---

### 二、结合 `uv` 工具的完整项目开发、测试、打包与发布流程

以下操作均假设在项目根目录(即 `pyproject.toml` 所在目录)下执行.

#### 1. 初始化与同步开发环境

由于本项目将 `dev` 放在 `[project.optional-dependencies]` 而非 `[dependency-groups]` 中, 这是使用 `uv` 时最容易踩坑的地方:

```sh
# [注意]只执行 `uv sync` 只会安装核心依赖, 不会安装 pytest 和 pyflakes!
# 必须显式指定 `--extra dev`(或 `--all-extras`):
uv sync --extra dev
```

* 背后做了什么:

  1. 若无 `.venv`, 自动创建虚拟环境并按 `requires-python = ">=3.10"` 匹配或下载 Python;

  2. 解析依赖并生成/更新锁文件 `uv.lock`;

  3. 安装核心依赖 + `dev` 组依赖, 并将当前项目以可编辑模式(editable mode)安装到 `.venv` 中(修改 `src/` 代码立即生效, 无需重装).

* 在 CI 环境中严格校验锁文件:

```sh
uv sync --extra dev --locked   # 如果 uv.lock 与 pyproject.toml 不一致则直接报错
```

#### 2. 添加、更新与移除依赖

* 添加核心运行时依赖(写入 `[project].dependencies`):

```sh
uv add httpx                  # 自动解析最新兼容版本, 写入 dependencies 并更新 uv.lock 和 .venv
uv add "httpx>=0.27,<1.0"     # 指定版本约束
```

* 添加开发依赖(务必看清区别!):

```sh
# [正确做法]写入已有的 [project.optional-dependencies] -> dev 列表中:
uv add --optional dev ruff

# [注意区别]如果执行 `uv add --dev ruff`, uv 会新建一个 [dependency-groups] dev = [...] 区块,
# 导致项目里同时存在两套 dev 依赖配置, 应避免混用(除非团队决定迁移到 PEP 735).
```

* 移除依赖:

```sh
uv remove httpx
uv remove --optional dev pyflakes
```

* 升级锁文件中的依赖版本:

```sh
uv lock --upgrade-package rich  # 仅升级 rich 到符合约束的最新版
uv lock --upgrade               # 尝试升级所有依赖到最新兼容版
uv sync --extra dev             # 将更新后的锁文件同步到 .venv
```

#### 3. 代码检查、运行 CLI 与自动化测试

使用 `uv run` 可以免去手动 `source .venv/bin/activate` 的麻烦:

* 运行测试套件(pytest):

```sh
# 如果前面已经运行过 `uv sync --extra dev`, 可以直接:
uv run pytest

# 更稳妥的写法(即使还没 sync, uv run 也会自动确保 dev extra 就绪):
uv run --extra dev pytest

# 透传参数给 pytest(例如只跑某个文件并打印详细输出):
uv run --extra dev pytest tests/test_cli.py -v
```

* 运行静态检查(pyflakes):

```sh
uv run --extra dev pyflakes src tests
```

* 本地调试命令行工具 `freehand`:

```sh
uv run freehand --help
```

* 在多个 Python 版本下进行兼容性测试(例如验证最低版本 `3.10` 和 `3.12`):

```sh
uv run --python 3.10 --extra dev pytest
uv run --python 3.12 --extra dev pytest
```

#### 4. 打包构建(Build)

1. 检查与更新版本号:

   因为本项目配置了 `dynamic = ["version"]` 且指向 `freehand.__version__`, 发版前直接修改 `src/freehand/__init__.py` 中的 `__version__ = "x.y.z"` 即可.

2. 清理旧产物并执行构建:

```sh
rm -rf dist/
uv build
```

   * 背后做了什么: `uv build` 会创建一个干净的隔离构建环境, 安装 `[build-system]` 中指定的 `setuptools>=77`, 然后依次构建:

     - 源码分发包(sdist): `dist/freehand_ai-x.y.z.tar.gz`

     - 二进制轮子包(wheel): `dist/freehand_ai-x.y.z-py3-none-any.whl`

1. 验证打包内容(强烈建议):

   每次发版前, 检查一下 `[tool.setuptools.package-data]` 和 `license-files` 是否真被打进了 `.whl`:

```sh
# 查看 wheel 包内所有文件清单(.whl 本质上就是 zip 文件)
unzip -l dist/*.whl
# 或使用 python -m zipfile:
uv run python -m zipfile -l dist/*.whl
```

   确认输出中包含 `freehand/prompt.md`、`freehand/runtime/*.sh`、`freehand/web/*` 以及 `freehand_ai-x.y.z.dist-info/licenses/LICENSE` 等文件, 且版本号正确.

2. 本地隔离安装验证:

```sh
# 在不污染当前项目环境的情况下, 直接用生成的 wheel 跑一次 CLI 验证入口点是否正常
uvx --from dist/freehand_ai-*.whl freehand --help
```

#### 5. 发布(Publish)

PyPI 版本号不可覆盖(一旦上传失败或漏文件, 只能升版本号重传), 建议遵循"先 TestPyPI 演练, 再正式发布"的流程:

1. 先发布到 TestPyPI 预演(可选但推荐):

```sh
# PyPI 已废弃账号密码, 必须使用 API Token(从 test.pypi.org 后台生成)
UV_PUBLISH_TOKEN="pypi-你的TestPyPI_Token" uv publish --publish-url https://test.pypi.org/legacy/
```

   验证能否从 TestPyPI 安装:

```sh
uvx --index-url https://test.pypi.org/simple/ --extra-index-url https://pypi.org/simple/ --from freehand-ai freehand --help
```

2. 本地手动发布到正式 PyPI:

```sh
# 默认上传 dist/ 下的所有构建产物到 https://upload.pypi.org/legacy/
UV_PUBLISH_TOKEN="pypi-你的PyPI_Token" uv publish
```

   (或者先执行 `uv publish --dry-run` / 检查待上传文件, 确保没有多余的历史版本文件留在 `dist/` 中; 如果只想传特定版本, 可显式指定 `uv publish dist/freehand_ai-0.1.0*`).

3. 生产环境最佳实践: GitHub Actions + Trusted Publishing(OIDC 免密钥发布):

   在开源项目(如微软的这个仓库)中, 通常不在本地或 Secrets 里存放长期有效的 PyPI Token, 而是直接在 PyPI 后台配置 GitHub 仓库的 Trusted Publisher, 然后在 CI 工作流中直接执行:

```yaml
permissions:
  id-token: write  # 必须开启 OIDC 权限用于向 PyPI 换取临时短效令牌
  contents: read
steps:
  - uses: actions/checkout@v4
  - uses: astral-sh/setup-uv@v5
  - run: uv build
  - run: uv publish  # 无需 --token, uv 会自动检测 GitHub OIDC 并完成短期令牌认证与发布
```

------------------------------------------------------------------------------

------------------------------------------------------------------------------

------------------------------------------------------------------------------

------------------------------------------------------------------------------

------------------------------------------------------------------------------

------------------------------------------------------------------------------
