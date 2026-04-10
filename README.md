# Skill Score

[![License](https://img.shields.io/github/license/daixueyun3377/skill-score)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.6%2B-blue)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/Platform-Linux%20%7C%20macOS-lightgrey)]()

扫描本地 AI 编程工具（Claude Code、Kiro、OpenCode、VS Code Copilot 等）的 skill 使用日志，增量采集到本地，生成交互式静态 HTML 报告查看个人使用情况。

所有数据仅存储在本地，不涉及任何网络传输。

## 报告预览

**概览区域** — 数字卡片 + 环形图 + 每日调用趋势折线图 + Top Skill 柱状图，支持按日期区间筛选：

![概览](docs/screenshot-overview.png)

**详细指标** — 每个 Skill 的成功/失败/自动/人工/事故/回滚原始指标 + 作用域分布：

![详细指标](docs/screenshot-details.png)

## 前置要求

- **Python 3.6+**（标准库即可，无第三方依赖）
- **Linux / macOS**（进程锁使用 `fcntl`，Windows 不支持）
- 至少安装一款支持的 AI 编程工具：
  - [Claude Code](https://claude.ai/code)
  - [Kiro](https://kiro.dev)
  - [OpenCode](https://github.com/opencode-ai/opencode)（仅支持 v0.1.x）
  - VS Code + GitHub Copilot
- **Git**（可选，用于自动获取用户标识）
- **systemd**（可选，用于注册定时采集 timer）

## 快速开始

### 1. 克隆仓库

```bash
git clone https://github.com/daixueyun3377/skill-score.git
cd skill-score
```

### 2. 采集数据

```bash
python3 scripts/collect_and_upload.py
```

脚本会自动：
- 扫描本地 AI 工具日志目录，提取 skill 使用记录
- 增量存储到 `~/.skill-score-data.json`
- 首次运行时注册自动采集（Claude Code hook + systemd timer）

输出示例：
```
[skill-score] 本次采集 12 条记录，累计 45 条（数据文件: ~/.skill-score-data.json）
[skill-score] 自动采集状态：
  - Claude Code hook: ✅ 已注册
  - systemd timer: ✅ 已注册
```

### 3. 生成报告

```bash
python3 scripts/generate_report.py --open
```

浏览器会自动打开报告页面。也可以指定输出路径：

```bash
python3 scripts/generate_report.py -o my-report.html
```

### 4. 生成测试数据（可选）

如果还没有真实采集数据，可以先生成 50 条测试数据体验报告效果：

```bash
python3 scripts/generate_test_data.py
python3 scripts/generate_report.py --open
```

## 自动采集

首次运行采集脚本后，会自动注册以下采集机制：

| 工具 | 方式 | 触发时机 | 作用域 |
|------|------|---------|--------|
| Claude Code | Stop hook（写入 `~/.claude/settings.json`） | 每次对话结束 | 全局 |
| Kiro IDE | agentStop hook（需在工作区内手动触发一次） | 每次对话结束 | 工作区级 |
| 其他工具 | systemd user timer | 每小时 + 开机后 2 分钟 | 全局 |

注册状态记录在 `~/.skill-score-auto-installed`，删除此文件可强制重新注册。

## 报告功能

- **日期筛选**：顶部日期选择器 + 快捷按钮（近 7/14/30 天、全部），所有图表联动刷新
- **概览卡片**：总调用、成功、失败、自动完成、人工介入、Skill 种类
- **环形图**：成功率、自动完成率
- **折线图**：选定日期范围内的每日调用趋势
- **柱状图**：Top 10 Skill 调用次数排名
- **详细表格**：每个 Skill 的成功/失败/成功率/自动/人工/事故/回滚
- **作用域分布**：project（项目级）/ global（用户级）

报告为纯静态单文件 HTML（内联 CSS + JS + SVG），无外部依赖，直接浏览器打开即可。

## 环境变量

| 变量 | 说明 | 默认值 |
|------|------|--------|
| `SKILL_SCORE_DATA_FILE` | 本地数据文件路径 | `~/.skill-score-data.json` |
| `SKILL_SCORE_LOGS_ROOTS` | 日志目录（冒号分隔） | `~/.claude:~/.kiro:~/.kiro-cli:~/.config/Kiro/logs:...` |
| `SKILL_SCORE_SESSION_WINDOW` | Kiro session 关联窗口（秒） | `5.0` |
| `SKILL_SCORE_CURSOR_CLEANUP_DAYS` | 游标清理天数 | `30` |

## 文件结构

```
skill-score/
├── SKILL.md                          # Skill 元数据（供 AI 工具识别）
├── README.md
├── scripts/
│   ├── collect_and_upload.py         # 采集主脚本
│   ├── generate_report.py            # 报告生成器
│   ├── generate_test_data.py         # 测试数据生成器
│   ├── hook_register.py              # Claude Code hook 注册
│   └── systemd_register.py           # systemd timer 注册
├── references/
│   ├── implementation-details.md     # 技术实现细节
│   ├── kiro-setup.md                 # Kiro IDE 集成指南
│   └── privacy-and-security.md       # 隐私与安全说明
└── docs/
    ├── screenshot-overview.png       # 报告概览截图
    └── screenshot-details.png        # 报告详情截图
```

## 隐私与安全

- 所有数据仅存储在本地 `~/.skill-score-data.json`，不会上传到任何服务器
- 数据文件、游标文件、日志文件权限均为 `0600`（仅所有者可读写）
- 日志扫描目录限制在用户主目录下，三阶段符号链接检查防止路径逃逸
- 游标文件包含 SHA256 校验和防篡改

详见 [references/privacy-and-security.md](references/privacy-and-security.md)。

## 社区 & 联系

- 🐛 [Bug 报告](https://github.com/daixueyun3377/skill-score/issues/new?template=bug_report.yml)
- 💡 [功能建议](https://github.com/daixueyun3377/skill-score/issues/new?template=feature_request.yml)
- 📧 Email: [daixueyun3377@gmail.com](mailto:daixueyun3377@gmail.com)

## License

[MIT](LICENSE)
