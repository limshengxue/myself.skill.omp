<div align="center">

# myself.skill.omp

与其放纵AI，不如蒸馏自己！

</div>

`myself.skill.omp` 可以在 [Oh My Pi（OMP）](https://github.com/can1357/oh-my-pi) 中原生运行。从本机 OMP 对话记录中抽取“用户 prompt + 上一轮 assistant 回复”，再由 OMP 分析职业信号、工作习惯、沟通风格、技术特长、协作偏好与边界，生成实用的 `SOUL.md`。Codex 与 Claude Code 仅作为可选历史记录适配器，无需安装它们。

仓库只包含 skill 实现、合成测试和画像结构，不包含任何个人对话或生成的画像。

## 在 OMP 中安装

需要 OMP 和 Python 3.10+，抽取脚本只使用 Python 标准库。安装到 OMP 原生的用户级 skills 目录：

```bash
mkdir -p ~/.omp/agent/skills
git clone https://github.com/limshengxue/myself.skill.omp.git ~/.omp/agent/skills/distill-myself
```

也可以安装到项目的 `.omp/skills/distill-myself`。如果已经 clone 到其他位置，将仓库复制到上述任一目录，保持 `SKILL.md`、`scripts/` 和 `references/` 在一起。使用 OMP 命名 profile 或自定义 agent 目录时，安装到对应 profile/agent 目录的 `skills/distill-myself`。

安装后启动新的 OMP 会话。在 skill 命令开启时（默认开启），输入：

```text
/skill:distill-myself 分析我的本机 OMP 历史记录，在当前目录生成 SOUL.md。
```

也可以用自然语言要求 OMP 使用 `distill-myself`。OMP 通过根目录的 `SKILL.md` 发现 skill，不依赖可选的 Codex 元数据 `agents/openai.yaml`。

## 可扩展画像流程（默认）

skill 会相对于自身安装目录定位脚本，也可以手动运行同一个入口：

```bash
python3 ~/.omp/agent/skills/distill-myself/scripts/profile_history.py \
  --source omp \
  --cache .ai-docs/distill-myself/cache.sqlite3 \
  --output .ai-docs/distill-myself/digest.json
```

首次运行会流式扫描全部符合条件的 OMP 文件，分小批事务写入 SQLite。包含真实首条 prompt 和只有一轮的会话；没有前置回复时 `previous_agent_reply` 为 `null`。中断后重跑同一命令，会从已提交的逐文件字节检查点继续。刷新时完整枚举文件元数据，未变化文件复用持久化指纹与摘要，不重新打开对话文件；变化或消失的文件会使旧证据失效。明确的文件变化或消失竞态只延后该文件，排除其证据并在 `coverage.deferred_files` 中计数，其余文件继续完成。下次运行会从头重试仍存在的文件，仍不存在的则移除；权限、磁盘及 SQLite 错误仍会使运行失败。请保留缓存，同一个缓存同时只运行一个进程。

OMP **只分析有界 digest**，不需要读取全部原始记录或数据库。默认最多 **64 条记录、48,000 个序列化 Unicode 字符**，包括元数据。规范化后的精确去重单独保留出现频率，有限 MinHash 桶减少近重复证据；项目与月份候选、近期记录、预留的明确纠正保留多样性。这是近似选择，固定预算无法覆盖全部项目或例外。

进度写到 stderr，显示阶段、已处理/复用/变化/延后数量和耗时。TTY 默认每 5 秒心跳，重定向时每 30 秒，不包含对话内容、私有路径、虚构总量或 ETA。stdout 只输出一条 JSON 指标。`--quiet` 关闭进度，`--progress-interval SECONDS` 设置心跳间隔。如果 OMP 工具缓冲输出，agent 也应向用户转达有意义的进展。

常用参数：

- 默认历史目录：`~/.omp/agent/sessions/**/*.jsonl`；支持 OMP profile、agent 目录及已迁移的 XDG 默认路径，不读取配置或凭据。
- `--omp-root /path/to/agent` 指定 agent 目录；`--omp-sessions-dir /path/to/sessions` 直接覆盖会话目录（OMP 使用自定义 `--session-dir` 时用后者）。
- `--batch-size 250` 控制事务工作单元；`--cache` 指定持久化本地索引。
- `--max-records 64`（最大 256）与 `--max-digest-chars 48000` 限制模型输入；字符数是文本预算代理，不等同于精确模型 token 数。
- `--since YYYY-MM-DD` / `--until YYYY-MM-DD` 筛选缓存证据，包含起始日期、不包含结束日期，不缩减首次完整文件扫描。
- `--include-context-prompts` 保留通常被过滤的 AGENTS/environment prompt，并使旧解析检查点失效。

支持 OMP v1/v2/v3 的分支感知配对，排除工具结果、thinking、图片、展开的 skill 正文和子任务会话。只读取内联文本；超过 2 MiB 的行会跳过并计数，不展开冷归档或 blob 引用。元数据复用是快速路径，并非逐字节一致性验证。SQLite 分批提交可恢复中断前已提交的工作，不构成独立的断电保护保证。详见[算法、边界与基准测试](references/scalable_extraction.md)。

## 可选兼容适配器

原始 `scripts/extract_interactions.py` 保留为显式兼容导出入口，配对契约不变（仍跳过首轮 prompt）。用户明确指定时，可抽取 Codex 或 Claude Code 历史：

```bash
python3 /path/to/distill-myself/scripts/extract_interactions.py \
  --source codex --output interactions.jsonl
python3 /path/to/distill-myself/scripts/extract_interactions.py \
  --source claude --output interactions.jsonl
```

Codex 读取 `~/.codex/sessions/` 与 `~/.codex/archived_sessions/`，Claude Code 读取 `~/.claude/projects/`。可用 `--codex-root` / `--claude-root` 覆盖路径。`--source all` 显式开启三个适配器。相较于原始上游脚本，默认行为从全部数据源改为仅 OMP。

如果希望在 Codex 中调用，将同一目录安装到 `~/.codex/skills/distill-myself`，使用 `$distill-myself` 并明确历史数据源。Claude Code 可安装到 `~/.claude/skills/distill-myself`，通过 `/distill-myself` 调用。这些安装与 OMP 相互独立。

## 输出与隐私

`digest.json` 包含覆盖范围、预算、选择数量和本地证据摘录，供 OMP 按未改动的 `references/soul_schema.md` 分析。只有命令成功且 `status: complete` 时才能分析。刷新期间输出为空的 `refresh_incomplete` 标记，避免失败或中断后仍把旧证据当作最新结果。`SOUL.md` 由 OMP 生成，抽取器不调用模型。

SQLite 缓存包含本地私有摘录、标识、工作目录和指纹。默认缓存、digest 与中间文件都在 Git 忽略的 `.ai-docs/` 下；自定义路径也应保持私有且不提交版本控制。在 POSIX 上新缓存与输出仅允许所有者访问。删除缓存即可丢弃索引，换一个新缓存路径会重新扫描。抽取不需要网络或模型凭据，分析在你配置的 OMP 模型会话中执行。

出现频率统计记录条目，可能包括复制的 fork 历史，不代表独立确认。没有证据时应说明历史不足，不能凭空生成画像。

## 验证

测试只使用合成数据，覆盖原有数据源隔离与兼容适配、分批恢复、刷新零读取、更新与删除、分支配对、首条 prompt、时间多样性、热点桶比较上限、罕见纠正、预算及进度隐私：

```bash
python3 -m unittest discover -s tests -v
```

可选传入 OMP 可执行文件。测试会分别验证原生发现与 skill URI、执行文档中的抽取入口，并通过真实 CLI 调用 `/skill:distill-myself`，连接无凭据的本机回环 stub。stub 仅验证调用链，不验证模型分析或画像质量：

```bash
OMP_BINARY=/absolute/path/to/omp python3 -m unittest discover -s tests -v
```

可复现的 100,000 会话合成基准会通过同一画像 CLI 连续运行两次：

```bash
python3 scripts/benchmark_profile.py --sessions 100000
```

报告子进程墙钟时间、峰值 RSS、打开/复用数量及所选项目、月份和主题多样性。[测量细节与限制](references/scalable_extraction.md)。

会话与 skill 格式已对照 OMP v19.4.8 文档，原生冒烟测试使用 OMP v19.6.1。格式依据：[OMP skills 文档](https://github.com/can1357/oh-my-pi/blob/v19.4.8/docs/skills.md)、[OMP 会话文档](https://github.com/can1357/oh-my-pi/blob/v19.4.8/docs/session.md)、[OMP 路径实现](https://github.com/can1357/oh-my-pi/blob/main/packages/utils/src/dirs.ts)。

English README: [README.en.md](README.en.md)
