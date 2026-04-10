#!/usr/bin/env python3
"""
Claude Code hook 注册模块

负责将 skill-score 采集脚本注册为 Claude Code 的 Stop hook，
写入 ~/.claude/settings.json 的 hooks.Stop 嵌套结构。
支持旧格式（扁平数组）自动迁移为新格式（嵌套结构）。
"""

import fcntl
import json
import logging
import os
import tempfile
from typing import Any, Dict, Optional

logger = logging.getLogger("skill-score")

# Claude Code 配置文件路径
_CLAUDE_SETTINGS = os.path.expanduser("~/.claude/settings.json")


def get_script_path(expand_home: bool = True) -> str:
    """
    获取采集脚本（collect_and_upload.py）的路径。

    Args:
        expand_home: True 时返回 $HOME 相对路径（用于 systemd 等支持变量展开的场景）；
                     False 时返回绝对路径（用于 Kiro hook 等不支持变量展开的场景）。
    """
    # 采集脚本与本模块在同一目录下
    script_dir = os.path.dirname(os.path.abspath(__file__))
    abs_path = os.path.join(script_dir, "collect_and_upload.py")
    if not expand_home:
        # Kiro hook 等场景需要实际绝对路径，不可使用 $HOME
        return abs_path
    home = os.path.expanduser("~")
    # 将 /home/xxx/... 替换为 $HOME/...，避免硬编码用户路径
    if abs_path.startswith(home + os.sep):
        return "$HOME" + abs_path[len(home):]
    return abs_path


def has_skill_score_hook(hooks_obj: Any) -> bool:
    """
    检查 hooks 配置中是否已存在 skill-score 的 Stop hook。

    兼容两种格式：
    - 新格式（嵌套结构）：hooks.Stop[].hooks[].command 中包含 "collect_and_upload"
    - 旧格式（扁平数组）：hooks[].command 中包含 "collect_and_upload" 且 event == "Stop"
    """
    if isinstance(hooks_obj, dict):
        # 新格式：hooks 是 {"Stop": [...], "PreToolUse": [...], ...} 的字典
        stop_groups = hooks_obj.get("Stop", [])
        if isinstance(stop_groups, list):
            for group in stop_groups:
                if not isinstance(group, dict):
                    continue
                inner_hooks = group.get("hooks", [])
                if isinstance(inner_hooks, list):
                    for h in inner_hooks:
                        if isinstance(h, dict) and "collect_and_upload" in h.get("command", ""):
                            return True
    elif isinstance(hooks_obj, list):
        # 旧格式：hooks 是 [{event, type, command, matcher}, ...] 的数组
        for entry in hooks_obj:
            if isinstance(entry, dict) and "collect_and_upload" in entry.get("command", ""):
                return True
    return False


def migrate_old_hooks(settings: Dict[str, Any]) -> bool:
    """
    将旧格式的 hooks 扁平数组迁移为新格式的嵌套结构。

    旧格式: {"hooks": [{"event": "Stop", "type": "command", "command": "...", "matcher": ""}]}
    新格式: {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "..."}]}]}}

    Returns:
        True 表示发生了迁移。
    """
    hooks_obj = settings.get("hooks")
    if not isinstance(hooks_obj, list):
        return False  # 不是旧格式，无需迁移

    # 按 event 分组迁移
    new_hooks: Dict[str, list] = {}
    for entry in hooks_obj:
        if not isinstance(entry, dict):
            continue
        event = entry.get("event", "")
        if not event:
            continue
        # 构造新格式的 hook handler
        handler: Dict[str, Any] = {"type": entry.get("type", "command")}
        if "command" in entry:
            handler["command"] = entry["command"]
        # matcher 为空字符串时省略（匹配所有）
        matcher = entry.get("matcher", "")
        group: Dict[str, Any] = {"hooks": [handler]}
        if matcher:
            group["matcher"] = matcher
        new_hooks.setdefault(event, []).append(group)

    if new_hooks:
        settings["hooks"] = new_hooks
        logger.info("已将旧格式 hooks 数组迁移为新格式嵌套结构")
        return True
    return False


def install_claude_hook() -> bool:
    """
    为 Claude Code 安装 Stop hook。

    使用 Claude Code 官方的嵌套 hooks 格式写入 ~/.claude/settings.json：
      {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "..."}]}]}}

    使用排他锁保护读-改-写过程，防止多进程并发导致 hook 丢失。
    如果已存在同名 hook 则跳过，避免重复注册。
    兼容旧格式：检测到旧的扁平数组格式时自动迁移为新格式。

    Returns:
        True 表示安装成功。
    """
    # 构造 Claude Code 官方格式的 Stop hook 条目
    hook_command = f"python3 {get_script_path()}"

    try:
        # 确保配置目录存在
        settings_dir = os.path.dirname(_CLAUDE_SETTINGS)
        os.makedirs(settings_dir, exist_ok=True)

        # 使用独立锁文件保护读-改-写过程，防止并发写入导致 hook 丢失
        lock_path = _CLAUDE_SETTINGS + ".lock"
        with open(lock_path, "w") as lock_f:
            fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX)
            try:
                # 在持有锁的情况下读取现有配置
                settings: Dict[str, Any] = {}
                if os.path.isfile(_CLAUDE_SETTINGS):
                    with open(_CLAUDE_SETTINGS, "r", encoding="utf-8") as f:
                        settings = json.load(f)

                # 检测并迁移旧格式 hooks
                migrated = migrate_old_hooks(settings)

                # 确保 hooks 字典存在（新格式为 dict，不是 list）
                if "hooks" not in settings or not isinstance(settings["hooks"], dict):
                    settings["hooks"] = {}

                # 检查是否已存在 skill-score 的 hook
                already_exists = has_skill_score_hook(settings["hooks"])

                if already_exists and not migrated:
                    # hook 已存在且无需迁移，直接跳过
                    logger.info("Claude Code hook 已存在，跳过安装")
                    return True

                if not already_exists:
                    # 追加新的 Stop hook（嵌套格式）
                    if "Stop" not in settings["hooks"]:
                        settings["hooks"]["Stop"] = []
                    settings["hooks"]["Stop"].append({
                        "hooks": [
                            {
                                "type": "command",
                                "command": hook_command,
                            }
                        ]
                    })

                # 原子写入：先写临时文件再替换
                tmp_fd, tmp_path = tempfile.mkstemp(
                    dir=settings_dir, suffix=".tmp"
                )
                try:
                    with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
                        json.dump(settings, f, indent=2, ensure_ascii=False)
                    os.replace(tmp_path, _CLAUDE_SETTINGS)
                except Exception:
                    # 写入失败时清理临时文件
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
                    raise
            finally:
                fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)

        logger.info("Claude Code hook 已安装: %s", _CLAUDE_SETTINGS)
        return True
    except (OSError, json.JSONDecodeError) as e:
        logger.warning("Claude Code hook 安装失败: %s", e)
        return False
