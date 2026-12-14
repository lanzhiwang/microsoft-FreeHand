#!/bin/sh
# ==============================================================================
# [语法] Shebang(释伴行): `#!` 后面紧跟解释器路径 `/bin/sh`.
# [作用] 指定操作系统使用系统默认的 POSIX 标准 shell(如 Debian/Ubuntu 上的 dash、
#        Alpine 上的 ash、macOS 上的 sh)来执行此脚本.
# [原因] 1. 极致的可移植性: 极简容器或某些 BSD/Linux 系统默认未安装 bash, 但几乎
#           所有类 Unix 系统都有 `/bin/sh`.
#       2. 本文档推荐通过 `curl ... | sh` 执行, 整个脚本严格遵守 POSIX sh 规范,
#           不使用 `[[ ]]`、`source`、数组、`pipefail`(旧版 dash 不支持)等 bash 扩展语法.
# ==============================================================================

# Install Freehand with uv, which also provides the Python it runs on; nothing else needs to be installed first.
#
#   curl -LsSf https://raw.githubusercontent.com/microsoft/FreeHand/main/install.sh | sh
#
# Freehand is built from its source on GitHub; it is not published on PyPI yet. FREEHAND_INSTALL_SPEC picks something
# else to install, for example a local checkout. Run it again, or `freehand update`, to upgrade.

# ------------------------------------------------------------------------------
# [语法] `set` 内建命令的选项组合, 等价于 `set -e` 加 `set -u`.
#        - `-e` (errexit): 任何命令返回非零退出码时立即退出脚本(但位于 `if`/`while`
#          条件测试中、`&&`/`||` 列表左侧、或前面有 `!` 取反的命令除外).
#        - `-u` (nounset): 引用未定义(unset)的变量时直接报错并退出, 而不是静默展开为空字符串.
# [作用] 开启"严格失败模式(Fail-fast)".
# [原因] 安装脚本涉及网络下载和环境配置, 如果前一步失败(如磁盘满、权限不足), 继续往下
#        执行可能导致不可预知的破坏; `-u` 则可以防止因变量名拼写错误导致诸如 `rm -rf /$TYPO`
#        之类的灾难性隐患.
# ------------------------------------------------------------------------------
set -eu

# ------------------------------------------------------------------------------
# [语法] 参数展开(Parameter Expansion): `${变量名:-默认值}`.
#        - 注意 `:-` 与 `-` 的区别: `:-` 表示当变量"未设置"或"值为空字符串"时使用默认值;
#          而 `-` 仅在变量"未设置"时使用默认值.
#        - 外层的双引号 `"..."` 用于防止变量值包含空格或通配符(`*`、`?`)时发生单词拆分或路径展开.
# [作用] 确定 Freehand 的安装源 `spec`. 如果用户传入了环境变量 `FREEHAND_INSTALL_SPEC`
#        (如 `FREEHAND_INSTALL_SPEC=./my-local-repo sh install.sh`), 则使用该值;
#        否则默认从 GitHub 仓库通过 git 协议安装.
# [原因] 1. 在 `set -u` 模式下, 直接写 `$FREEHAND_INSTALL_SPEC` 若未定义会直接报错崩溃,
#           使用 `${VAR:-default}` 是 `set -u` 下读取可选环境变量的标准安全写法.
#        2. 留出环境变量入口方便本地调试或指定特定分支, 而无需修改脚本源码.
# ------------------------------------------------------------------------------
spec="${FREEHAND_INSTALL_SPEC:-git+https://github.com/microsoft/FreeHand}"

# ------------------------------------------------------------------------------
# [语法] 变量赋值 `var="$OTHER_VAR"`. 等号两侧绝对不能有空格(否则会被解析为命令和参数).
# [作用] 在脚本内部修改 `PATH` 之前, 先把调用方(用户当前终端)原始的 `PATH` 备份到 `caller_path`.
# [原因] 后面安装 `uv` 后, 为了能让当前脚本立刻调用 `uv`, 脚本会临时修改自身的 `PATH`.
#        但脚本运行在子进程中, 子进程修改 `PATH` 不会影响到父 Shell(用户交互终端).
#        预先保存 `caller_path`, 是为了在脚本最后能准确判断"用户的终端里到底有没有配好 PATH",
#        从而决定是否需要打印提示信息.
# ------------------------------------------------------------------------------
caller_path="$PATH" # the PATH of the shell that ran this, which is where `freehand` is typed next

