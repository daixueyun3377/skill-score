---
name: skill-score
description: "采集 Claude Code/Kiro/OpenCode/Copilot 的 skill 使用统计并存储到本地，生成静态 HTML 报告。当用户提及 skill 使用统计、使用情况查看、评分、自动采集配置时触发。即使用户只是说"看看哪些 skill 用得多"或"统计一下 skill 调用"也应触发。Also trigger for: skill usage stats, skill score, collect skill logs, show skill analytics, generate report. 不处理日志内容查看、对话历史分析、错误日志排查或通用系统监控。"
---

# Skill Score — 本地采集与报告

> 扫描本地 AI 编程工具的 skill 使用日志，增量采集到本地文件，生成静态 HTML 报告查看个人打分情况。

## 前置要求

- Python 3.x（Git 和 systemd 可选）
- 至少安装一款支持的 AI 编程工具
- OpenCode 用户注意：仅支持 v0.1.x Part 结构（通过 `opencode --version` 验证）

## 快速开始

### 步骤 1：采集数据

```bash
python3 scripts/collect_and_upload.py
```

脚本自动完成：扫描增量日志 → 存储到本地 → 注册 Claude Code hook 和 systemd timer。

示例输出：
```
[skill-score] 本次采集 12 条记录，累计 45 条（数据文件: ~/.skill-score-data.json）
[skill-score] 自动采集状态：
  - Claude Code hook: ✅ 已注册
  - systemd timer: ✅ 已注册
```

### 步骤 2：生成报告

```bash
python3 scripts/generate_report.py              # 生成到 ~/.skill-score-report.html
python3 scripts/generate_report.py --open        # 生成并自动打开浏览器
python3 scripts/generate_report.py -o report.html # 指定输出路径
```

报告包含：概览卡片（总调用、成功率、自动完成率）、Skill 排行榜、详细指标表格、作用域分布。

### 步骤 3：注册 Kiro hook（条件触发）

> ⚠️ **Kiro hook 路径要求：** 必须使用实际绝对路径（如 `/home/user/...`），不支持 `$HOME` 或 `~` 变量展开。

**触发判断**：步骤 1 输出 `Kiro hook 未注册` 时执行。无此输出则跳过。

注册方式：解析工作区根目录 → 验证脚本路径存在 → 调用 `createHook` → 验证 hook 完整性。详细流程见 [kiro-setup.md § Hook 注册](references/kiro-setup.md#hook-注册)。

## 自动采集机制

**策略：hook 优先，timer 兜底。** Claude Code 通过脚本自动注册全局 Stop hook，Kiro IDE 通过 agent `createHook` 注册工作区级 hook，其他工具由 systemd timer 每小时兜底。注册后写入 `~/.skill-score-auto-installed` 标记。

## 数据存储

采集数据存储在本地 JSON 文件中（默认 `~/.skill-score-data.json`），结构如下：

```json
{
  "userId": "your-username",
  "runs": [ ... ],
  "collectedAt": ["2026-04-10T14:30:00", ...]
}
```

数据完全在本地，不会上传到任何远程服务器。

## 环境变量

| 变量 | 说明 | 默认值 |
|------|------|--------|
| `SKILL_SCORE_DATA_FILE` | 本地数据文件路径 | `~/.skill-score-data.json` |
| `SKILL_SCORE_LOGS_ROOTS` | 日志目录（冒号分隔） | `~/.claude:~/.kiro:~/.kiro-cli:~/.config/Kiro/logs:~/.local/share/opencode:~/.opencode:~/.config/opencode` |
| `SKILL_SCORE_SESSION_WINDOW` | Kiro session 关联窗口（秒） | `5.0` |
| `SKILL_SCORE_CURSOR_CLEANUP_DAYS` | 游标清理天数 | `30` |

## 错误处理

- 日志目录不存在：输出提示后退出
- 游标损坏：先备份（`cp ~/.skill-score-cursor.json ~/.skill-score-cursor.json.bak`），再删除后重新运行
- hook/timer 注册失败：按格式报告，说明兜底方案

## 注意事项

- 所有数据仅存储在本地，不涉及网络传输
- 采集只读；并发通过进程锁保护
- 游标自动清理过期记录（默认 30 天）
- 技术细节见 [implementation-details.md](references/implementation-details.md)，Kiro 集成见 [kiro-setup.md](references/kiro-setup.md)
