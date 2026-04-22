#!/usr/bin/env python3
"""
Собирает registry.json из файлов, созданных задачами очереди.

Использование:
    python3 _build_registry.py <work_dir>

Читает:
    <work_dir>/_tasks_meta.json   — метаданные задач (от _generate_tasks.py)
    <work_dir>/_pools_meta.json   — метаданные worktree пулов
    <work_dir>/chatid_<N>.txt     — ID чата (создаётся в task_<N>.sh)
    <work_dir>/worktree_<N>.txt   — путь к worktree (создаётся в task_<N>.sh)
    <work_dir>/branch_<N>.txt     — имя ветки задачи (для pooled задач)
    <work_dir>/done_<N>           — флаг завершения задачи
    <work_dir>/log_<N>.txt        — лог задачи (для определения статуса)

Создаёт:
    <work_dir>/registry.json      — полный реестр задач для resume
"""

import json
import os
import sys
from collections import defaultdict


def read_file_stripped(path):
    """Читает файл и возвращает содержимое без пробелов, или None."""
    try:
        with open(path) as f:
            content = f.read().strip()
            return content if content else None
    except FileNotFoundError:
        return None


def detect_exit_code(work_dir, task_id):
    """Пытается определить код выхода из лога задачи."""
    log_path = os.path.join(work_dir, f"log_{task_id}.txt")
    try:
        with open(log_path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 2048))
            tail = f.read().decode("utf-8", errors="replace")

        if "✓ Задача" in tail and "завершена успешно" in tail:
            return 0
        if "✗ Задача" in tail and "завершена с ошибкой" in tail:
            return 1
    except FileNotFoundError:
        pass
    return None


def main():
    if len(sys.argv) < 2:
        print("Usage: _build_registry.py <work_dir>", file=sys.stderr)
        sys.exit(1)

    work_dir = sys.argv[1]
    meta_path = os.path.join(work_dir, "_tasks_meta.json")
    pools_path = os.path.join(work_dir, "_pools_meta.json")

    if not os.path.exists(meta_path):
        print(f"Файл метаданных не найден: {meta_path}", file=sys.stderr)
        sys.exit(1)

    with open(meta_path) as f:
        meta = json.load(f)

    pools_meta = {}
    if os.path.exists(pools_path):
        with open(pools_path) as f:
            pools_meta = json.load(f)

    run_id = meta["run_id"]
    tasks = meta["tasks"]
    registry = []

    # Собираем информацию о задачах по слотам (для группировки)
    pool_tasks = defaultdict(list)

    for task in tasks:
        tid = task["task"]

        chat_id = read_file_stripped(os.path.join(work_dir, f"chatid_{tid}.txt"))
        branch = read_file_stripped(os.path.join(work_dir, f"branch_{tid}.txt"))

        wt_from_file = read_file_stripped(
            os.path.join(work_dir, f"worktree_{tid}.txt"),
        )
        wt_path = wt_from_file or task.get("worktree_path")

        done = os.path.exists(os.path.join(work_dir, f"done_{tid}"))
        exit_code = detect_exit_code(work_dir, tid) if done else None

        if done:
            status = "success" if exit_code == 0 else (
                "error" if exit_code else "done"
            )
        else:
            status = "running"

        entry = {
            "task": tid,
            "name": task["name"],
            "workspace": task["workspace"],
            "model": task.get("model"),
            "status": status,
        }

        if chat_id:
            entry["chat_id"] = chat_id
        if wt_path:
            entry["worktree_path"] = wt_path
        if task.get("worktree_name"):
            entry["worktree_name"] = task["worktree_name"]

        # Pool-специфичные поля
        pool_slot = task.get("pool_slot")
        if pool_slot:
            entry["pool_slot"] = pool_slot
        task_branch = branch or task.get("task_branch")
        if task_branch:
            entry["task_branch"] = task_branch
        schedule_slot = task.get("schedule_slot")
        if schedule_slot:
            entry["schedule_slot"] = schedule_slot

        registry.append(entry)

        if pool_slot:
            pool_tasks[pool_slot].append(tid)

    # ── Pool summary ──────────────────────────────────────────────
    pool_summary = []
    pools = pools_meta.get("pools", {})
    for slot_id, pool in pools.items():
        task_ids = pool_tasks.get(slot_id, [])
        task_statuses = {}
        for t in registry:
            if t["task"] in task_ids:
                task_statuses[t["task"]] = t["status"]

        pool_summary.append({
            "slot_id": slot_id,
            "repo_name": pool.get("repo_name"),
            "worktree_path": pool.get("worktree_path"),
            "base_branch": pool.get("base_branch"),
            "tasks": task_ids,
            "task_statuses": task_statuses,
        })

    # ── Собираем итоговый registry ────────────────────────────────
    output = {
        "run_id": run_id,
        "work_dir": work_dir,
        "total": len(registry),
        "tasks": registry,
    }

    if pool_summary:
        output["max_worktrees_per_repo"] = pools_meta.get(
            "max_worktrees_per_repo", 0,
        )
        output["worktree_pools"] = pool_summary

    registry_path = os.path.join(work_dir, "registry.json")
    with open(registry_path, "w") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print(registry_path)

    # ── Краткая сводка ────────────────────────────────────────────
    with_chat = sum(1 for t in registry if t.get("chat_id"))
    with_wt = sum(1 for t in registry if t.get("worktree_path"))
    with_pool = sum(1 for t in registry if t.get("pool_slot"))
    lines = [f"  {len(registry)} задач | {with_chat} с chat_id | {with_wt} с worktree"]
    if pool_summary:
        lines.append(
            f"  Пулы: {len(pool_summary)} worktree | "
            f"{with_pool} задач в пулах",
        )
        for ps in pool_summary:
            task_list = ", ".join(str(t) for t in ps["tasks"])
            lines.append(
                f"    {ps['slot_id']} ({ps['repo_name']}): "
                f"задачи [{task_list}]",
            )
    print("\n".join(lines), file=sys.stderr)


if __name__ == "__main__":
    main()