# ------------------------------------------------------------------------------
# [语法] 1. `if ...; then ... fi`: sh 的条件分支结构, 分号 `;` 用于分隔条件命令和 `then`.
#        2. `!`: POSIX 管道逻辑取反操作符, 将退出码 0 变为 1, 非 0 变为 0(且会抑制 `set -e`).
#        3. `command -v <cmd>`: POSIX 内建命令, 查找命令是否存在并输出其路径/定义.
#        4. `>/dev/null 2>&1`: I/O 重定向. `>` 等价于 `1>`(将标准输出 stdout 丢弃到黑洞设备
#           `/dev/null`); `2>&1` 将文件描述符 2(标准错误 stderr)复制到当前文件描述符 1 的指向.
#           顺序非常关键: 必须先 `>/dev/null` 再 `2>&1`, 若写反则 stderr 仍会输出到屏幕.
# [作用] 检测当前系统是否已经安装并可在 PATH 中找到 `uv` 命令; 如果找不到, 则进入安装流程.
# [原因] 1. 为什么用 `command -v` 而不用 `which`? `which` 是外部程序而非 POSIX 标准,
#           在极简容器中可能根本没装 `which`, 且不同系统下 `which` 的退出码行为不统一;
#           `command -v` 是 POSIX sh 原生内建命令, 更快且 100% 跨平台可靠.
#        2. 实现幂等性: 如果用户已安装 `uv`, 则跳过下载, 直接复用.
# ------------------------------------------------------------------------------
if ! command -v uv >/dev/null 2>&1; then
    echo "Installing uv (https://docs.astral.sh/uv/), which manages Freehand's Python environment..."

    # --------------------------------------------------------------------------
    # [语法] `if ... elif ... else ... fi` 多分支条件判断; `|` 管道将前一命令的 stdout 作为后一命令的 stdin.
    #        - `curl -LsSf` 参数解析:
    #          `-L`: 跟随 HTTP 重定向(301/302);
    #          `-s`: 静默模式(不显示下载进度条);
    #          `-S`: 配合 `-s` 使用, 虽然静默但出错时依然输出错误信息;
    #          `-f`: 遇到 HTTP 错误码(如 404/500)时直接失败返回非零状态码, 而不输出服务端返回的 HTML 错误页.
    #        - `wget -qO-` 参数解析:
    #          `-q`: 安静模式(不输出日志和进度);
    #          `-O-`: 将下载内容输出到标准输出(`-` 代表 stdout), 而非写入本地文件.
    #        - `>&2`: 将 `echo` 的标准输出重定向到标准错误(stderr).
    #        - `exit 1`: 立即终止脚本并返回退出码 1(Unix 惯例: 0 表示成功, 非 0 表示失败).
    # [作用] 优先尝试用 `curl`, 其次用 `wget` 下载 `uv` 官方安装脚本并直接交给 `sh` 执行;
    #        如果两者都没有, 则输出错误提示到 stderr 并退出.
    # [原因] 1. 环境兼容: macOS 默认自带 `curl` 但没有 `wget`, 而部分精简 Linux/BusyBox
    #           环境可能只有 `wget` 没有 `curl`, 两者都兼容能覆盖绝大多数系统.
    #        2. `curl -f` 至关重要: 如果不加 `-f`, 一旦网址 404, curl 会返回状态码 0 并把
    #           HTML 404 页面通过管道喂给 `sh` 执行, 产生莫名其妙的语法报错.
    #        3. 错误信息发往 `>&2` 是 Unix 命令行最佳实践, 避免错误信息混入正常输出流.
    # --------------------------------------------------------------------------
    if command -v curl >/dev/null 2>&1; then
        curl -LsSf https://astral.sh/uv/install.sh | sh
    elif command -v wget >/dev/null 2>&1; then
        wget -qO- https://astral.sh/uv/install.sh | sh
    else
        echo "error: neither curl nor wget is available to download uv" >&2
        exit 1
    fi

    # --------------------------------------------------------------------------
    # [语法] 1. 嵌套参数展开 `${XDG_BIN_HOME:-$HOME/.local/bin}`: 如果 `XDG_BIN_HOME` 未设置
    #           或为空, 则使用 `$HOME/.local/bin`; 冒号 `:` 是环境变量 `PATH` 的路径分隔符.
    #        2. `export PATH`: 将 `PATH` 变量标记为导出, 使其对后续启动的子进程可见.
    # [作用] 将 `uv` 安装器放置可执行文件的默认目录(遵循 XDG 规范的目录或 Cargo 旧目录)
    #        前置拼接到当前脚本的 `PATH` 中.
    # [原因] 1. 上一步 `| sh` 是在子进程中安装 `uv` 的, 它虽然会修改用户的 `~/.bashrc` 或
    #           `~/.profile`, 但无法改变当前正在运行的这个脚本进程的 `PATH`. 如果不手动在这里
    #           更新 `PATH`, 下一行执行 `uv tool install` 时就会报 `uv: not found`.
    #        2. 赋值与 `export` 分成两行写法(而非 `export PATH=...`), 是最保守的 POSIX/Bourne
    #           兼容风格(极古老的 Bourne shell 不支持赋值与 export 写在同一行).
    # --------------------------------------------------------------------------
    PATH="${XDG_BIN_HOME:-$HOME/.local/bin}:$HOME/.cargo/bin:$PATH"
    export PATH
