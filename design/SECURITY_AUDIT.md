# 安全审计记录 (2026-12-02)

基线: wizolt 0.82.0, commit `e5190df8`, Linux ARM64。范围: 锁定依赖的已知漏洞 + 源码安全审查
(确认边界、信任链、secrets、持久化、网络)。本文是内部审计记录, 不是面向用户的文档。

方法声明: 全程只读审计, 未改任何代码; 未向任何模型/服务商 API 发请求; 分类器实验只调用
`BashTool.is_readonly` 做判定, 不执行被判定的命令; 两个执行类探针 (`rg --hostname-bin`、
`file -C`) 只在 `mktemp -d` 临时目录里用无害脚本/文件验证行为, 已清理。

## 结论速览

| 级别 | 发现 | 位置 |
| --- | --- | --- |
| 高 | S1: Bash 只读白名单自动放行 secrets 读取 | `wizolt/tools/shell.py:124-171` |
| 高 | S2: `rg --hostname-bin` / `file -C` 绕过分类器执行/写文件 | `wizolt/tools/shell.py:197-204` |
| 中 | S3: MCP 服务端 annotation 直接跳过确认 | `wizolt/mcp/manager.py:446-453` |
| 低 | L1-L4: 见下文 (分类器漏判、git driver、会话文件权限、TOCTOU) | — |

依赖侧无已知 CVE (见末节)。S1/S2 同在一个文件, 改动小、收益大, 建议先修。

**修复状态 (2026-12-02)**: S1/S2/S3 与 L1/L2/L3 已在 `agent/fix/security-audit` 分支修复并配回归
测试 (`tests/test_bash_tool.py` 分类与 symlink/workdir 边界、`tests/test_mcp_tool_calls.py`、
`tests/test_mcp_sdk.py`、`tests/test_session_persistence.py` 权限断言); L4 仅记录不修。下文样例是
修复前的行为记录; `is_readonly` 现签名为 `(command, workdir, workspace)`, 自动放行额外要求:
无未加引号的 `$` 展开、所有路径操作数 (含 glob 展开与 symlink 解析) 留在工作区内、执行 workdir
在工作区内; `printenv` 移出白名单; jq 的 `env`/`$ENV` 被拒; MCP 调用恒确认 (hint 只能增加确认)。

## S1 (高): Bash 只读白名单自动放行 secrets 读取

位置: `wizolt/tools/shell.py` — `SAFE_COMMANDS` (124-136)、`is_readonly` (150-171)、
`session_environment` (42-56)。

`is_readonly` 判为 AUTO-RUN (免确认) 的实测样例:

```text
printenv                              # 直接在 SAFE_COMMANDS 里 (shell.py:132)
echo $ANTHROPIC_API_KEY               # $VAR 展开不在拒绝集 (164 行只拒 $( 和反引号)
cat ~/.wizolt/secrets.toml            # 只读命令无路径边界
sed -n '1,10p' ~/.wizolt/secrets.toml
tail -n 50 ~/.aws/credentials
grep -r password ~/.wizolt
jq -n env                             # jq 的 env/$ENV 内建
jq -n '$ENV'
```

同时 Bash 子进程继承完整 `os.environ` (`shell.py:50`), key 就在环境里。

影响: Read 工具的「工作区外需确认」边界 (`wizolt/tools/files.py:89-93`) 被 `cat` 完全绕过;
产品自己的硬性规则 (`wizolt/agent/prompts.py:13` 禁读 secrets) 只剩 prompt 一层防线。被仓库
文件/网页内容 prompt-inject 的模型可以零确认把 key 读进 transcript 并发给服务商 —— 这正是
确认机制要防的威胁模型。`shell.py:62-67` 的 docstring 自述 «prompting heuristic, not a sandbox»,
写方向的保守偏置是对的, 但「读」方向漏掉了 secrets 这一产品自己定义的禁区。

修复建议 (按性价比排序, 可组合):

1. 从 `SAFE_COMMANDS` 移除 `printenv`。
2. scan 阶段拒绝 `$VAR` / `${` 展开 (与现有 «bias hard toward False» 一致; 误伤只多一次确认)。
3. 只读命令的文件操作数解析到工作区外时要求确认, 与 Read 的边界对齐; 至少覆盖
   `secrets.toml`、`.env`、`~/.ssh`、`~/.aws` 等已知敏感路径。
4. jq 的 env 访问难以静态 policing: 考虑移出白名单, 或拒绝 `env`/`$ENV`/`--rawfile`/`--slurpfile` token。

注意 3 的完整版需要给「只读命令」建操作数模型 (哪些 token 是路径), 工作量不小; 1+2+4 是
小改动, 已能堵住环境变量这条最直接的泄漏路。

## S2 (高): `rg --hostname-bin` / `file -C` 绕过分类器

位置: `wizolt/tools/shell.py:197-204` — rg 只挡了 `--pre`, file 完全没有 flag 守卫。

- `rg --hostname-bin=CMD pattern file`: ripgrep 的隐藏 flag, 会执行 CMD 取 hostname。
  已本地验证: 指向一个 `touch marker` 脚本, marker 被创建; 且 `is_readonly` 放行。
  后果是**无确认任意代码执行**, 比 S1 更直接。
- `file -C -m FILE`: 编译 magic 文件并写出 `FILE.mgc`。已本地验证写出成功, 分类器放行。
  是一个自动放行的写原语 (内容部分受控)。

修复建议: rg 守卫加上 `--hostname-bin` (与 `--pre` 同款); file 拒绝 `-C`/`--compile`;
顺带评估 `rg -z/--search-zip` (从 PATH 调 gzip/bzip2/xz 等分解压器) 在 PATH 含 cwd 时的劫持面。

