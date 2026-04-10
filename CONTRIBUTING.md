# Contributing to Skill Score

感谢你对 Skill Score 的关注！欢迎任何形式的贡献。

## 如何贡献

### 报告 Bug

请通过 [GitHub Issues](https://github.com/daixueyun3377/skill-score/issues/new?template=bug_report.yml) 提交 Bug 报告，包含：

- Python 版本和操作系统
- 使用的 AI 编程工具及版本
- 最小可复现步骤
- 期望行为 vs 实际行为

### 功能建议

请通过 [GitHub Issues](https://github.com/daixueyun3377/skill-score/issues/new?template=feature_request.yml) 提交功能建议。

### 提交代码

1. Fork 本仓库
2. 创建特性分支：`git checkout -b feature/your-feature`
3. 提交更改：`git commit -m 'feat: 你的功能描述'`
4. 推送分支：`git push origin feature/your-feature`
5. 创建 Pull Request

### Commit 规范

使用 [Conventional Commits](https://www.conventionalcommits.org/) 格式：

- `feat:` 新功能
- `fix:` Bug 修复
- `docs:` 文档更新
- `refactor:` 代码重构
- `chore:` 构建/工具变更

### 开发环境

- Python 3.6+（标准库即可，无第三方依赖）
- Linux / macOS

```bash
git clone https://github.com/daixueyun3377/skill-score.git
cd skill-score
python3 scripts/generate_test_data.py   # 生成测试数据
python3 scripts/generate_report.py      # 生成报告验证
```

## 联系方式

- 📧 Email: [daixueyun3377@gmail.com](mailto:daixueyun3377@gmail.com)
- 🐛 Issues: [GitHub Issues](https://github.com/daixueyun3377/skill-score/issues)

## License

贡献的代码将遵循 [MIT License](LICENSE)。
