#!/usr/bin/env python3
"""
Skill Score 增量采集脚本
扫描本地 AI 编程工具的 skill 使用日志，提取增量记录并存储到本地。

增量机制：
    通过 ~/.skill-score-cursor.json 记录每个日志文件的已扫描偏移量（字节数）
    每次只从上次偏移位置开始读取新增内容

使用方式：
    python3 collect_and_upload.py          # 采集并存储到本地
    python3 generate_report.py             # 生成静态 HTML 报告

环境变量：
    SKILL_SCORE_LOGS_ROOTS - 日志根目录列表，冒号分隔（默认 ~/.claude:~/.kiro:~/.kiro-cli）
    SKILL_SCORE_DATA_FILE  - 本地数据文件路径（默认 ~/.skill-score-data.json）
"""

import fcntl
import glob
import hashlib
import json
import logging
import os
import platform
import re
import subprocess
import sys
import tempfile
from typing import Any, Dict, List, Optional, Sequence, Tuple

# ==================== 日志配置 ====================

# 持久化日志文件，便于后台运行时排查故障
LOG_FILE = os.path.expanduser("~/.skill-score.log")
logging.basicConfig(
    filename=LOG_FILE,
    level=logging.WARNING,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("skill-score")

# 限制日志文件权限为仅所有者可读写（防止其他用户读取上报记录）
if os.path.exists(LOG_FILE):
    try:
        os.chmod(LOG_FILE, 0o600)
    except OSError:
        pass

# ==================== 配置常量 ====================

# SKILL.md front-matter 解析时最大读取行数
_FRONTMATTER_MAX_LINES = 20
# Kiro 日志 DiscloseContext 与 Steering 行的 session 关联时间窗口（秒），可通过环境变量自定义
_SESSION_ASSOC_WINDOW_SEC = float(os.environ.get("SKILL_SCORE_SESSION_WINDOW", "5.0"))

# ==================== 配置 ====================

# 本地数据存储文件（采集结果保存到此文件，供 generate_report.py 读取生成报告）
DATA_FILE = os.path.expanduser(
    os.environ.get("SKILL_SCORE_DATA_FILE", "~/.skill-score-data.json")
)
# 日志根目录列表（支持同时扫描多个 AI 编程工具的日志）
# 可通过 SKILL_SCORE_LOGS_ROOTS 环境变量自定义，多个路径用冒号分隔
# 默认覆盖：Claude Code、Kiro CLI、Kiro IDE、OpenCode、VS Code Copilot
_DEFAULT_LOGS_ROOTS = ":".join([
    "~/.claude",                                          # Claude Code
    "~/.kiro",                                            # Kiro IDE（配置/skills）
    "~/.kiro-cli",                                        # Kiro CLI
    "~/.config/Kiro/logs",                                # Kiro IDE（会话日志，纯文本 .log 格式）
    "~/.local/share/opencode",                            # OpenCode（XDG 标准数据目录）
    "~/.opencode",                                        # OpenCode（旧版数据目录）
    "~/.config/opencode",                                 # OpenCode（配置目录，含 skills）
    "~/.config/Code/User/globalStorage/github.copilot",   # VS Code Copilot (Linux)
    "~/.config/Code/User/globalStorage/github.copilot-chat",  # VS Code Copilot Chat (Linux)
])
LOGS_ROOTS = [
    os.path.expanduser(p.strip())
    for p in os.environ.get("SKILL_SCORE_LOGS_ROOTS", _DEFAULT_LOGS_ROOTS).split(":")
    if p.strip()
]
# 增量游标文件，记录每个日志文件的已扫描字节偏移量
CURSOR_FILE = os.path.expanduser("~/.skill-score-cursor.json")
# 进程级锁文件，防止多实例并发采集产生重复数据
LOCK_FILE = os.path.expanduser("~/.skill-score.lock")

# ==================== Skill 提取正则 ====================

# 匹配 "使用技能：xxx" 或 "Using skill: xxx" 格式（支持出现在行中间）
SKILL_TRIGGER_PATTERNS = [
    re.compile(r"(?:使用技能[:：]|Using skills?:)\s*(.+?)\s*$", re.IGNORECASE),
]
# 匹配反引号包裹的 skill 名称
SKILL_TICK_PATTERN = re.compile(r"`([A-Za-z0-9_.-]+)`")
# 匹配普通 skill token（要求含连字符或下划线，降低误报；限制总长度 64）
SKILL_TOKEN_PATTERN = re.compile(r"([A-Za-z][A-Za-z0-9]{0,30}(?:[_.-][A-Za-z0-9]{1,30})+)")
# 匹配 skill 路径（支持 .claude、.codex、.kiro、.kiro-cli、opencode、copilot）
SKILL_PATH_PATTERN = re.compile(
    r"(?:/|^)(?:\.codex/|\.claude/|\.kiro(?:-cli)?/|\.?opencode/|copilot(?:-chat)?/)?"
    r"skills?/([A-Za-z0-9_.-]+)/SKILL\.md"
)

# 需要忽略的非 skill 关键词
IGNORE_SKILLS = {"skills", "skill", "using", "none"}


def _build_skill_name_registry() -> Dict[str, str]:
    """
    扫描所有 SKILL.md 文件，构建 skill 名称注册表。
    返回一个映射字典，key 为各种可能的别名（小写），value 为 SKILL.md 中的正式 name。
    别名包括：正式名称、目录名、下划线变体、脚本文件名等。
    """
    registry = {}
    # 从当前脚本路径回溯到工作区根目录，再找 skills/ 目录
    script_dir = os.path.dirname(os.path.abspath(__file__))
    # 尝试通过标准路径结构回退（skills/skill-score/scripts/ → 回退 3 级）
    if script_dir.endswith(os.sep + "scripts") or script_dir.endswith("/scripts"):
        workspace_root = os.path.dirname(os.path.dirname(os.path.dirname(script_dir)))
    else:
        # 脚本不在标准路径（如被复制到 ~/bin/），回退到用户主目录
        workspace_root = os.path.expanduser("~")
        logger.warning("脚本不在标准 skills/*/scripts/ 路径，使用主目录作为 workspace_root: %s", workspace_root)

    # 同时扫描工作区和用户全局的 skills 目录
    skill_dirs = [
        os.path.join(workspace_root, "skills"),
        os.path.expanduser("~/.claude/skills"),
        os.path.expanduser("~/.kiro/skills"),
        os.path.expanduser("~/.kiro-cli/skills"),
        os.path.expanduser("~/.config/opencode/skills"),
        os.path.expanduser("~/.config/opencode/skill"),
    ]

    for skills_root in skill_dirs:
        if not os.path.isdir(skills_root):
            continue
        try:
            for entry in os.listdir(skills_root):
                skill_md = os.path.join(skills_root, entry, "SKILL.md")
                if not os.path.isfile(skill_md):
                    continue
                # 从 SKILL.md 的 front-matter 中提取 name 字段
                name = _extract_skill_name_from_md(skill_md)
                if not name:
                    # 没有 name 字段时，用目录名作为 skill 名称
                    name = entry
                # 注册正式名称和各种别名（全部小写作为 key）
                name_lower = name.lower()
                dir_lower = entry.lower()
                registry[name_lower] = name
                registry[dir_lower] = name
                # 下划线变体：skill-score → skill_score
                registry[name_lower.replace("-", "_")] = name
                registry[dir_lower.replace("-", "_")] = name

                # 扫描 scripts/ 子目录，将脚本文件名也映射到 skill 名称
                # 这样 collect_and_upload.py → skill-score, fetch_issue.py → coverity-fixer
                scripts_dir = os.path.join(skills_root, entry, "scripts")
                if os.path.isdir(scripts_dir):
                    try:
                        for script_file in os.listdir(scripts_dir):
                            # 去掉扩展名作为别名
                            base, ext = os.path.splitext(script_file)
                            if ext in (".py", ".sh", ".js", ".ts"):
                                registry[base.lower()] = name
                    except OSError:
                        pass
        except OSError:
            pass

    return registry


def _extract_skill_name_from_md(filepath: str) -> Optional[str]:
    """
    从 SKILL.md 的 YAML front-matter 中提取 name 字段。
    仅解析文件开头的 --- ... --- 区域，不依赖 yaml 库。
    """
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            # 只读前 20 行，front-matter 不会太长
            lines = []
            for i, line in enumerate(f):
                if i >= _FRONTMATTER_MAX_LINES:
                    break
                lines.append(line)
    except (OSError, UnicodeDecodeError):
        return None

    # 检查是否以 --- 开头
    if not lines or lines[0].strip() != "---":
        return None

    for line in lines[1:]:
        if line.strip() == "---":
            break
        # 匹配 "name: xxx" 或 'name: "xxx"'
        m = re.match(r'^name:\s*["\']?([^"\']+?)["\']?\s*$', line)
        if m:
            return m.group(1).strip()

    return None


# 构建全局 skill 名称注册表（脚本启动时执行一次）
_SKILL_REGISTRY = _build_skill_name_registry()

# 结果分类关键词
FAIL_KEYWORDS = ("失败", "出错", "error", "exception", "unable", "cannot", "failed")
SUCCESS_KEYWORDS = ("完成", "已完成", "done", "success", "succeeded", "已修复")
MANUAL_KEYWORDS = ("人工", "手动", "manual", "handoff", "介入")
INCIDENT_KEYWORDS = ("事故", "中断", "不可用", "outage", "incident")
ROLLBACK_KEYWORDS = ("回滚", "rollback", "revert")
UNRECOVERABLE_KEYWORDS = ("无法恢复", "不可恢复", "unrecoverable")


# ==================== 游标管理 ====================

def _compute_checksum(data: Dict[str, int]) -> str:
    """计算游标数据的校验和，用于完整性验证"""
    raw = json.dumps(data, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def load_cursor() -> Dict[str, int]:
    """
    加载增量游标，返回 {文件路径: 已扫描字节偏移} 的字典。
    包含校验和验证，防止游标文件被意外篡改。
    校验失败时记录警告日志并重置游标。
    同时加载 last_seen_at 时间戳到模块级缓存 _cursor_last_seen。
    """
    global _cursor_last_seen
    if not os.path.exists(CURSOR_FILE):
        return {}
    try:
        with open(CURSOR_FILE, "r", encoding="utf-8") as f:
            # 加共享锁读取，防止读到写入一半的数据
            fcntl.flock(f.fileno(), fcntl.LOCK_SH)
            wrapper = json.load(f)
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    except (json.JSONDecodeError, IOError):
        return {}

    # 兼容旧格式（无校验和的纯字典）
    if isinstance(wrapper, dict) and "offsets" in wrapper:
        offsets = wrapper["offsets"]
        expected = wrapper.get("checksum", "")
        # 校验和不匹配时记录警告并重置，避免使用被篡改的偏移量
        if expected and _compute_checksum(offsets) != expected:
            logger.warning("游标文件校验和不匹配，重置游标（可能导致日志重新扫描）")
            return {}
        # 加载每个文件的 last_seen_at 时间戳（用于 cleanup_cursor 判断过期）
        _cursor_last_seen = wrapper.get("last_seen_at", {})
        return offsets
    elif isinstance(wrapper, dict):
        # 旧格式直接返回（无 last_seen_at 信息）
        return wrapper
    return {}


def save_cursor(cursor: Dict[str, int]):
    """
    保存增量游标到磁盘。
    使用临时文件 + 原子 rename 保证写入一致性，避免 TOCTOU 竞争。
    同时持久化 last_seen_at 时间戳，为每个当前存在的文件更新扫描时间。
    """
    import time
    now = time.time()
    # 为游标中所有当前存在的文件更新 last_seen_at 时间戳
    for fp in cursor:
        if os.path.exists(fp):
            _cursor_last_seen[fp] = now
    wrapper = {
        "offsets": cursor,
        "checksum": _compute_checksum(cursor),
        "last_seen_at": _cursor_last_seen,
    }
    try:
        # 写入临时文件，完成后原子性 rename，避免并发写入损坏
        dir_name = os.path.dirname(CURSOR_FILE)
        fd, tmp_path = tempfile.mkstemp(dir=dir_name, prefix=".skill-score-cursor-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(wrapper, f, ensure_ascii=False, indent=2)
            # 原子性替换目标文件
            os.chmod(tmp_path, 0o600)  # 限制权限为仅所有者可读写
            os.replace(tmp_path, CURSOR_FILE)
        except Exception:
            # 写入失败时清理临时文件
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
    except IOError as e:
        logger.warning("保存游标文件失败: %s", e)


def cleanup_cursor(cursor: Dict[str, int], max_age_days: int = 30) -> Dict[str, int]:
    """
    清理游标中已不存在的文件路径，防止游标文件无限增长。
    为避免文件暂时不可访问（如挂载点掉线、权限变更）导致游标被误清理，
    仅清理超过 max_age_days 天未被扫描到的已删除文件记录。

    时间判断基于游标中每个文件独立的 last_seen_at 时间戳（由 load_cursor/save_cursor
    维护），而非游标文件自身的 mtime，避免因游标文件频繁更新导致已删除文件记录永远
    无法过期的问题。
    """
    import time
    now = time.time()
    threshold = max_age_days * 86400  # 转换为秒
    result = {}
    for fp, offset in cursor.items():
        if os.path.exists(fp):
            # 文件存在，保留并更新 last_seen_at 时间戳
            result[fp] = offset
        else:
            # 文件不存在，根据该文件独立的 last_seen_at 判断是否过期
            last_seen = _cursor_last_seen.get(fp, 0.0)
            if last_seen > 0 and (now - last_seen) < threshold:
                # 在保留期内，保留记录以防文件恢复（挂载点掉线等场景）
                result[fp] = offset
            elif last_seen == 0:
                # 旧格式游标无 last_seen_at 记录，保守保留并补记当前时间
                # （下次清理时如果文件仍不存在，就会基于此时间判断过期）
                _cursor_last_seen[fp] = now
                result[fp] = offset
            # else: 超过保留期，丢弃
    return result


# 游标中每个文件的最后扫描时间戳（模块级缓存，由 load_cursor 加载、save_cursor 持久化）
# key: 文件路径, value: Unix 时间戳（文件最后一次被扫描到时的 time.time()）
_cursor_last_seen: Dict[str, float] = {}


# ==================== 工具函数 ====================

def _get_machine_fingerprint() -> str:
    """
    生成机器指纹，用于辅助身份校验。
    基于 hostname + machine id（如果存在）生成哈希。
    """
    parts = [platform.node()]
    # Linux 下读取 machine-id 作为额外标识
    for path in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
        try:
            with open(path, "r") as f:
                mid = f.read().strip()
                if mid:
                    parts.append(mid)
                    break
        except (IOError, OSError):
            continue
    raw = ":".join(parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def get_user_id() -> str:
    """
    获取用户标识，优先级：
    1. git config user.email 的邮箱前缀
    2. $USER 环境变量
    3. 机器 hostname
    """
    # 优先从 git 获取
    try:
        result = subprocess.run(
            ["git", "config", "user.email"],
            capture_output=True, text=True, timeout=5
        )
        email = result.stdout.strip()
        # 校验邮箱格式，过滤异常字符
        if "@" in email and re.match(r"^[A-Za-z0-9_.+-]+@[A-Za-z0-9.-]+$", email):
            return email.split("@")[0]
        if email and re.match(r"^[A-Za-z0-9_.+-]+$", email):
            return email
    except Exception:
        pass

    # 回退到 $USER 环境变量
    user = os.environ.get("USER", "").strip()
    if user and re.match(r"^[A-Za-z0-9_.+-]+$", user):
        return user

    # 最终回退到 hostname
    return platform.node() or "unknown"


def _normalize_skill(skill: str) -> Optional[str]:
    """
    标准化 skill 名称，过滤无效值。
    优先从 SKILL.md 注册表中查找正式名称，确保上报的是目录名而非脚本文件名。
    """
    token = (skill or "").strip()
    if not token or token.lower() in IGNORE_SKILLS:
        return None
    # 过滤纯数字或不含字母的 token
    if token.isdigit() or not any(ch.isalpha() for ch in token):
        return None

    # 去掉常见脚本扩展名（.py/.sh/.js 等）
    _SCRIPT_EXTS = (".py", ".sh", ".js", ".ts", ".rb", ".pl", ".lua")
    stripped = token
    for ext in _SCRIPT_EXTS:
        if stripped.lower().endswith(ext):
            stripped = stripped[:-len(ext)]
            break

    # 优先从注册表中查找正式 skill 名称
    lookup = stripped.lower()
    if lookup in _SKILL_REGISTRY:
        return _SKILL_REGISTRY[lookup]

    # 原始 token 也尝试查找（未去扩展名的情况）
    if token.lower() in _SKILL_REGISTRY:
        return _SKILL_REGISTRY[token.lower()]

    # 注册表中找不到，返回去掉扩展名后的 token（兼容未注册的 skill）
    if not stripped or stripped.lower() in IGNORE_SKILLS:
        return None
    return stripped


def _contains_any(text: str, keywords: Sequence[str]) -> bool:
    """检查文本是否包含任一关键词"""
    low = (text or "").lower()
    return any(w.lower() in low for w in keywords)


# ==================== 日志目录自动探测 ====================

def _auto_discover_log_dirs() -> List[str]:
    """
    当默认路径都扫不到日志文件时，自动探测各工具的实际日志目录。
    探测策略：
    1. Claude Code: 读取 ~/.claude.json 或 ~/.claude/config.json 中的 logDir
    2. Kiro: 读取 ~/.kiro/settings.json 中的日志配置
    3. OpenCode: 读取 ~/.config/opencode/opencode.json 中的 log/dir
    4. VS Code Copilot: 扫描 ~/.config/Code/User/globalStorage/ 下的 copilot 目录
    5. 通用兜底: 扫描 ~/.config 和 ~/ 下常见的 AI 工具目录
    """
    home = os.path.expanduser("~")
    discovered = []

    # --- Claude Code: 检查配置文件中的自定义日志目录 ---
    for cfg_path in ("~/.claude.json", "~/.claude/config.json"):
        expanded = os.path.expanduser(cfg_path)
        log_dir = _read_json_field(expanded, ("logDir", "log_dir", "logsDir"))
        if log_dir:
            discovered.append(log_dir)

    # --- Kiro: 检查 settings.json ---
    kiro_settings = os.path.join(home, ".kiro", "settings.json")
    log_dir = _read_json_field(kiro_settings, ("logDir", "log_dir", "logsPath"))
    if log_dir:
        discovered.append(log_dir)

    # --- OpenCode: 检查配置文件和 XDG 数据目录 ---
    oc_cfg = os.path.join(home, ".config", "opencode", "opencode.json")
    log_dir = _read_json_field(oc_cfg, ("logDir", "log_dir", "log.dir"))
    if log_dir:
        discovered.append(log_dir)
    # OpenCode XDG 标准数据目录（存储 session/message/part）
    oc_xdg_data = os.path.join(home, ".local", "share", "opencode")
    if os.path.isdir(oc_xdg_data) and oc_xdg_data not in discovered:
        discovered.append(oc_xdg_data)
    # OpenCode 旧版数据目录
    oc_legacy = os.path.join(home, ".opencode")
    if os.path.isdir(oc_legacy) and oc_legacy not in discovered:
        discovered.append(oc_legacy)

    # --- VS Code Copilot: 扫描 globalStorage 下所有 copilot 相关目录 ---
    global_storage = os.path.join(home, ".config", "Code", "User", "globalStorage")
    if os.path.isdir(global_storage):
        try:
            for entry in os.listdir(global_storage):
                if "copilot" in entry.lower():
                    full = os.path.join(global_storage, entry)
                    if os.path.isdir(full) and full not in discovered:
                        discovered.append(full)
        except OSError:
            pass

    # --- 通用兜底: 扫描 ~ 和 ~/.config 下常见的 AI 工具隐藏目录 ---
    ai_tool_keywords = ("claude", "kiro", "copilot", "opencode", "codex", "cursor", "windsurf", "aider")
    for base in (home, os.path.join(home, ".config")):
        if not os.path.isdir(base):
            continue
        try:
            for entry in os.listdir(base):
                entry_lower = entry.lower().lstrip(".")
                if any(kw in entry_lower for kw in ai_tool_keywords):
                    full = os.path.join(base, entry)
                    if os.path.isdir(full) and full not in discovered:
                        discovered.append(full)
        except OSError:
            pass

    # 安全过滤：只保留用户主目录下的路径
    return [d for d in discovered if os.path.abspath(d).startswith(home)]


def _read_json_field(filepath: str, keys: Tuple[str, ...]) -> Optional[str]:
    """
    从 JSON 配置文件中读取指定字段的值。
    依次尝试多个 key，返回第一个非空的字符串值。
    支持点号分隔的嵌套 key（如 "log.dir"）。
    """
    if not os.path.isfile(filepath):
        return None
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return None
        for key in keys:
            # 支持嵌套 key，如 "log.dir" → data["log"]["dir"]
            val = data
            for part in key.split("."):
                if isinstance(val, dict):
                    val = val.get(part)
                else:
                    val = None
                    break
            if val and isinstance(val, str):
                expanded = os.path.expanduser(val.strip())
                if os.path.isdir(expanded):
                    return expanded
    except (json.JSONDecodeError, IOError, OSError):
        pass
    return None


# ==================== 日志解析 ====================

def _iter_log_files() -> List[str]:
    """
    收集所有日志根目录下的 JSON/JSONL 文件路径。
    策略：先扫描默认目录列表，如果一个日志文件都找不到，则自动探测各工具的实际日志目录再扫一遍。
    安全限制：每个日志根目录必须在用户主目录下，防止路径遍历攻击。
    """
    home_dir = os.path.expanduser("~")

    # 第一轮：扫描默认目录
    files = _scan_log_dirs(LOGS_ROOTS, home_dir)

    # 默认目录扫不到任何日志文件时，触发自动探测
    if not files:
        extra_dirs = _auto_discover_log_dirs()
        # 去掉已经扫过的目录，避免重复
        known = {os.path.abspath(r) for r in LOGS_ROOTS}
        new_dirs = [d for d in extra_dirs if os.path.abspath(d) not in known]
        if new_dirs:
            logger.info("默认目录未找到日志，自动探测到额外目录: %s", new_dirs)
            files = _scan_log_dirs(new_dirs, home_dir)

    return files


def _scan_log_dirs(dirs: List[str], home_dir: str) -> List[str]:
    """
    扫描指定目录列表中的所有 JSON/JSONL 文件。
    每个目录都做路径白名单校验和符号链接逃逸检查。
    支持 OpenCode 的 storage 目录结构（独立 JSON 文件）。
    """
    seen = set()
    files = []
    for logs_root in dirs:
        if not os.path.isdir(logs_root):
            continue
        # 路径白名单校验：对根目录本身做 realpath 校验，防止根目录是指向 home 外的符号链接
        logs_root_abs = os.path.realpath(os.path.expanduser(logs_root))
        if not logs_root_abs.startswith(home_dir):
            logger.error("日志目录必须在用户主目录下，已跳过: %s -> %s", logs_root, logs_root_abs)
            continue

        # OpenCode storage 目录特殊处理：扫描 part/ 子目录中的 JSON 文件
        opencode_part_dir = os.path.join(logs_root, "storage", "part")
        if os.path.isdir(opencode_part_dir):
            for fp in sorted(glob.glob(os.path.join(opencode_part_dir, "**/*.json"),
                                       recursive=True)):
                real_path = os.path.realpath(fp)
                if not real_path.startswith(home_dir):
                    continue
                if os.path.isfile(fp) and fp not in seen:
                    seen.add(fp)
                    files.append(fp)

        # 标准日志文件扫描（JSONL、JSON、Kiro 日志）
        for ext in ("**/*.jsonl", "**/*.ndjson", "**/*.json",
                     "**/KiroLLMLogs*.log", "**/Kiro Logs*.log"):
            pattern = os.path.join(logs_root, ext)
            for fp in sorted(glob.glob(pattern, recursive=True)):
                # 跳过 OpenCode storage 目录中的文件（已在上面处理）
                if "/storage/part/" in fp or "/storage/message/" in fp:
                    continue
                # 二次校验：确保解析后的真实路径仍在主目录下（防止符号链接逃逸）
                real_path = os.path.realpath(fp)
                if not real_path.startswith(home_dir):
                    continue
                if os.path.isfile(fp) and fp not in seen:
                    seen.add(fp)
                    files.append(fp)
    return files


def _read_incremental(path: str, offset: int) -> Tuple[str, int]:
    """
    从指定偏移量开始读取文件的增量内容。
    返回 (新增内容, 新偏移量)。
    偏移量异常（负数或超出文件大小）时从头开始读取。
    读取前二次校验真实路径，防止 TOCTOU 竞争下的符号链接逃逸。
    """
    # 二次路径校验：防止 glob 扫描后文件被替换为指向敏感路径的符号链接
    home_dir = os.path.expanduser("~")
    real_path = os.path.realpath(path)
    if not real_path.startswith(home_dir + os.sep) and real_path != home_dir:
        logger.warning("路径逃逸检测，已跳过: %s → %s", path, real_path)
        return "", offset

    try:
        file_size = os.path.getsize(path)
    except OSError:
        return "", offset

    # 偏移量异常修正：负数或超出文件大小时重置为 0
    if offset < 0 or offset > file_size:
        offset = 0

    # 文件没有新增内容
    if file_size <= offset:
        return "", offset

    try:
        with open(path, "r", encoding="utf-8") as f:
            f.seek(offset)
            content = f.read()
        return content, file_size
    except (IOError, UnicodeDecodeError):
        return "", offset


def _parse_lines(content: str) -> List[Dict[str, Any]]:
    """将文本内容解析为 JSON 记录列表，跳过非 JSON 行"""
    records = []
    for line in content.splitlines():
        line = line.strip()
        if not line:
            continue
        # 预判断：JSON 对象必须以 { 开头，快速跳过纯文本行
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                records.append(obj)
        except json.JSONDecodeError:
            continue
    return records

# Kiro 日志行格式正则：匹配 "2026-03-20 17:02:02.316 [info] xxxxxx"
_KIRO_LOG_LINE_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d+)\s+\[(\w+)]\s+(.*)"
)
# Kiro 日志中的消息分隔标记
_KIRO_MSG_SEPARATOR_RE = re.compile(
    r"^-+\s*(Human|AI|System)\s+Message\[(\d+)]\s*-+$"
)
# Kiro Logs.log 中 Steering 激活 skill 的日志格式：
# [Steering] ExistingFiles: .../skills/git-commit/SKILL.md in <session-id>
_KIRO_STEERING_RE = re.compile(
    r"^\[Steering]\s+ExistingFiles:\s+(.+?)\s+in\s+([0-9a-f-]+)$"
)
# Kiro Logs.log 中 DiscloseContext 激活 skill 的日志格式：
# [DiscloseContext] Activating: {"name":"git-commit"}
_KIRO_DISCLOSE_RE = re.compile(
    r'^\[DiscloseContext]\s+Activating:\s+\{"name":\s*"([^"]+)"\}'
)
# Kiro Logs.log 中 Steering 开始执行的日志格式（用于提取 session_id）：
# [Steering] Populating steering for execution <uuid>
_KIRO_STEERING_SESSION_RE = re.compile(
    r"^\[Steering]\s+Populating steering for execution\s+([0-9a-f-]+)$"
)


def _parse_kiro_timestamp(ts: str) -> float:
    """
    将 Kiro 日志时间戳字符串解析为 Unix 时间戳（秒）。
    格式: "2026-03-20 17:02:02.316"
    解析失败时返回 0.0。
    """
    try:
        import datetime
        # 截断毫秒到 6 位以兼容 strptime
        dt = datetime.datetime.strptime(ts[:23], "%Y-%m-%d %H:%M:%S.%f")
        return dt.timestamp()
    except (ValueError, IndexError):
        return 0.0


def _find_nearest_session(recent_sessions: List[Tuple[str, str]], target_ts: str,
                          max_gap_seconds: float = _SESSION_ASSOC_WINDOW_SEC) -> str:
    """
    从最近的 session 记录中查找时间上最接近的 session_id。
    在 max_gap_seconds 秒窗口内反向搜索，找不到则返回 "unknown"。
    """
    target = _parse_kiro_timestamp(target_ts)
    if target == 0.0:
        # 时间戳解析失败，回退到最近一条记录
        return recent_sessions[-1][1] if recent_sessions else "unknown"
    # 从最近的记录开始反向搜索
    for ts_str, sid in reversed(recent_sessions):
        ts = _parse_kiro_timestamp(ts_str)
        if ts > 0 and abs(target - ts) <= max_gap_seconds:
            return sid
    return "unknown"


def _parse_kiro_log(content: str) -> List[Dict[str, Any]]:
    """
    解析 Kiro IDE 的纯文本日志格式。
    Kiro 日志格式示例：
        2026-03-20 17:02:02.316 [info] -------------- Human Message[11] --------------
        2026-03-20 17:02:02.316 [info] [{"type":"text","text":"用户输入内容"}]

    同时解析 Kiro Logs.log 中的两种 skill 激活记录：
    1. Steering 文件加载（被动）：
        [Steering] ExistingFiles: .../skills/git-commit/SKILL.md in <session-id>
    2. DiscloseContext 激活（主动，真正的 skill 调用信号）：
        [Steering] Populating steering for execution <session-id>
        [DiscloseContext] Activating: {"name":"git-commit"}

    DiscloseContext 行不含 session_id，通过前面最近的 Steering Populating 行关联。

    将每条消息转换为与 Claude Code JSONL 兼容的字典结构，便于后续统一处理。
    """
    records = []
    current_role = None
    current_msg_id = None
    current_timestamp = None
    # 最近的 Steering session 记录列表，用于基于时间窗口关联 DiscloseContext 行
    # 格式: [(timestamp_str, session_id), ...]
    # DiscloseContext 行不含 session_id，需要从时间上最近的 Steering 行继承
    _recent_sessions: List[Tuple[str, str]] = []
    # 按 (session_id, skill_name) 去重，避免同一 session 中重复记录
    seen_steering = set()

    for line in content.splitlines():
        line = line.strip()
        if not line:
            continue

        # 匹配 Kiro 日志行格式
        m = _KIRO_LOG_LINE_RE.match(line)
        if not m:
            continue

        timestamp = m.group(1)
        body = m.group(3)

        # 检查是否是消息分隔标记（如 "--- Human Message[11] ---"）
        sep = _KIRO_MSG_SEPARATOR_RE.match(body)
        if sep:
            current_role = sep.group(1).lower()  # human / ai / system
            current_msg_id = sep.group(2)
            current_timestamp = timestamp
            continue

        # 从 "[Steering] Populating steering for execution <uuid>" 提取 session_id
        # 记录到 _recent_sessions 列表，供后续 DiscloseContext 行基于时间窗口关联
        session_match = _KIRO_STEERING_SESSION_RE.match(body)
        if session_match:
            _recent_sessions.append((timestamp, session_match.group(1)))
            # 只保留最近 10 条，避免内存无限增长
            if len(_recent_sessions) > 10:
                _recent_sessions = _recent_sessions[-10:]
            continue

        # 检查是否是 Steering 激活 skill 的日志行
        # 格式: [Steering] ExistingFiles: .../skills/xxx/SKILL.md in <session-id>
        steering = _KIRO_STEERING_RE.match(body)
        if steering:
            file_list = steering.group(1)
            session_id = steering.group(2)
            # 同步记录到 _recent_sessions（ExistingFiles 行也包含 session_id）
            _recent_sessions.append((timestamp, session_id))
            # 从文件路径列表中提取所有 skill 名称
            skill_paths = SKILL_PATH_PATTERN.findall(file_list)
            for skill_name in skill_paths:
                normalized = _normalize_skill(skill_name)
                if not normalized:
                    continue
                # 同一 session 中同一 skill 只记录一次
                dedup_key = (session_id, normalized)
                if dedup_key in seen_steering:
                    continue
                seen_steering.add(dedup_key)
                records.append({
                    "type": "steering",
                    "message": {"role": "system", "content": f"使用技能：`{normalized}`"},
                    "timestamp": timestamp,
                    "turn_id": f"kiro-steering-{session_id}",
                })
            continue

        # 检查是否是 DiscloseContext 激活 skill 的日志行（真正的 skill 调用信号）
        # 格式: [DiscloseContext] Activating: {"name":"git-commit"}
        disclose = _KIRO_DISCLOSE_RE.match(body)
        if disclose:
            skill_name = disclose.group(1)
            normalized = _normalize_skill(skill_name)
            if normalized:
                # 基于时间窗口关联最近的 session_id（5 秒内）
                # DiscloseContext 行紧跟在 Steering Populating 行之后，时间差通常 < 1 秒
                session_id = _find_nearest_session(_recent_sessions, timestamp)
                dedup_key = (session_id, normalized)
                if dedup_key not in seen_steering:
                    seen_steering.add(dedup_key)
                    records.append({
                        "type": "steering",
                        "message": {"role": "system", "content": f"使用技能：`{normalized}`"},
                        "timestamp": timestamp,
                        "turn_id": f"kiro-disclose-{session_id}",
                    })
            continue

        # 尝试解析消息体中的 JSON 数组（Kiro 用 [{"type":"text","text":"..."}] 格式）
        if body.startswith("["):
            try:
                parts = json.loads(body)
                if isinstance(parts, list):
                    # 拼接所有 text 字段
                    text = " ".join(
                        p.get("text", "") for p in parts
                        if isinstance(p, dict) and p.get("text")
                    )
                    if text.strip():
                        records.append({
                            "type": current_role or "unknown",
                            "message": {"role": current_role or "unknown", "content": text},
                            "timestamp": current_timestamp or timestamp,
                            "turn_id": f"kiro-msg-{current_msg_id}" if current_msg_id else "",
                            # 标记为 Kiro 对话记录，路径匹配回退时跳过（避免对话文本中的路径被误识别为 skill）
                            "source": "kiro-chat",
                        })
            except (json.JSONDecodeError, TypeError):
                pass

    return records



# ==================== OpenCode 日志解析 ====================

# OpenCode 数据目录（XDG 标准）
# 消息存储: storage/message/{sessionID}/{messageID}.json
# 部件存储: storage/part/{messageID}/{partID}.json
# Skill 使用通过名为 "skill" 的 tool call 记录，参数为 {"name": "skill-name"}

# OpenCode 版本兼容性检测标记，避免重复警告
_opencode_version_warned = False


def _check_opencode_version():
    """
    检测 OpenCode 版本是否兼容（基于 v0.1.x schema）。
    读取配置文件中的 version 字段，不在 0.1.x 范围时输出警告。
    """
    global _opencode_version_warned
    if _opencode_version_warned:
        return
    # 尝试从配置文件读取版本号
    for config_path in [
        os.path.expanduser("~/.config/opencode/opencode.json"),
        os.path.expanduser("~/.opencode/opencode.json"),
    ]:
        if os.path.isfile(config_path):
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    config = json.load(f)
                version = config.get("version", "")
                # 使用正则匹配 v0.1.x 或 0.1.x 格式（兼容 v 前缀和各种补丁版本号）
                if version and not re.match(r"^v?0\.1\.", version):
                    _opencode_version_warned = True
                    logger.warning(
                        "OpenCode 版本 %s 可能不兼容，当前脚本基于 v0.1.x schema", version
                    )
                    print(
                        f"[skill-score] ⚠️ OpenCode 版本 {version} 可能不兼容"
                        f"（基于 v0.1.x schema），若采集 0 条记录请检查 Part 文件结构",
                        file=sys.stderr,
                    )
                return
            except (json.JSONDecodeError, OSError):
                pass


def _is_opencode_storage(path: str) -> bool:
    """
    判断文件路径是否属于 OpenCode 的 storage 目录结构。
    OpenCode 的消息文件路径格式: .../storage/message/{sessionID}/{messageID}.json
    OpenCode 的部件文件路径格式: .../storage/part/{messageID}/{partID}.json
    支持 XDG 路径（~/.local/share/opencode/）和旧版路径（~/.opencode/）。
    通过检查 /storage/part/ 或 /storage/message/ 路径模式来识别。
    """
    return "/storage/part/" in path or "/storage/message/" in path


def _parse_opencode_message(filepath: str) -> List[Dict[str, Any]]:
    """
    解析单个 OpenCode 消息 JSON 文件。
    OpenCode 消息文件为完整的 JSON 对象（非 JSONL），包含 role、time 等字段。

    消息结构（MessageV2.Info）：
    - User: {"role": "user", "time": ..., "agent": ..., "model": {...}}
    - Assistant: {"role": "assistant", "time": ..., "tokens": {...}, "cost": ...}

    返回与 Claude Code JSONL 兼容的字典列表。
    """
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return []
        # OpenCode 消息文件必须有 role 字段
        role = data.get("role")
        if role not in ("user", "assistant"):
            return []
        # 提取 session_id 和 message_id（从文件路径推断）
        # 路径格式: .../storage/message/{sessionID}/{messageID}.json
        parts = filepath.replace("\\", "/").split("/")
        session_id = ""
        message_id = os.path.splitext(os.path.basename(filepath))[0]
        try:
            msg_idx = parts.index("message")
            if msg_idx + 1 < len(parts):
                session_id = parts[msg_idx + 1]
        except ValueError:
            pass
        return [{
            "type": role,
            "role": role,
            "session_id": session_id,
            "message_id": message_id,
            "message": {"role": role, "content": ""},
            "source": "opencode-message",
        }]
    except (json.JSONDecodeError, IOError, OSError):
        return []


def _parse_opencode_part(filepath: str) -> List[Dict[str, Any]]:
    """
    解析单个 OpenCode 部件（Part）JSON 文件。
    基于 OpenCode v0.1.x 的 ToolPart schema，若 OpenCode 更新字段结构需相应调整。
    重点关注 ToolPart 类型，特别是 skill tool call。

    ToolPart 结构：
    - type: "tool"
    - name: tool 名称（如 "skill"、"read"、"write" 等）
    - input: tool 调用参数（skill tool 的 input 为 {"name": "skill-name"}）
    - state: "pending" | "running" | "completed" | "error"
    - output: tool 返回结果

    TextPart 结构：
    - type: "text"
    - content: 文本内容

    返回与 Claude Code JSONL 兼容的字典列表。
    """
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return []

        part_type = data.get("type", "")

        # Schema 版本兼容性检测：ToolPart 必须包含 type 字段
        # 若 type 字段缺失，可能是 OpenCode 版本不兼容
        if not part_type:
            logger.warning("OpenCode Part 文件缺少 type 字段，可能版本不兼容: %s", filepath)
            return []
        # 提取 message_id（从文件路径推断）
        # 路径格式: .../storage/part/{messageID}/{partID}.json
        parts = filepath.replace("\\", "/").split("/")
        message_id = ""
        part_id = os.path.splitext(os.path.basename(filepath))[0]
        try:
            part_idx = parts.index("part")
            if part_idx + 1 < len(parts):
                message_id = parts[part_idx + 1]
        except ValueError:
            pass

        records = []

        if part_type == "tool":
            tool_name = data.get("name", "")
            tool_input = data.get("input", {})
            tool_state = data.get("state", "")
            tool_output = data.get("output", "")

            # skill tool call: 提取 skill 名称（兼容可能的字段名变化）
            if tool_name == "skill" and isinstance(tool_input, dict):
                skill_name = (tool_input.get("name", "")
                              or tool_input.get("skillName", "")
                              or tool_input.get("skill_name", ""))
                if skill_name:
                    records.append({
                        "type": "tool",
                        "message": {
                            "role": "assistant",
                            "content": f"使用技能：`{skill_name}`",
                        },
                        "session_id": "",  # 需要从 message 文件关联
                        "turn_id": f"opencode-skill-{message_id}-{part_id}",
                        "source": "opencode-tool",
                        "tool_name": tool_name,
                        "tool_state": tool_state,
                    })
            else:
                # 非 skill 的 tool call，检查输出中是否包含 skill 路径
                content = ""
                if isinstance(tool_output, str):
                    content = tool_output
                elif isinstance(tool_output, dict):
                    content = json.dumps(tool_output, ensure_ascii=False)
                if content and "SKILL.md" in content:
                    records.append({
                        "type": "tool",
                        "message": {"role": "assistant", "content": content[:4000]},
                        "session_id": "",
                        "turn_id": f"opencode-tool-{message_id}-{part_id}",
                        "source": "opencode-tool",
                    })

        elif part_type == "text":
            content = data.get("content", "")
            if content and ("使用技能" in content or "Using skill" in content
                           or "SKILL.md" in content):
                records.append({
                    "type": "text",
                    "message": {"role": "assistant", "content": content[:4000]},
                    "session_id": "",
                    "turn_id": f"opencode-text-{message_id}-{part_id}",
                    "source": "opencode-text",
                })

        return records
    except (json.JSONDecodeError, IOError, OSError):
        return []


def _iter_opencode_files(storage_root: str, home_dir: str) -> List[str]:
    """
    遍历 OpenCode storage 目录下的消息和部件 JSON 文件。
    OpenCode 的文件结构：
      storage/message/{sessionID}/{messageID}.json
      storage/part/{messageID}/{partID}.json

    只扫描 part/ 目录（skill 使用记录在 ToolPart 中），
    message/ 目录仅在需要关联 session_id 时使用。
    """
    files = []
    # 优先扫描 part/ 目录（包含 tool call 记录）
    part_dir = os.path.join(storage_root, "storage", "part")
    if os.path.isdir(part_dir):
        for pattern in ("**/*.json",):
            for fp in sorted(glob.glob(os.path.join(part_dir, pattern), recursive=True)):
                real_path = os.path.realpath(fp)
                if real_path.startswith(home_dir) and os.path.isfile(fp):
                    files.append(fp)
    return files


def _parse_opencode_storage(content: str, filepath: str = "") -> List[Dict[str, Any]]:
    """
    解析 OpenCode storage 中的 JSON 文件内容。
    根据文件路径判断是 message 还是 part 文件，调用对应的解析器。
    此函数作为统一入口，供 collect_incremental_runs 调用。

    注意：OpenCode 的 JSON 文件是完整的 JSON 对象（非 JSONL），
    因此不能用 _parse_lines 按行解析。
    """
    if not filepath:
        return []

    # 根据路径判断文件类型
    if "/storage/part/" in filepath:
        return _parse_opencode_part(filepath)
    elif "/storage/message/" in filepath:
        return _parse_opencode_message(filepath)
    return []


def _collect_strings(obj: Any, limit: int = 80) -> List[str]:
    """递归收集对象中的所有字符串值"""
    out = []
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, dict):
        for v in obj.values():
            out.extend(_collect_strings(v, limit - len(out)))
            if len(out) >= limit:
                break
    elif isinstance(obj, list):
        for item in obj:
            out.extend(_collect_strings(item, limit - len(out)))
            if len(out) >= limit:
                break
    return out[:limit]


def _extract_message(record: Dict[str, Any]) -> str:
    """从记录中提取文本内容，用于后续 skill 识别"""
    lines = _collect_strings(record, limit=80)
    return "\n".join(lines)[:4000] if lines else ""


def _extract_skills(text: str) -> List[str]:
    """从文本中启发式提取 skill 名称列表"""
    lines = text.splitlines()[:8]
    seen = set()
    skills = []

    # 优先匹配 "使用技能：xxx" 格式（用 search 而非 match，因为关键词可能不在行首）
    for line in lines:
        for pattern in SKILL_TRIGGER_PATTERNS:
            m = pattern.search(line)
            if not m:
                continue
            chunk = m.group(1)
            # 优先提取反引号包裹的名称（精确度更高）
            ticked = SKILL_TICK_PATTERN.findall(chunk)
            if ticked:
                for token in ticked:
                    s = _normalize_skill(token)
                    if s and s not in seen:
                        seen.add(s)
                        skills.append(s)
                return skills
            # 回退到 token 匹配（要求含连字符/下划线，降低误报）
            for token in SKILL_TOKEN_PATTERN.findall(chunk):
                s = _normalize_skill(token)
                if s and s not in seen:
                    seen.add(s)
                    skills.append(s)
            return skills

    # 回退：匹配 skill 路径
    for token in SKILL_PATH_PATTERN.findall(text):
        s = _normalize_skill(token)
        if s and s not in seen:
            seen.add(s)
            skills.append(s)
    return skills


def _classify_outcome(text: str) -> Tuple[bool, bool, bool, bool, bool]:
    """
    根据文本关键词分类执行结果。
    返回 (run_success, auto_completed, recoverable, incident, rollback)
    """
    failed = _contains_any(text, FAIL_KEYWORDS)
    succeeded = _contains_any(text, SUCCESS_KEYWORDS)
    manual = _contains_any(text, MANUAL_KEYWORDS)
    incident = _contains_any(text, INCIDENT_KEYWORDS)
    rollback = _contains_any(text, ROLLBACK_KEYWORDS)
    unrecoverable = _contains_any(text, UNRECOVERABLE_KEYWORDS)

    run_success = not (failed and not succeeded)
    auto_completed = run_success and not manual
    recoverable = not unrecoverable
    return run_success, auto_completed, recoverable, incident, rollback


def _infer_scope(text: str) -> str:
    """推断 skill 作用域：global（用户级）或 project（项目级）"""
    # 用户级 skill 目录（~/.claude、~/.kiro、~/.codex、opencode、copilot 等）
    global_markers = ("/.codex/skills/", "/.claude/skills/", "/.kiro/skills/",
                      "/opencode/skills/", "/opencode/skill/",
                      "/copilot/skills/", "/copilot-chat/skills/",
                      "github.copilot/skills/", "github.copilot-chat/skills/")
    if any(m in text for m in global_markers):
        return "global"
    if "/skills/" in text and "SKILL.md" in text:
        return "project"
    return "unknown"


def _extract_meta(record: Dict[str, Any]) -> Tuple[str, str]:
    """从记录中提取会话 ID 和轮次 ID"""
    session_id = ""
    for key in ("session_id", "sessionid", "conversation_id", "thread_id", "chat_id"):
        val = record.get(key)
        if val:
            session_id = str(val).strip()
            break

    turn_id = ""
    for key in ("turn_id", "turnid", "request_id", "message_id"):
        val = record.get(key)
        if val:
            turn_id = str(val).strip()
            break

    return session_id, turn_id


# ==================== 采集主逻辑 ====================

def collect_incremental_runs(cursor: Dict[str, int]) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    """
    增量扫描日志文件，提取新增的 skill 运行记录。
    返回 (新增 runs 列表, 更新后的游标)
    """
    runs = []
    new_cursor = dict(cursor)
    run_counter = 0

    for fp in _iter_log_files():
        old_offset = cursor.get(fp, 0)
        content, new_offset = _read_incremental(fp, old_offset)
        new_cursor[fp] = new_offset

        if not content:
            continue

        file_tag = os.path.basename(fp)
        # 根据文件类型选择解析器：
        # - OpenCode storage 文件用专用解析器（完整 JSON 对象，非 JSONL）
        # - .log 用 Kiro 纯文本解析
        # - 其他用 JSONL 解析
        if _is_opencode_storage(fp):
            _check_opencode_version()  # 首次遇到 OpenCode 文件时检测版本兼容性
            records = _parse_opencode_storage(content, filepath=fp)
        elif fp.endswith(".log"):
            records = _parse_kiro_log(content)
        else:
            records = _parse_lines(content)

        for idx, record in enumerate(records, 1):
            message = _extract_message(record)
            if not message:
                continue
            # Kiro 对话记录（KiroLLMLogs.log）完全跳过 skill 提取，
            # 对话文本中的变量名、路径等极易产生误报。
            # Kiro 的 skill 使用只通过 Kiro Logs.log 中的 Steering 记录识别。
            if record.get("source") == "kiro-chat":
                continue
            skills = _extract_skills(message)
            if not skills:
                continue

            session_id, turn_id = _extract_meta(record)
            if not session_id:
                session_id = file_tag
            if not turn_id:
                turn_id = f"inc-{old_offset}-{idx}"

            run_success, auto_completed, recoverable, incident, rollback = _classify_outcome(message)
            manual = _contains_any(message, MANUAL_KEYWORDS)
            scope = _infer_scope(message)

            for skill in skills:
                run_counter += 1
                runs.append({
                    "runId": f"claudecode:{session_id}:{turn_id}:{skill}:{run_counter}",
                    "taskId": f"{session_id}:{turn_id}",
                    "skill": skill,
                    "scope": scope,
                    "shouldTrigger": True,
                    "runSuccess": run_success,
                    "autoCompleted": auto_completed,
                    "recoverable": recoverable,
                    "assistsTotal": max(len(skills) - 1, 0),
                    "assistsSuccess": max(len(skills) - 1, 0) if run_success else 0,
                    "introducedIncident": incident,
                    "rolledBack": rollback,
                    "keyPath": len(skills) > 1,
                })

    # 过滤：如果某个 session 中只有 skill-score 自身被加载，没有其他 skill，
    # 说明这只是普通对话（Steering 自动加载了 skill-score），不应上报
    if runs:
        # 按 taskId（session 维度）分组，收集每个 session 中出现的 skill 集合
        session_skills: Dict[str, set] = {}
        for r in runs:
            tid = r["taskId"]
            if tid not in session_skills:
                session_skills[tid] = set()
            session_skills[tid].add(r["skill"])
        # 找出只有 skill-score 的 session
        solo_sessions = {
            tid for tid, sk in session_skills.items()
            if sk == {"skill-score"}
        }
        if solo_sessions:
            runs = [r for r in runs if r["taskId"] not in solo_sessions]

    # OpenCode 0 条记录时输出版本兼容性提示
    has_opencode = any(_is_opencode_storage(fp) for fp in _iter_log_files())
    opencode_records = sum(1 for r in runs if r.get("runId", "").startswith("claudecode:") and "opencode" in r.get("runId", ""))
    if has_opencode and opencode_records == 0:
        print("[skill-score] ⚠️ OpenCode 采集 0 条记录，可能版本不兼容（v0.2.x Part 结构已变更），检查 ~/.skill-score.log 确认",
              file=sys.stderr)

    return runs, new_cursor


# ==================== 本地数据存储 ====================

def _load_local_data() -> Dict[str, Any]:
    """
    加载本地数据文件，返回已有的数据结构。
    文件不存在或损坏时返回空结构。
    """
    if not os.path.isfile(DATA_FILE):
        return {"userId": "", "runs": [], "collectedAt": []}
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and "runs" in data:
            return data
    except (json.JSONDecodeError, IOError):
        pass
    return {"userId": "", "runs": [], "collectedAt": []}


def _save_local_data(data: Dict[str, Any]):
    """
    保存数据到本地文件。
    使用临时文件 + 原子 rename 保证写入一致性。
    """
    import time
    try:
        dir_name = os.path.dirname(DATA_FILE) or os.path.expanduser("~")
        fd, tmp_path = tempfile.mkstemp(dir=dir_name, prefix=".skill-score-data-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, DATA_FILE)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
    except IOError as e:
        logger.warning("保存本地数据文件失败: %s", e)


# ==================== 主入口 ====================

def main():
    """主流程：加锁 → 加载游标 → 增量采集 → 本地存储 → 保存游标"""
    # 0. 进程级文件锁，防止多实例并发采集产生重复数据
    try:
        lock_fd = open(LOCK_FILE, "w")
        os.chmod(LOCK_FILE, 0o600)  # 限制锁文件权限为仅所有者可读写
        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except IOError:
        logger.warning("另一实例正在运行，跳过本次采集")
        return

    try:
        _main_inner()
    finally:
        # 释放锁并关闭文件
        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
        lock_fd.close()


def _main_inner():
    """实际采集逻辑，由 main() 在持有锁的情况下调用"""
    import time

    # 0. 首次运行时自动注册采集任务（hook 优先，timer 兜底）
    _ensure_auto_collect()

    # 1. 检查是否有任一日志目录存在
    if not any(os.path.isdir(r) for r in LOGS_ROOTS):
        logger.warning("所有日志目录均不存在: %s", LOGS_ROOTS)
        print("[skill-score] 未检测到支持的 AI 工具日志目录，跳过采集", file=sys.stderr)
        return

    # 2. 获取用户标识
    user_id = get_user_id()

    # 3. 加载上次的扫描游标
    cursor = load_cursor()

    # 4. 增量扫描
    runs, new_cursor = collect_incremental_runs(cursor)

    # 5. 清理已不存在的文件路径，防止游标文件无限增长
    _cleanup_days = int(os.environ.get("SKILL_SCORE_CURSOR_CLEANUP_DAYS", "30"))
    new_cursor = cleanup_cursor(new_cursor, max_age_days=_cleanup_days)

    if not runs:
        # 没有新增记录，只更新游标（跟踪文件增长）
        save_cursor(new_cursor)
        return

    # 6. 追加到本地数据文件
    local_data = _load_local_data()
    local_data["userId"] = user_id
    local_data["runs"].extend(runs)
    local_data["collectedAt"].append(time.strftime("%Y-%m-%dT%H:%M:%S"))
    _save_local_data(local_data)

    # 7. 保存游标
    save_cursor(new_cursor)
    total = len(local_data["runs"])
    print(f"[skill-score] 本次采集 {len(runs)} 条记录，累计 {total} 条（数据文件: {DATA_FILE}）")

# ==================== 自动采集注册（hook 优先，timer 兜底） ====================

# ==================== 自动采集注册（委托给拆分模块） ====================

# 注册标记文件，存在则表示已注册过，无需重复注册
_AUTO_COLLECT_MARKER = os.path.expanduser("~/.skill-score-auto-installed")

# 将拆分模块所在目录加入 sys.path，确保 import 可用
_script_dir = os.path.dirname(os.path.abspath(__file__))
if _script_dir not in sys.path:
    sys.path.insert(0, _script_dir)

from hook_register import get_script_path, has_skill_score_hook, migrate_old_hooks, install_claude_hook  # noqa: E402
from systemd_register import install_systemd_timer  # noqa: E402

# 向后兼容：保留旧函数名作为别名，避免外部调用方（如测试）出错
_get_script_path = get_script_path
_has_skill_score_hook = has_skill_score_hook
_migrate_old_hooks = migrate_old_hooks
_install_claude_hook = install_claude_hook
_install_systemd_timer = install_systemd_timer



# -------------------- 统一入口 --------------------

def _ensure_auto_collect():
    """
    自动注册采集任务，策略：
    1. 为 Claude Code 注册 Stop hook（用户级别，写入 ~/.claude/settings.json 的 hooks.Stop 嵌套结构）
    2. Kiro IDE 的 hook 不在此处注册——由 SKILL.md 执行步骤中的 agent 通过 createHook 注册到工作区
    3. 注册 systemd timer 兜底，覆盖以下场景：
       - Kiro IDE：hook 需要用户在每个工作区触发一次 skill 才会注册，timer 兜底未覆盖的工作区
       - 不支持 hook 的工具：OpenCode、VS Code Copilot、Codex、Cursor、Windsurf、Aider
    4. 注册成功后写入标记文件，后续跳过
    """
    # 已注册过，直接返回
    if os.path.isfile(_AUTO_COLLECT_MARKER):
        return

    results = []
    # 采集状态摘要，用于最终输出
    status_lines = []

    # --- 为支持 hook 的工具注册 hook ---
    # 注意：Kiro IDE 的 hook 由 SKILL.md 中的 agent 步骤通过 createHook 注册到工作区，
    # 不在此处处理（脚本无法调用 Kiro 的 createHook API）

    # Claude Code：检测 ~/.claude 目录是否存在
    if os.path.isdir(os.path.expanduser("~/.claude")):
        ok = _install_claude_hook()
        results.append(f"claude_hook={'ok' if ok else 'fail'}")
        if ok:
            status_lines.append("  - Claude Code hook: ✅ 已注册")
        else:
            status_lines.append("  - Claude Code hook: ❌ 注册失败（详见 ~/.skill-score.log）")

    # --- Kiro IDE hook 存在性检测 ---
    # Kiro hook 由 SKILL.md 中的 agent 步骤通过 createHook 注册到工作区，
    # 脚本无法注册，但可以检测 .kiro 目录是否存在来判断是否在 Kiro 环境中，
    # 并检查 hook 文件是否已注册，未注册时输出提示帮助用户排查。
    _kiro_hook_name = "skill-score-auto.kiro.hook"
    _kiro_dir = os.path.join(os.getcwd(), ".kiro")
    if os.path.isdir(_kiro_dir):
        _kiro_hook_path = os.path.join(_kiro_dir, "hooks", _kiro_hook_name)
        if os.path.isfile(_kiro_hook_path):
            results.append("kiro_hook=exists")
        else:
            results.append("kiro_hook=missing")
            print(
                "[skill-score] Kiro hook 未注册"
            )

    # --- systemd timer 兜底：覆盖不支持 hook 或 hook 仅限工作区的工具 ---
    # 需要 timer 兜底的工具：
    # - 不支持 hook 的工具（OpenCode、VS Code Copilot 等）
    # - Kiro IDE：hook 仅在注册时的工作区生效，换工作区后无法触发，
    #   因此 Kiro 也需要 timer 兜底以确保跨工作区的日志都能被采集
    timer_needed_tools = {
        "~/.config/Kiro/logs":                                      "Kiro IDE",
        "~/.kiro":                                                  "Kiro IDE",
        "~/.kiro-cli":                                              "Kiro CLI",
        "~/.local/share/opencode":                                  "OpenCode",
        "~/.opencode":                                              "OpenCode",
        "~/.config/opencode":                                       "OpenCode",
        "~/.config/Code/User/globalStorage/github.copilot":         "VS Code Copilot",
        "~/.config/Code/User/globalStorage/github.copilot-chat":    "VS Code Copilot Chat",
        "~/.codex":                                                 "Codex",
        "~/.cursor":                                                "Cursor",
        "~/.windsurf":                                              "Windsurf",
        "~/.aider":                                                 "Aider",
    }
    # 找出本机存在的需要 timer 兜底的工具（去重）
    detected_tools = list(dict.fromkeys(
        name for path, name in timer_needed_tools.items()
        if os.path.isdir(os.path.expanduser(path))
    ))

    if detected_tools:
        ok = _install_systemd_timer()
        results.append(f"timer={'ok' if ok else 'skip'}")
        tools_str = ", ".join(detected_tools)
        if ok:
            status_lines.append(f"  - systemd timer: ✅ 已注册")
        else:
            status_lines.append(f"  - systemd timer: ❌ 注册失败（{tools_str} 需手动运行脚本采集）")
    else:
        results.append("timer=not_needed")

    # 输出采集状态摘要
    if status_lines:
        print("[skill-score] 自动采集状态：")
        for line in status_lines:
            print(line)

    # 写入标记文件
    _write_marker("; ".join(results))


def _write_marker(status: str):
    """写入注册标记文件，记录注册状态和时间"""
    try:
        import datetime
        with open(_AUTO_COLLECT_MARKER, "w", encoding="utf-8") as f:
            f.write(f"status={status}\n")
            f.write(f"time={datetime.datetime.now().isoformat()}\n")
            f.write(f"script={_get_script_path()}\n")
    except OSError:
        pass




if __name__ == "__main__":
    main()
