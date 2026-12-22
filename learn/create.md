
----------------------------------------------------------------------------------------

Q: 请使用具体的用户工作场景说明 cwd, project, git 根目录, 是否受信任之间的关系

可以把这几个概念放到具体的用户工作场景中理解. 假设用户的电脑上有如下目录:

```bash
/Users/alice/work/shop/              # Git 仓库根目录
/Users/alice/work/shop/src/          # 仓库中的子目录
/Users/alice/work/shop/tests/        # 仓库中的子目录
/Users/alice/work/notes/             # 普通目录, 不是 Git 仓库
```

## 场景一: 用户在 Git 仓库根目录启动 Freehand

用户执行:

```bash
cd /Users/alice/work/shop
freehand
```

此时:

```
cwd       = /Users/alice/work/shop
git 根目录 = /Users/alice/work/shop
project   = /Users/alice/work/shop
```

如果这是第一次在这个仓库中启动 Freehand:

```
session.trust(cwd) is None
```

交互界面会询问用户是否信任该目录.

如果用户选择信任: `trust = True` 那么会话配置中的: `"project_instructions": true`, 后续上下文可以包含:

```
/Users/alice/work/shop/AGENTS.md
/Users/alice/work/shop/CLAUDE.md
/Users/alice/work/shop/.agents/skills/...
/Users/alice/work/shop/.freehand/skills/...
```

如果用户选择不信任: `trust = False` 那么: `"project_instructions": false`, Freehand 仍然会在 `/Users/alice/work/shop` 中运行命令, 但不会把该项目的 AGENTS.md、CLAUDE.md 和项目 skills 放入模型上下文.

这里要注意:

```
project = /Users/alice/work/shop
git 根目录 = /Users/alice/work/shop
```

这两个路径恰好相同, 所以容易让人误以为它们永远是同一个概念.

## 场景二: 用户在 Git 仓库的子目录启动 Freehand

用户执行:

```bash
cd /Users/alice/work/shop/src
freehand
```

此时:

```
cwd       = /Users/alice/work/shop/src
git 根目录 = /Users/alice/work/shop
project   = /Users/alice/work/shop/src
```

通常 create() 会把当前 cwd 记录为会话的 project:

```json
{
    "cwd": "/Users/alice/work/shop/src",
    "project": "/Users/alice/work/shop/src"
}
```

但信任判断不是以 src 目录单独计算, 而是通过 `project_key(cwd)` 找到 Git 根目录:

```
git_root("/Users/alice/work/shop/src")
# /Users/alice/work/shop
```

因此, 信任记录使用的是: `/Users/alice/work/shop` 而不是: `/Users/alice/work/shop/src`. 这意味着用户一旦信任了整个仓库: `/Users/alice/work/shop` 从仓库中的 src、tests 或其他子目录启动 Freehand, 都会使用同一个信任决定.

但是, 模型实际执行命令的位置仍然是: `/Users/alice/work/shop/src`.

项目文件查找会从 Git 根目录开始, 一直到当前目录. 例如可能找到:

```
/Users/alice/work/shop/AGENTS.md
/Users/alice/work/shop/src/AGENTS.md
```

因此这个场景中有三条相关路径:

```
cwd       = 模型实际工作的目录
project   = 当前会话关联的目录
git 根目录 = 用于识别仓库身份和保存信任决定的目录
```

它们不一定相同.

## 场景三: 用户在仓库子目录中, 但还没有选择是否信任

用户执行:

```bash
cd /Users/alice/work/shop/tests
freehand
```

此时:

```
cwd       = /Users/alice/work/shop/tests
git 根目录 = /Users/alice/work/shop
project   = /Users/alice/work/shop/tests
trust     = None
```

None 表示用户还没有决定是否信任这个 Git 仓库.

交互模式会显示信任选择界面. 用户选择后, 记录的是仓库根目录:

```json
{
    "projects": {
        "/Users/alice/work/shop": "trusted"
    }
}
```

而不是:

```json
{
    "projects": {
        "/Users/alice/work/shop/tests": "trusted"
    }
}
```

这样做的原因是同一个仓库中的所有子目录应该共享一个信任边界, 避免用户进入 src、tests、docs 等目录时反复选择.

## 场景四: 用户在普通目录中启动 Freehand

用户执行:

```bash
cd /Users/alice/work/notes
freehand
```

假设 `/Users/alice/work/notes` 不是 Git 仓库, 那么:

```
cwd       = /Users/alice/work/notes
git 根目录 = None
project   = /Users/alice/work/notes
```

project_key(cwd) 会退回使用当前目录:

```
project_key(cwd)
# /Users/alice/work/notes
```

因此信任记录会使用: `/Users/alice/work/notes`
如果用户选择信任:

```json
{
    "projects": {
        "/Users/alice/work/notes": "trusted"
    }
}
```

如果用户选择不信任:

```json
{
    "projects": {
        "/Users/alice/work/notes": "untrusted"
    }
}
```

普通目录没有 Git 根目录, 所以 Freehand 只能把当前目录本身当作项目身份.

## 场景五: 用户选择不信任项目, 但仍然在项目中工作

用户在仓库中执行:

```bash
cd /Users/alice/work/shop
freehand
```

然后选择: `No, I do not trust this folder`, 此时:

```
cwd       = /Users/alice/work/shop
project   = /Users/alice/work/shop
git 根目录 = /Users/alice/work/shop
trust     = False
```