fi

# ------------------------------------------------------------------------------
# [语法] 命令执行与双引号引用 `"$spec"`. 双引号确保即便 `$spec` 是包含空格的本地路径
#        (如 `/Users/me/My Projects/FreeHand`), 也会被完整当作一个参数传给 `uv`.
# [作用] 使用 `uv tool install` 在独立的隔离虚拟环境中安装 Freehand 命令行工具:
#        - `--upgrade`: 如果已安装过则升级到最新版本(实现脚本可重复运行的升级能力);
#        - `--python 3.12`: 指定运行环境为 Python 3.12(若系统没有, uv 会自动下载托管的 Python 3.12).
# [原因] 1. 不污染系统全局 Python 环境, 避免 pip 依赖地狱;
#        2. 由 uv 自动解决 Python 3.12 运行时, 实现脚本开头承诺的"无需预先安装任何依赖".
# ------------------------------------------------------------------------------
uv tool install --upgrade --python 3.12 "$spec" # warns, with the fix, if the command directory is not on PATH

# ------------------------------------------------------------------------------
# [语法] 1. `$(...)`: POSIX 标准的命令替换(Command Substitution), 执行括号内的命令并将其
#           标准输出捕获为字符串. 相比老旧的反引号 `` `...` ``, `$()` 支持嵌套且转义规则更直观.
#        2. `||`: 逻辑或短路操作符. 仅当左侧命令返回非零退出码时, 才执行右侧命令.
#           同时, 在 `||` 左侧的命令失败时, 不会触发 `set -e` 退出脚本.
#        3. 外层 `"$(...)"` 加上双引号防止路径含空格时发生拆分.
# [作用] 动态询问 `uv` 工具可执行文件的实际安装目录(如 `~/.local/bin`); 如果该子命令因
#        任何原因执行失败, 则静默回退到默认路径 `"$HOME/.local/bin"`.
# [原因] 用户可能通过 `UV_TOOL_BIN_DIR` 或 `XDG_BIN_HOME` 自定义了安装目录, 直接询问 `uv`
#        比硬编码路径更准确; 而 `|| echo ...` 则为极端情况提供了防崩溃兜底.
# ------------------------------------------------------------------------------
bin_dir="$(uv tool dir --bin 2>/dev/null || echo "$HOME/.local/bin")"

