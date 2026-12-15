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

## 抽取记录

skill 会相对于自身目录定位脚本。按默认用户级路径安装后，也可以手动运行同一个入口：

```bash
python3 ~/.omp/agent/skills/distill-myself/scripts/extract_interactions.py \
  --source omp \
  --output .ai-docs/distill-myself/interactions.jsonl \
  --summary .ai-docs/distill-myself/summary.md
```

省略 `--source` 时也**只读取 OMP**。OMP 工作流不会自动扫描 Codex 或 Claude Code 历史。

- 默认历史目录：`~/.omp/agent/sessions/**/*.jsonl`。
- 支持 `PI_CONFIG_DIR`、`PI_CODING_AGENT_DIR`、`OMP_PROFILE`（或旧版 `PI_PROFILE`），以及 Linux/macOS 已迁移的 `XDG_DATA_HOME/omp` 路径，不读取配置或凭据文件。
- `--omp-root /path/to/agent`：指定包含 `sessions/` 的 agent 目录。
- `--omp-sessions-dir /path/to/sessions`：直接指定会话目录，优先于 root 参数和环境变量。OMP 使用自定义 `--session-dir` 时传入同一路径。
- `--since YYYY-MM-DD` / `--until YYYY-MM-DD`：按时间筛选，包含起始日期，不包含结束日期。
- `--max-text-chars N`：限制 prompt/reply 长度；`--max-records N`：限制按时间排序后的记录数量。
- `--include-context-prompts`：保留默认过滤的 AGENTS/environment 上下文 prompt。

支持 OMP v1 线性会话和 v2/v3 树状会话。通过 `parentId` 在所有分支内配对，跳过首轮和没有前置回复的连续用户消息，排除 thinking、图片、工具调用与结果、内部消息、展开后的 skill 正文，以及标记为 `forkTrigger: task` 的子任务会话。只读取内联文本，不展开冷归档或 blob 引用；不同文件间复制的 fork 历史尚未去重。

## 可选兼容适配器

用户明确指定时，仍可抽取 Codex 或 Claude Code 历史：

```bash
python3 /path/to/distill-myself/scripts/extract_interactions.py \
  --source codex --output interactions.jsonl
python3 /path/to/distill-myself/scripts/extract_interactions.py \
  --source claude --output interactions.jsonl
```

Codex 读取 `~/.codex/sessions/` 与 `~/.codex/archived_sessions/`，Claude Code 读取 `~/.claude/projects/`。可用 `--codex-root` / `--claude-root` 覆盖路径。`--source all` 显式开启三个适配器。相较于原始上游脚本，默认行为从全部数据源改为仅 OMP。

如果希望在 Codex 中调用，将同一目录安装到 `~/.codex/skills/distill-myself`，使用 `$distill-myself` 并明确历史数据源。Claude Code 可安装到 `~/.claude/skills/distill-myself`，通过 `/distill-myself` 调用。这些安装与 OMP 相互独立。

## 输出与隐私

脚本生成 `interactions.jsonl`（数据源、会话路径与 ID、时间、分支内轮次、前置回复、用户 prompt），以及可选的 `summary.md`（数量、时间范围、工作目录）。随后 OMP 读取 `references/soul_schema.md` 并生成 `SOUL.md`。抽取过程不需要模型凭据或网络；画像分析在你已配置的 OMP 模型会话中执行。没有可配对的记录时，skill 会说明历史不足。

个人输出请保留在本机。Git 已忽略 `.ai-docs/`、`interactions.jsonl`、`summary.md` 和 `SOUL.md`。分享前请检查隐私，未经明确授权不要上传原始记录。

## 验证

测试仅在临时 HOME 中生成合成数据，包括仅安装 OMP 的环境，以及验证数据源隔离和兼容适配器的 Codex/Claude 记录：

```bash
python3 -m unittest discover -s tests -v
```

可选传入 OMP 可执行文件。测试会分别验证原生发现与 skill URI、执行文档中的抽取入口，并通过真实 CLI 调用 `/skill:distill-myself`，连接无凭据的本机回环 stub。stub 仅验证调用链，不验证模型分析或画像质量：

```bash
OMP_BINARY=/absolute/path/to/omp python3 -m unittest discover -s tests -v
```

会话与 skill 格式已对照 OMP v19.4.8 文档，原生冒烟测试使用 OMP v19.6.1。格式依据：[OMP skills 文档](https://github.com/can1357/oh-my-pi/blob/v19.4.8/docs/skills.md)、[OMP 会话文档](https://github.com/can1357/oh-my-pi/blob/v19.4.8/docs/session.md)、[OMP 路径实现](https://github.com/can1357/oh-my-pi/blob/main/packages/utils/src/dirs.ts)。

English README: [README.en.md](README.en.md)