模型的工作目录仍然是: `/Users/alice/work/shop`, 所以它仍然可以在该目录中执行 bash 命令, 具体权限和用户相同. 但是: AGENTS.md 不会被加载, CLAUDE.md 不会被加载, 项目 skills 不会被列入上下文. 这个设计解决的是"项目指令是否可信"的问题, 不是文件系统沙箱问题.

也就是说:

不信任项目 != 禁止访问项目文件
不信任项目 = 不自动把项目指令交给模型

## 场景六: Web 会话使用独立 Git worktree

用户在 Web 界面中从项目: `/Users/alice/work/shop` 创建一个新分支: `feature/payment`

Freehand 先创建 Git worktree: `/Users/alice/.freehand/worktrees/shop/feature-payment-a1b2c3` 然后创建会话:

```
session.create(
    target,
    interactive=True,
    worktree={
        "project": Path("/Users/alice/work/shop"),
        "branch": "feature/payment",
        "base": "main",
    },
    web=True,
)
```

此时:

```
cwd       = /Users/alice/.freehand/worktrees/shop/feature-payment-a1b2c3
project   = /Users/alice/work/shop
git 根目录 = 通常是 worktree 对应的仓库根路径
trust     = 使用原项目 /Users/alice/work/shop 的信任状态
```

最重要的是:

模型实际修改 cwd 中的文件
会话归属于 project
信任关系来自原 project

例如模型执行: `touch src/payment.py`, 修改的是: `/Users/alice/.freehand/worktrees/shop/feature-payment-a1b2c3/src/payment.py`, 而不是: `/Users/alice/work/shop/src/payment.py`. 但在项目列表中, 这个会话仍然显示在: `/Users/alice/work/shop` 下面. 如果原项目已经受信任: `trust = True`, 工作树会话也可以加载原项目的项目指令. 如果原项目不受信任: `trust = False`, 工作树会话同样不会加载项目指令.

## 场景七: 没有项目的隔离会话

有些 Web 会话没有对应的项目目录, 例如用户从 Web 界面选择一个独立会话. 调用可能是:

```
session.create(
    None,
    interactive=True,
    web=True,
)
```

create() 发现: `cwd is None`, 就会创建专用工作目录: `/Users/alice/.freehand/workspaces/<session-id>`, 并强制: `project = False`, 最终:

```
cwd       = /Users/alice/.freehand/workspaces/<session-id>
project   = None
git 根目录 = None
trust     = 不加载项目指令
```

对应的会话信息类似:

```json
{
    "cwd": "/Users/alice/.freehand/workspaces/20261219-143012-a1b2c3",
    "project": null
}
```

这种会话:

- 不属于任何用户项目;
- 不加载任何项目级 AGENTS.md、CLAUDE.md 或 skills;
- 使用 Freehand 自己创建的 workspace;
- 仍然可以是交互式会话;
- interactive=True 和 project=False 可以同时存在.

## 场景八: 用户从仓库子目录创建会话, 但项目指令来自整个仓库

假设目录结构是:

```bash
/Users/alice/work/shop/
├── AGENTS.md
├── src/
│   └── AGENTS.md
└── tests/
```

用户在: `/Users/alice/work/shop/src` 启动 Freehand.

此时:

```
cwd       = /Users/alice/work/shop/src
git 根目录 = /Users/alice/work/shop
project   = /Users/alice/work/shop/src
trust     = 根据 /Users/alice/work/shop 判断
```

如果信任成立, context_block() 会调用: `project_files(cwd)`, 它会从 Git 根目录到当前目录查找项目指令, 因此可能加载:

```
/Users/alice/work/shop/AGENTS.md
/Users/alice/work/shop/src/AGENTS.md
```

这个设计允许:

- 仓库根目录提供全局项目规则;
- 子目录提供更具体的规则;
- 模型仍然在用户启动 Freehand 的 cwd 中工作;
- 信任决定只针对整个仓库保存一次.

这几个概念的关系, 可以用下面的关系总结:

* cwd
  模型实际执行 bash、读写文件的目录

* project
  会话所属的项目目录, 用于会话归类和记录项目关系

* git 根目录
  通过 git_root(cwd) 找到的仓库身份, 用于统一信任判断和查找项目文件

* trust
  用户是否允许该项目的 AGENTS.md、CLAUDE.md 和 skills 进入模型上下文

普通仓库根目录会话:

```
cwd       = /Users/alice/work/shop
project   = /Users/alice/work/shop
git 根目录 = /Users/alice/work/shop
trust     = True / False / None
```

仓库子目录会话:

```
cwd       = /Users/alice/work/shop/src
project   = /Users/alice/work/shop/src
git 根目录 = /Users/alice/work/shop
trust     = 针对 /Users/alice/work/shop 判断
```

Git worktree 会话:

```
cwd       = /Users/alice/.freehand/worktrees/shop/feature-a1b2c3
project   = /Users/alice/work/shop
git 根目录 = worktree 对应的 Git 仓库
trust     = 使用原项目的信任关系
```

无项目隔离会话:

```
cwd       = /Users/alice/.freehand/workspaces/<session-id>
project   = None
git 根目录 = None
trust     = 不加载项目指令
```

设计这些概念的核心原因是: 模型工作的实际目录、会话所属的项目和项目指令的信任边界, 在普通目录、仓库子目录、worktree 和隔离会话中可能不同, 因此不能用一个路径或一个布尔值同时表示它们.
