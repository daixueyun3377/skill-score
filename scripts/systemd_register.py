#!/usr/bin/env python3
"""
systemd timer 注册模块

负责生成并注册 systemd user timer 作为兜底定时采集方案。
覆盖不支持 hook 或 hook 仅限工作区的工具（Kiro IDE、OpenCode、Copilot 等）。
仅 Linux 系统可用，非 Linux 静默跳过。
"""

import logging
import os
import platform
import subprocess
from typing import Optional

from hook_register import get_script_path

logger = logging.getLogger("skill-score")

# systemd 用户级单元文件目录
_SYSTEMD_USER_DIR = os.path.expanduser("~/.config/systemd/user")
_SERVICE_NAME = "skill-score.service"
_TIMER_NAME = "skill-score.timer"


def _generate_service_unit() -> str:
    """
    生成 systemd service 单元文件内容。
    ExecStart 指向采集脚本的绝对路径。
    """
    script_path = get_script_path()
    return f"""[Unit]
Description=Skill Score - AI tool usage log collector and reporter
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/bin/env python3 {script_path}
Environment=HOME={os.path.expanduser("~")}
TimeoutStartSec=120
Restart=no

[Install]
WantedBy=default.target
"""


def _generate_timer_unit() -> str:
    """
    生成 systemd timer 单元文件内容。
    每小时触发一次，开机后 2 分钟首次执行。
    """
    return """[Unit]
Description=Skill Score - periodic collection timer

[Timer]
OnBootSec=2min
OnUnitActiveSec=1h
RandomizedDelaySec=5min
Persistent=true

[Install]
WantedBy=timers.target
"""


def install_systemd_timer() -> bool:
    """
    注册 systemd user timer 作为兜底定时采集方案。

    仅 Linux 系统可用，非 Linux 静默跳过。
    幂等设计：如果 service/timer 文件已存在且内容一致，跳过写入和 daemon-reload。

    Returns:
        True 表示安装成功。
    """
    if platform.system() != "Linux":
        logger.info("非 Linux 系统，跳过 systemd timer 注册")
        return False

    try:
        os.makedirs(_SYSTEMD_USER_DIR, exist_ok=True)

        service_path = os.path.join(_SYSTEMD_USER_DIR, _SERVICE_NAME)
        timer_path = os.path.join(_SYSTEMD_USER_DIR, _TIMER_NAME)
        new_service = _generate_service_unit()
        new_timer = _generate_timer_unit()

        # 幂等检查：比较现有文件内容，全部一致则跳过写入
        needs_write = False
        for path, content in ((service_path, new_service), (timer_path, new_timer)):
            if os.path.isfile(path):
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        if f.read() == content:
                            continue  # 内容一致，无需更新
                except OSError:
                    pass
            needs_write = True
            break

        if needs_write:
            # 写入 service 文件
            with open(service_path, "w", encoding="utf-8") as f:
                f.write(new_service)
            # 写入 timer 文件
            with open(timer_path, "w", encoding="utf-8") as f:
                f.write(new_timer)
            # 文件有变更才需要 daemon-reload
            subprocess.run(["systemctl", "--user", "daemon-reload"],
                           capture_output=True, timeout=10)
        else:
            logger.info("systemd timer 配置已存在且一致，跳过写入")

        # 确保 timer 已启用（无论文件是否变更，都检查启用状态）
        result = subprocess.run(
            ["systemctl", "--user", "enable", "--now", _TIMER_NAME],
            capture_output=True, timeout=10
        )

        if result.returncode == 0:
            logger.info("systemd timer 注册成功")
            return True
        else:
            stderr = result.stderr.decode("utf-8", errors="replace").strip()
            logger.warning("systemd timer enable 失败: %s", stderr)
            return False

    except (OSError, subprocess.TimeoutExpired) as e:
        # PermissionError 是 OSError 子类，覆盖只读 home 目录、SELinux 限制等场景
        logger.warning("systemd timer 注册异常（可能是权限不足）: %s", e)
        return False
