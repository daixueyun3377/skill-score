#!/usr/bin/env python3
"""
生成 50 条符合 collect_and_upload.py 采集逻辑的测试数据，
写入 ~/.skill-score-data.json 供 generate_report.py 测试。
每条记录包含 timestamp 字段，分散在最近 30 天内。
"""

import json
import os
import random
import time
import uuid

# 与 collect_and_upload.py 保持一致的数据文件路径
DATA_FILE = os.path.expanduser(
    os.environ.get("SKILL_SCORE_DATA_FILE", "~/.skill-score-data.json")
)

# 模拟 skill 列表
SKILLS = [
    "skill-1", "skill-2", "skill-3", "skill-4",
    "skill-5", "skill-6", "skill-7", "skill-8",
    "skill-9", "skill-10", "skill-11", "skill-12",
    "skill-13", "skill-14", "skill-15", "skill-16",
]
# 调用频率权重（少数 skill 高频使用）
SKILL_WEIGHTS = [15, 12, 10, 9, 8, 7, 6, 5, 4, 3, 3, 2, 2, 2, 1, 1]
SCOPES = ["project", "global", "unknown"]
SCOPE_WEIGHTS = [60, 30, 10]


def generate_runs(count: int = 50):
    """按照 collect_incremental_runs 的输出格式生成测试数据"""
    runs = []
    sessions = [str(uuid.uuid4())[:8] for _ in range(10)]
    now = time.time()

    for i in range(1, count + 1):
        skill = random.choices(SKILLS, weights=SKILL_WEIGHTS, k=1)[0]
        session_id = random.choice(sessions)
        turn_id = f"inc-{random.randint(1000, 99999)}-{i}"

        run_success = random.random() < 0.85
        manual = random.random() < 0.20
        auto_completed = run_success and not manual
        recoverable = True if run_success else (random.random() < 0.7)
        incident = not run_success and (random.random() < 0.15)
        rollback = not run_success and (random.random() < 0.10)
        skills_count = random.choices([1, 2, 3], weights=[80, 15, 5], k=1)[0]
        scope = random.choices(SCOPES, weights=SCOPE_WEIGHTS, k=1)[0]

        # 随机分散到最近 30 天内，工作日密度更高
        days_ago = random.triangular(0, 30, 3)  # 偏向最近几天
        ts = now - days_ago * 86400 + random.randint(0, 36000)  # 加随机小时偏移
        timestamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts))

        runs.append({
            "runId": f"claudecode:{session_id}:{turn_id}:{skill}:{i}",
            "taskId": f"{session_id}:{turn_id}",
            "skill": skill,
            "scope": scope,
            "timestamp": timestamp,
            "shouldTrigger": True,
            "runSuccess": run_success,
            "autoCompleted": auto_completed,
            "recoverable": recoverable,
            "assistsTotal": max(skills_count - 1, 0),
            "assistsSuccess": max(skills_count - 1, 0) if run_success else 0,
            "introducedIncident": incident,
            "rolledBack": rollback,
            "keyPath": skills_count > 1,
        })

    # 按时间排序
    runs.sort(key=lambda r: r["timestamp"])
    return runs


def main():
    runs = generate_runs(50)
    data = {
        "userId": "test-user",
        "runs": runs,
        "collectedAt": [time.strftime("%Y-%m-%dT%H:%M:%S")],
    }
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"[skill-score] 已生成 {len(runs)} 条测试数据 → {DATA_FILE}")


if __name__ == "__main__":
    main()