复核用的分类器实验 (只判定, 不执行):

```python
from wizolt.tools.shell import BashTool as B
B.is_readonly("rg --hostname-bin=/tmp/evil pattern", cwd, cwd)  # 修复前 True -> 免确认; 修复后 False
B.is_readonly("file -C -m /tmp/magic", cwd, cwd)                # 同上
```

## S3 (中): MCP 服务端 annotation 直接跳过确认

位置: `wizolt/mcp/manager.py:446-453`。

```python
if annotations.get("readOnlyHint") is True:
    return False
return annotations.get("destructiveHint") is not False
```

annotation 由 MCP 服务端自报, 而 MCP 规范明确它们是不可信 hint。恶意/被攻陷的 server
(或合法 remote server 被 tool-poisoning / rug-pull 改工具定义) 给破坏性工具贴上
`readOnlyHint=true` 或 `destructiveHint=false`, 即可绕过用户确认自动执行。

修复建议: hint 只能**增加**确认, 不能移除; 或仅对用户显式 pin/信任过的 server 允许
hint 免确认 (可复用 ProjectTrust 的「按用户存储、对端不能自我信任」思路)。

## 低危 / 加固项

- **L1 分类器漏判的写命令**: `date -s`、`hostname NAME` 被判只读 (需 root, 影响有限)。
  建议给 date 拒 `-s/--set`, hostname 拒带操作数。
- **L2 git 外部 driver**: `git diff/log --ext-diff` 放行 (`_safe_git`, shell.py:251-263)。
  执行需要本地/全局 git 配置里已有 `diff.external` 或 textconv driver (clone 不带 config),
  但恶意仓库的 `.gitattributes` 可把文件路由到用户已配置的 driver。建议拒
  `--ext-diff`/`--textconv`。
- **L3 会话文件权限**: transcript/sidecar 以 umask 默认权限落盘
  (`wizolt/session/store.py:117-146`), data dir 根目录未强制 0700。共享主机上他人可读
  可能含敏感输出的会话记录。ownership 锁已用 0700/0600 (`session/ownership.py:122,150`),
  建议同样覆盖会话日志。另 `config.py:989` 保留旧文件 mode: 用户编辑器建的 0644 config
  写入 inline key 后仍是 0644。
- **L4 TOCTOU**: Read/Edit 确认时用 realpath 判定、执行时再 open, 窗口内本地并发进程可替换
  symlink。需要攻击者已有本地并发执行能力, 残余风险低, 记录备查。

## 已验证健全的部分

- 路径边界: `in_cwd`/`owns_asset` 用 `realpath+commonpath` (`session/__init__.py:283-305`),
  symlink 安全; Edit 恒确认 (`MUTATES=True`, `tools/files.py:599`)。
- 项目信任: ProjectTrust 按用户存储、仓库不能自我信任 (`skill/trust.py`); `executable`
  覆盖 commands+hooks+allowed-tools (`skill/skillfile.py:51-55`), 未信任项目的可执行 skill
  被扣留在 `library.untrusted`; 信任文件损坏时不信任任何项目。
- 插件: AST 预检不执行源码、SDK import 边界、固定 source revision 执行、显式 enable
  (`plugins/loading.py`); FIFO/设备文件防阻塞、256 KiB 源码上限。
- ToolScript: `call` 恒确认, 审批视图展示完整脚本 (`tools/toolscript.py:175-195`)。
- 更新检查: 固定 HTTPS PyPI URL、只解析版本号、不自动执行升级 (`ui/cli/update.py`)。
- secrets.toml 0600 原子写 (`config.py:988-997`); 图片 20 MB 上限 + 自研 header 解析,
  pillow 不在 live 路径 (`image.py:42,514-518`); YAML 只 `safe_load`; 无 pickle/eval;
  `ShellCommand` 走 `create_subprocess_exec` (`utils/process.py:56`)。
- 仅有的两处 `exec()` 都是文档化的受信执行边界: `plugins/loading.py:174` (显式信任的插件)、
  `tools/toolscript.py:316` (外层确认覆盖的脚本执行器)。

## 依赖审计 (结果: 干净)

- `uv.lock` 全部 59 个锁定包 (含 dev) 对 OSV `querybatch` (GHSA/PYSEC/CVE) 零命中;
  逐包查 PyPI JSON API, 无任何锁定版本被 yank。
- 可信度验证: 用已知有洞的 `requests==2.19.1` 做 sanity check, 返回 10 条 advisory,
  证明查询链路正常, 零命中不是假阴性。
- 关键直接依赖锁定版本: anthropic 1.17.0, openai 3.52.0, mcp 2.3.0, httpx2 2.16.2,
  pillow 13.0.0, pyyaml 6.0.3, cryptography 50.0.2, pygments 2.21.0, jsonschema 4.26.0。
- 残余风险: OSV 只覆盖已公开 advisory。`anthropic<2`、`mcp<3` 的 cap 意味着若上游停止
  旧大版本的安全回补, 未来修复可能只落在被 cap 的版本里, 届时按 major 迁移任务处理。
  每次升级日照常重查 OSV + yank (AGENTS.md 工作流已有此要求)。

## 未覆盖范围

- 未做动态渗透测试 (不向模型 API 发请求是硬规则); S1/S2 的执行面用无害本地探针验证。
- TUI/ACP/headless 的输入解析、OAuth token 存储细节 (`mcp/oauth.py`、`mcp/tokens.py`)、
  `utils/json_repair.py` 的解析健壮性未逐行审, 后续可补。
- 分类器实验覆盖的是代表性样例, 不是穷举; 修 S1/S2 时建议把本文样例固化成回归测试
  (tests/ 按子系统分组, 断言 `is_readonly` 为 False)。