# ------------------------------------------------------------------------------
# [语法] 不带参数的 `echo` 输出一个空行(注意: 在 POSIX sh 中, 若要打印动态未知字符串推荐用
#        `printf '%s\n'`, 因为不同 sh 实现对 `echo` 处理 `-n` 或反斜杠 `\n` 可能有差异; 但对于
#        纯空白或不含反斜杠、不以 `-` 开头的固定 ASCII 字符串, `echo` 是完全安全且可移植的).
# [作用] 输出空行及安装完成提示标题.
# ------------------------------------------------------------------------------
echo
echo "Freehand is installed. Next:"

# ------------------------------------------------------------------------------
# [语法] 1. `case <值> in <模式1>) ... ;; <模式2>) ... ;; esac`: POSIX sh 的多分支模式匹配语句.
#           - 注意: `case` 使用的是 Shell 通配符(Glob, 如 `*`、`?`), 不是正则表达式!
#           - 每个分支末尾必须用双分号 `;;` 结束(相当于 C 语言 switch 中的 `break`).
#        2. `*":$bin_dir:"*)`: 模式中, 通配符 `*` 写在双引号外面以保持通配符语义, 而 `":$bin_dir:"`
#           写在双引号里面, 防止 `$bin_dir` 恰好含有 `*`、`?`、`[` 等字符时被误当作通配符解析.
#        3. `[ -f "$bin_dir/env" ]`: `[` 是 `test` 命令的别名(方括号内部左右必须留空格).
#           `-f` 判断路径是否存在且是一个普通文件(或指向普通文件的符号链接).
#        4. `\"$bin_dir/env\"`: 在双引号字符串内部使用反斜杠转义 `\"`, 以打印出字面量双引号.
# [作用] 检查用户调用脚本前的原始 `PATH`(即 `caller_path`)中是否已经包含了 `bin_dir`:
#        - 若已包含: 命中第一条空分支 `;;`, 什么都不输出(用户可直接运行 `freehand`).
#        - 若未包含: 检查是否存在 `$bin_dir/env` 脚本. 若存在, 提示用户用 `. "$bin_dir/env"`
#          在当前终端加载环境变量; 否则提示运行 `uv tool update-shell` 并重开终端.
# [原因] 1. "前后加冒号"的经典技巧 `":$caller_path:"` 匹配 `*":$bin_dir:"*`:
#           如果不加冒号直接匹配 `*"$bin_dir"*`, 当用户的 PATH 为 `/usr/bin:/home/u/.local/bin2`
#           时, `.local/bin` 会错误地匹配 `.local/bin2` 的前缀! 两边都加上分隔符 `:` 后,
#           就能 100% 精确匹配完整的 PATH 条目, 无论该目录处于 PATH 的开头、中间、末尾还是唯一项.
#        2. 为什么用 `case` 而不是 `[[ "$caller_path" == *"$bin_dir"* ]]` 或 `echo | grep`?
#           `[[ ... ]]` 是 bash 语法, POSIX sh 不支持; 而 `grep` 需要启动外部子进程且面临
#           正则特殊字符转义问题. `case` 是 POSIX sh 原生内建语法, 零开销且无特殊字符坑.
#        3. 提示命令中使用 `. "$bin_dir/env"` 而不是 `source "$bin_dir/env"`:
#           `.`(点命令)是 POSIX sh 标准写法(在当前 shell 上下文中执行脚本, 使环境变量生效),
#           在 sh、bash、zsh 中全部通用; 而 `source` 只是 bash/zsh 的别名, 在 `/bin/sh` 下会报错.
# ------------------------------------------------------------------------------
case ":$caller_path:" in
*":$bin_dir:"*) ;;
*)
    # uv's own installer adds the directory to the shell's startup files, which only new shells read
    if [ -f "$bin_dir/env" ]; then
        echo "  . \"$bin_dir/env\"     # or open a new terminal: $bin_dir is not on this shell's PATH yet"
    else
        echo "  uv tool update-shell   # then open a new terminal: $bin_dir is not on PATH yet"
    fi
    ;;
esac

# ------------------------------------------------------------------------------
# [作用] 打印后续登录认证和启动 Freehand 的快速指引命令, 至此脚本正常结束(默认退出码 0).
# ------------------------------------------------------------------------------
echo "  freehand login      # Continue with ChatGPT (or an API key: freehand login openai | anthropic)"
echo "  cd your/project && freehand"
