# 技术实现细节

## 目录

- [代码结构](#代码结构)
- [采集流程](#采集流程)
- [并发与幂等](#并发与幂等)
- [游标清理策略](#游标清理策略)
- [Kiro 日志解析](#kiro-日志解析)
- [OpenCode 日志解析](#opencode-日志解析)
- [报告生成](#报告生成)

## 代码结构

脚本按职责拆分为四个模块，位于 `scripts/` 目录下：

| 模块 | 职责 |
|------|------|
| `collect_and_upload.py` | 主入口、核心采集逻辑、游标管理、日志解析、本地数据存储 |
| `generate_report.py` | 读取本地数据、统计分析、生成静态 HTML 报告 |
| `hook_register.py` | Claude Code hook 注册、检测、旧格式迁移 |
| `systemd_register.py` | systemd user timer/service 生成与注册 |

## 采集流程

脚本单次执行的完整流程：
1. 获取用户标识（git email → `$USER` → hostname）
2. 读取增量游标文件 `~/.skill-score-cursor.json`，确定上次扫描的字节偏移量
3. 扫描默认日志目录（`~/.claude`、`~/.kiro`、`~/.kiro-cli`、`~/.config/Kiro/logs`、`~/.local/share/opencode`、`~/.opencode`、`~/.config/opencode`、`~/.config/Code/.../github.copilot`）；若默认目录均无日志文件，自动探测各工具配置文件中的自定义日志路径
4. 提取 skill 使用记录
5. 追加到本地数据文件 `~/.skill-score-data.json`
6. 更新游标文件（原子写入），同时清理 30 天内未出现的文件路径记录

## 并发与幂等

- 进程级文件锁（`~/.skill-score.lock`）保证同一时刻只有一个实例执行采集
- Claude Code hook 注册使用文件锁保护读-改-写过程
- 游标保存使用临时文件 + 原子 rename，防止写入中断导致数据损坏
- systemd timer 注册具备幂等性：文件内容比对逻辑，无变更时不触发 daemon-reload

## 游标清理策略

游标文件中为每个日志文件维护独立的 `last_seen_at` 时间戳。
清理逻辑：
- 文件存在 → 保留，更新 `last_seen_at`
- 文件不存在且 `last_seen_at` 在 30 天内 → 保留
- 文件不存在且 `last_seen_at` 超过 30 天 → 丢弃

> 默认保留天数为 30 天，可通过环境变量 `SKILL_SCORE_CURSOR_CLEANUP_DAYS` 自定义。

## Kiro 日志解析

Kiro IDE 的 skill 使用通过两种日志行识别：
1. **Steering 文件加载**（被动）：`[Steering] ExistingFiles: .../skills/xxx/SKILL.md in <session-id>`
2. **DiscloseContext 激活**（主动）：`[DiscloseContext] Activating: {"name":"xxx"}`

DiscloseContext 行不含 session_id，通过 5 秒时间窗口与最近的 Steering Populating 行关联。
同一 session 中同一 skill 只记录一次。

## OpenCode 日志解析

OpenCode 的 skill 使用通过其 storage 目录中的 Part 文件识别。

### Skill 识别策略
1. **ToolPart（skill tool call）**：`type=tool, name=skill, input.name=<skill-name>` — 最可靠的信号
2. **ToolPart（其他 tool）**：output 中包含 `SKILL.md` 路径时提取 skill 名称
3. **TextPart**：content 中包含 "使用技能" 或 "SKILL.md" 关键词时提取

本实现基于 OpenCode v0.1.x 的 Part 文件结构。

## 报告生成

`generate_report.py` 读取 `~/.skill-score-data.json`，生成单文件 HTML 报告：
- 概览卡片：总调用次数、使用 Skill 数、成功率、自动完成率
- Skill 排行榜：按调用次数降序，含成功率、自动率、人工耗时、业务价值
- 作用域分布：global（用户级）vs project（项目级）

报告为纯静态 HTML（内联 CSS，无外部依赖），可直接用浏览器打开。

## 自动采集注册

| 工具 | 注册方式 | 触发时机 | 作用域 |
|------|---------|---------|--------|
| Claude Code | 脚本写入 `~/.claude/settings.json` Stop hook | 对话结束后 | 全局 |
| Kiro IDE | agent 通过 `createHook` 注册 agentStop hook | 对话结束后 | 工作区级 |
| 其他工具 | systemd user timer（兜底） | 每小时 + 开机后 2 分钟 | 全局 |

注册完成后写入 `~/.skill-score-auto-installed` 标记文件，删除可强制重新注册。

## 路径安全
- 日志扫描目录必须在用户主目录下
- 三阶段路径检查：日志根目录 `os.path.realpath` 校验 + glob 扫描前 + 文件读取前
- 防止符号链接逃逸

## 游标完整性
- SHA256 校验和防止偏移量被篡改
- 临时文件 + 原子 rename 防止写入中断
