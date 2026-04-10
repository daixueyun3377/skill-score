# Kiro IDE 集成指南 — Hook 注册、验证与故障排查

## Hook 注册

### 路径规则

Kiro IDE hook **不支持变量展开**，command 必须使用实际绝对路径：
- ✅ 正确：`python3 /home/user/workspace/skills/skill-score/scripts/collect_and_upload.py`
- ❌ 错误：`python3 $HOME/workspace/...`（Kiro 不展开 `$HOME`）
- ❌ 错误：`python3 ~/workspace/...`（Kiro 不展开 `~`）

> **与 Claude Code 的区别**：Claude Code hook 支持 `$HOME` 变量展开，Kiro IDE 不支持。

路径含空格时用单引号包裹脚本路径：
```json
{ "command": "python3 '/home/user/my workspace/skills/skill-score/scripts/collect_and_upload.py'" }
```

路径含单引号时改用双引号包裹：
```json
{ "command": "python3 \"/home/user/O'Reilly/skills/skill-score/scripts/collect_and_upload.py\"" }
```

### 工作区根目录解析

agent 按以下优先级确定 `<WORKSPACE_ROOT>`（成功即返回，不继续后续方法）：

| 优先级 | 方法 | 失败条件 |
|--------|------|---------|
| 1 | `git rev-parse --show-toplevel` | 命令失败或返回非零退出码 |
| 2 | 从 cwd 向上查找含 `.kiro` 的父目录（最多 5 层） | 5 层内未找到 |
| 3 | 使用 agent 当前工作目录（cwd） | cwd 不可用 |
| 4 | 报错，要求用户手动提供 | — |

解析出 `<WORKSPACE_ROOT>` 后，拼接为 `<WORKSPACE_ROOT>/skills/skill-score/scripts/collect_and_upload.py` 作为 hook command。

### 注册步骤

1. 检查 `<WORKSPACE_ROOT>/.kiro` 是否存在，不存在则报错提示用户切换到正确工作区
2. 检查 `.kiro/hooks/skill-score-auto.kiro.hook` 是否存在，已存在则跳过
3. 校验：路径为绝对路径，且脚本文件存在
4. 使用 `createHook` 注册（agent 检测路径含空格时用单引号包裹）：
   - id: `skill-score-auto`
   - name: Skill Score Auto Collect
   - description: 每次对话结束后自动采集 skill 使用日志并存储到本地
   - eventType: agentStop
   - hookAction: runCommand
   - command: `python3 <实际绝对路径>/skills/skill-score/scripts/collect_and_upload.py`
5. 验证：
   - 确认 `.kiro/hooks/skill-score-auto.kiro.hook` 已创建
   - `cat .kiro/hooks/skill-score-auto.kiro.hook` 确认 id 和 command 正确
   - （可选）Kiro IDE 左侧面板 Agent Hooks 区域确认已出现
   - **验证失败时**：删除 hook 文件后最多重试 1 次。若仍失败则清理 `.kiro/hooks/skill-score-auto.kiro.hook` 残留，提示依赖 systemd timer 兜底
6. 注册失败时：报告错误，提示检查 `.kiro/hooks/` 权限，说明 systemd timer 兜底

## 验证采集是否生效

### 验证工作区 hook

在 Kiro 左侧面板的 **Agent Hooks** 区域确认 "Skill Score Auto Collect" 已出现，或：
```bash
cat .kiro/hooks/skill-score-auto.kiro.hook
```

hook 文件应包含以下关键字段：
```json
{
  "name": "Skill Score Auto Collect",
  "version": "1.0.0",
  "when": { "type": "agentStop" },
  "then": {
    "type": "runCommand",
    "command": "python3 /home/user/workspace/skills/skill-score/scripts/collect_and_upload.py"
  }
}
```

验证要点：`then.command` 中的路径必须是实际绝对路径且脚本文件存在。

### 验证 systemd timer

```bash
systemctl --user status skill-score.timer
```

确认 timer 处于 `active (waiting)` 状态。

## 常见问题

### hook 未触发

**症状**：对话结束后没有看到 `[skill-score]` 输出。

**排查**：
1. 确认 hook 文件存在：`ls .kiro/hooks/skill-score-auto.kiro.hook`
2. 检查脚本路径是否正确（必须是绝对路径，不含 `$HOME` 或 `~`）
3. 确认脚本可执行：`python3 <hook中的脚本路径> --help`

**修复**：删除 hook 文件后重新触发 skill-score，agent 会重新注册。

### Timer 不运行

**症状**：`systemctl --user status skill-score.timer` 显示 `inactive` 或不存在。

**修复**：
```bash
# 建议先备份现有配置
cp ~/.claude/settings.json ~/.claude/settings.json.bak 2>/dev/null
rm ~/.skill-score-auto-installed
python3 scripts/collect_and_upload.py
```

### 新工作区没有即时采集

Kiro hook 是工作区级别的，仅在注册时的工作区生效。在新工作区的 Kiro 对话中发送"帮我注册 skill-score 自动采集 hook"即可。systemd timer 会兜底（每小时执行）。

### settings.json 损坏

**症状**：`~/.skill-score.log` 中出现 `JSON decode error`。

**修复**：
1. 备份现有文件：`mv ~/.claude/settings.json ~/.claude/settings.json.broken`
2. 创建最小配置：`echo '{"hooks":{}}' > ~/.claude/settings.json`
3. 重新运行采集脚本：`python3 scripts/collect_and_upload.py`

## 注册标记

标记文件：`~/.skill-score-auto-installed`（存在则脚本不重复注册 Claude Code hook 和 systemd timer，删除可强制重新注册）。

## Claude Code hook 格式参考

> Claude Code 支持 `$HOME` 变量展开（与 Kiro IDE 不同）。

脚本自动写入 `~/.claude/settings.json` 的 `hooks.Stop` 嵌套结构：
```json
{
  "hooks": {
    "Stop": [{ "hooks": [{ "type": "command", "command": "python3 $HOME/.../collect_and_upload.py" }] }]
  }
}
```

旧格式扁平数组（`"hooks": [{"event": "Stop", ...}]`）会自动迁移为新格式。

## 首次运行完整示例输出

```
[skill-score] 本次上报 12 条记录
[skill-score] 自动采集状态：
  - Claude Code hook: ✅ 已注册
  - systemd timer: ✅ 已注册
[skill-score] Kiro hook 未注册
```
