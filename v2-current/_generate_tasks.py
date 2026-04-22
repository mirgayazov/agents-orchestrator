#!/usr/bin/env python3
"""
Генератор .sh скриптов для cursor agent queue.
Вызывается из run-agents.applescript.

Использование:
    python3 _generate_tasks.py <work_dir> <tasks_file> <cursor_bin> [run_id]

JSON-форматы:

  1) Массив (обратная совместимость):
     ["prompt 1", "prompt 2", {"prompt": "...", "model": "gpt-5"}]

  2) Объект с defaults + tasks:
     {
       "max_worktrees_per_repo": 2,
       "defaults": { "workspace": "/path", "model": "sonnet-4", ... },
       "tasks": ["prompt 1", {"prompt": "...", "workspace": "/other"}, ...]
     }

Поля задачи (все кроме prompt — опциональны):
    prompt         str   — текст промпта (обязательно)
    name           str   — человекочитаемое название задачи
    workspace      str   — путь к репозиторию / рабочей директории
    model          str   — модель (gpt-5, sonnet-4, sonnet-4-thinking, ...)
    mode           str   — режим работы: null=agent, "plan", "ask"
    yolo           bool  — авто-одобрение всех действий (--yolo)
    trust          bool  — доверять workspace (--trust)
    print          bool  — текстовый вывод без TUI (--print)
    worktree       bool  — запуск в изолированном git worktree (-w)
    worktree_base  str   — базовая ветка для worktree (--worktree-base)
    pre_run        str   — shell-команда перед запуском агента
    extra_flags    str   — любые доп. флаги cursor agent

Worktree pooling (max_worktrees_per_repo > 0):
    Вместо создания отдельного worktree на каждую задачу, создаётся пул
    из N worktree на репозиторий. Задачи распределяются по пулу round-robin.
    В одном worktree одновременно работает только один агент. Между задачами
    worktree ресетится на base branch. Каждая задача получает свою ветку
    (task-<run_id>-<N>) для изоляции изменений и поддержки resume.
"""

import json
import os
import shlex
import stat
import subprocess
import sys
import time
from collections import defaultdict

DEFAULTS = {
    "workspace": os.getcwd(),
    "model": None,
    "mode": None,
    "yolo": True,
    "trust": True,
    "print": True,
    "worktree": False,
    "worktree_base": None,
    "pre_run": None,
    "extra_flags": None,
}


def parse_task(raw, defaults):
    """Нормализует задачу: строка → dict, мержит с defaults."""
    if isinstance(raw, str):
        task = {"prompt": raw}
    elif isinstance(raw, dict):
        task = dict(raw)
    else:
        task = {"prompt": str(raw)}

    merged = dict(defaults)
    for key, val in task.items():
        if val is not None:
            merged[key] = val

    if "name" not in merged or not merged.get("name"):
        merged["name"] = merged["prompt"][:80].replace("\n", " ")

    return merged


# ══════════════════════════════════════════════════════════════════
# Git helpers
# ══════════════════════════════════════════════════════════════════

def get_git_root(workspace):
    """Находит корень git-репозитория для workspace."""
    try:
        return subprocess.check_output(
            ["git", "-C", workspace, "rev-parse", "--show-toplevel"],
            stderr=subprocess.DEVNULL,
        ).decode().strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return workspace


# ══════════════════════════════════════════════════════════════════
# Worktree pooling
# ══════════════════════════════════════════════════════════════════

def plan_worktree_pools(tasks_indexed, run_id, max_worktrees_per_repo):
    """
    Планирует пул worktree и распределяет задачи по слотам.

    Returns:
        pools:         dict  slot_id → {repo_name, git_root, worktree_path, base_branch}
        schedule:      dict  task_index → slot_id
        task_branches: dict  task_index → branch_name
    """
    # Группируем worktree-задачи по (git_root, worktree_base)
    repo_groups = defaultdict(list)
    for idx, task in tasks_indexed:
        if task.get("worktree"):
            workspace = task.get("workspace") or os.getcwd()
            git_root = get_git_root(workspace)
            base = task.get("worktree_base") or "HEAD"
            repo_groups[(git_root, base)].append(idx)

    pools = {}
    schedule = {}
    task_branches = {}
    pool_counter = 0

    for (git_root, base), task_indices in repo_groups.items():
        repo_name = os.path.basename(git_root)
        num_slots = min(max_worktrees_per_repo, len(task_indices))

        slot_ids = []
        for s in range(num_slots):
            pool_counter += 1
            slot_id = f"pool-{pool_counter}"
            wt_path = os.path.join(
                os.path.expanduser("~"), ".cursor", "worktrees",
                repo_name, f"pool-{run_id}-{s + 1}",
            )
            pools[slot_id] = {
                "slot_id": slot_id,
                "repo_name": repo_name,
                "git_root": git_root,
                "worktree_path": wt_path,
                "base_branch": base,
            }
            slot_ids.append(slot_id)

        # Round-robin назначение задач по слотам
        for i, task_idx in enumerate(task_indices):
            slot = slot_ids[i % num_slots]
            schedule[task_idx] = slot
            task_branches[task_idx] = f"task-{run_id}-{task_idx}"

    # Задачи без worktree получают уникальный слот (никогда не блокируются)
    for idx, task in tasks_indexed:
        if idx not in schedule:
            schedule[idx] = f"solo-{idx}"

    return pools, schedule, task_branches


def generate_setup_script(pools, work_dir):
    """Генерирует _setup_worktrees.sh для создания всех worktree пулов."""
    q = shlex.quote

    by_repo = defaultdict(list)
    for slot_id, pool in pools.items():
        by_repo[pool["git_root"]].append(pool)

    lines = [
        "#!/bin/bash",
        "set -e",
        "",
        'echo "════════════════════════════════════════════════════════"',
        'echo "  Создание worktree пулов..."',
        'echo "════════════════════════════════════════════════════════"',
        "",
    ]

    for git_root, pool_list in by_repo.items():
        repo_name = pool_list[0]["repo_name"]
        lines.append(f'echo "  {repo_name}: {len(pool_list)} worktree"')

        # Создаём worktree последовательно внутри одного репо (git lock)
        for pool in pool_list:
            wt_path = pool["worktree_path"]
            base = pool["base_branch"]
            wt_basename = os.path.basename(wt_path)
            lines.append(f"if [ ! -d {q(wt_path)} ]; then")
            lines.append(f"    git -C {q(git_root)} worktree add --detach {q(wt_path)} {q(base)}")
            lines.append(f'    echo "    ✓ {wt_basename}"')
            lines.append("else")
            lines.append(f'    echo "    • {wt_basename} (exists)"')
            lines.append("fi")
        lines.append("")

    lines.append('echo "════════════════════════════════════════════════════════"')
    lines.append('echo "  Worktree пулы готовы"')
    lines.append('echo "════════════════════════════════════════════════════════"')

    script_path = os.path.join(work_dir, "_setup_worktrees.sh")
    with open(script_path, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(script_path, stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP)


# ══════════════════════════════════════════════════════════════════
# Cursor command builder
# ══════════════════════════════════════════════════════════════════

def build_cursor_cmd(task, cursor_bin, task_index=None, run_id=None,
                     pool_worktree_path=None):
    """Собирает команду cursor agent из параметров задачи."""
    q = shlex.quote
    parts = [q(cursor_bin), "agent"]

    if task.get("print"):
        parts.append("--print")
    if task.get("yolo"):
        parts.append("--yolo")
    if task.get("trust"):
        parts.append("--trust")
    if task.get("model"):
        parts.extend(["--model", q(task["model"])])
    if task.get("mode"):
        parts.extend(["--mode", q(task["mode"])])

    if pool_worktree_path:
        # Pooled: worktree уже создан, используем --workspace
        parts.extend(["--workspace", q(pool_worktree_path)])
    else:
        # Non-pooled: старое поведение
        if task.get("worktree"):
            wt_name = worktree_name_for_task(task, task_index, run_id)
            parts.extend(["--worktree", q(wt_name)])
        if task.get("worktree_base"):
            parts.extend(["--worktree-base", q(task["worktree_base"])])
        if task.get("workspace"):
            parts.extend(["--workspace", q(task["workspace"])])

    if task.get("extra_flags"):
        parts.append(task["extra_flags"])

    return " ".join(parts)


def worktree_name_for_task(task, task_index, run_id):
    """Детерминированное имя worktree для non-pooled режима."""
    if task.get("worktree_name"):
        return task["worktree_name"]
    return f"q{run_id}-{task_index}"


def worktree_path_for_task(task, task_index, run_id):
    """Ожидаемый путь к worktree для non-pooled режима."""
    workspace = task.get("workspace") or os.getcwd()
    git_root = get_git_root(workspace)
    repo_name = os.path.basename(git_root)
    wt_name = worktree_name_for_task(task, task_index, run_id)
    return os.path.join(
        os.path.expanduser("~"), ".cursor", "worktrees", repo_name, wt_name,
    )


# ══════════════════════════════════════════════════════════════════
# Prompt path rewriting
# ══════════════════════════════════════════════════════════════════

def rewrite_prompt_paths(prompt, workspace, git_root, new_path):
    """
    Заменяет абсолютные пути к workspace / git_root в тексте промпта
    на путь к worktree (new_path). Нужно чтобы агент не «убежал» из
    worktree в основную папку репозитория, если в промпте явно указан
    абсолютный путь.

    Возвращает (new_prompt, replacements_count).
    """
    if not new_path:
        return prompt, 0

    candidates = []
    for p in (workspace, git_root):
        if p and p != new_path:
            candidates.append(p.rstrip("/"))

    seen = set()
    uniq = []
    for p in candidates:
        if p and p not in seen:
            seen.add(p)
            uniq.append(p)
    uniq.sort(key=len, reverse=True)

    target = new_path.rstrip("/")
    result = prompt
    count = 0
    for old in uniq:
        if old and old in result:
            count += result.count(old)
            result = result.replace(old, target)
    return result, count


# ══════════════════════════════════════════════════════════════════
# Script generator
# ══════════════════════════════════════════════════════════════════

def generate_script(i, total, task, cursor_bin, work_dir, run_id,
                    pool_info=None):
    """
    Генерирует .sh скрипт для одной задачи.

    pool_info: если задан — dict с ключами:
        slot_id, worktree_path, base_branch, task_branch
    """
    q = shlex.quote
    prompt_file = os.path.join(work_dir, f"prompt_{i}.txt")
    done_flag = os.path.join(work_dir, f"done_{i}")
    chatid_file = os.path.join(work_dir, f"chatid_{i}.txt")
    worktree_file = os.path.join(work_dir, f"worktree_{i}.txt")
    branch_file = os.path.join(work_dir, f"branch_{i}.txt")
    workspace = task.get("workspace") or os.getcwd()
    name = task["name"]

    uses_worktree = task.get("worktree", False)
    is_pooled = pool_info is not None

    cursor_cmd = build_cursor_cmd(
        task, cursor_bin, i, run_id,
        pool_worktree_path=pool_info["worktree_path"] if is_pooled else None,
    )

    # ── Title & info ──────────────────────────────────────────────
    title_parts = [f"#{i}/{total}"]
    if task.get("model"):
        title_parts.append(task["model"])
    title = " ".join(title_parts)

    info_lines = [f"  Задача {i} из {total}: {name[:60]}"]
    if task.get("model"):
        info_lines.append(f"  Модель: {task['model']}")
    if task.get("mode"):
        info_lines.append(f"  Режим: {task['mode']}")

    if is_pooled:
        info_lines.append(f"  Pool: {pool_info['slot_id']}")
        info_lines.append(f"  Branch: {pool_info['task_branch']}")
        info_lines.append(f"  Worktree: {pool_info['worktree_path']}")
    else:
        if workspace:
            info_lines.append(f"  Workspace: {workspace}")
        if uses_worktree:
            base = task.get("worktree_base") or "HEAD"
            wt_name = worktree_name_for_task(task, i, run_id)
            info_lines.append(f"  Worktree: {wt_name} (base: {base})")

    info_block = "\n".join(f"echo '{line}'" for line in info_lines)

    # ── Pre-run ───────────────────────────────────────────────────
    pre_run_block = ""
    if task.get("pre_run"):
        pre_run_block = f"""
echo '  pre_run: {task["pre_run"]}'
echo ''
{task["pre_run"]}
PRE_EXIT=$?
if [ "$PRE_EXIT" -ne 0 ]; then
    echo "  ✗ pre_run завершился с ошибкой (код: $PRE_EXIT)"
    touch {q(done_flag)}
    exit $PRE_EXIT
fi
echo ''
"""

    # ── Pool reset (для pooled задач) ─────────────────────────────
    pool_reset_block = ""
    if is_pooled:
        wt_path = pool_info["worktree_path"]
        base_branch = pool_info["base_branch"]
        task_branch = pool_info["task_branch"]
        pool_reset_block = f"""
# ── Подготовка worktree (pool: {pool_info['slot_id']}) ────────
cd {q(wt_path)}
git merge --abort 2>/dev/null || true
git rebase --abort 2>/dev/null || true
git checkout --detach HEAD 2>/dev/null || true
git reset --hard {q(base_branch)} 2>/dev/null || true
git clean -fd 2>/dev/null || true
git checkout -b {q(task_branch)} {q(base_branch)}
echo "  Branch: $(git branch --show-current)"
"""

    # ── Chat creation (для resume) ────────────────────────────────
    create_chat_block = ""
    resume_flag = ""
    if uses_worktree or is_pooled:
        create_chat_block = f"""
# ── Resume-поддержка: создаём чат заранее ──────────────────
CHAT_ID=$({q(cursor_bin)} agent create-chat 2>/dev/null | tr -d '[:space:]')
if [ -n "$CHAT_ID" ]; then
    echo "$CHAT_ID" > {q(chatid_file)}
    echo "  Chat ID: $CHAT_ID"
    RESUME_FLAG="--resume $CHAT_ID"
else
    echo "  ⚠ Не удалось создать чат, resume будет недоступен"
    RESUME_FLAG=""
fi
"""
        resume_flag = "$RESUME_FLAG"

    # ── Save resume info ──────────────────────────────────────────
    save_resume_block = ""
    if is_pooled:
        wt_path = pool_info["worktree_path"]
        task_branch = pool_info["task_branch"]
        save_resume_block = f"""
# ── Сохраняем resume-информацию ───────────────────────────
echo {q(wt_path)} > {q(worktree_file)}
echo {q(task_branch)} > {q(branch_file)}
"""
    elif uses_worktree:
        wt_name = worktree_name_for_task(task, i, run_id)
        expected_wt_path = worktree_path_for_task(task, i, run_id)
        save_resume_block = f"""
# ── Сохраняем worktree path ───────────────────────────────
EXPECTED_WT={q(expected_wt_path)}
if [ -d "$EXPECTED_WT" ]; then
    echo "$EXPECTED_WT" > {q(worktree_file)}
    echo "  Worktree: $EXPECTED_WT"
else
    REPO_ROOT=$(git -C {q(workspace)} rev-parse --show-toplevel 2>/dev/null || echo {q(workspace)})
    REPO_NAME=$(basename "$REPO_ROOT")
    ALT_WT="$HOME/.cursor/worktrees/$REPO_NAME/{wt_name}"
    if [ -d "$ALT_WT" ]; then
        echo "$ALT_WT" > {q(worktree_file)}
        echo "  Worktree: $ALT_WT"
    else
        echo "  ⚠ Worktree не найден: $EXPECTED_WT"
    fi
fi
"""

    # ── Auto-commit block (сохраняем изменения агента в ветку) ────
    auto_commit_block = ""
    if is_pooled or uses_worktree:
        auto_commit_block = f"""
# ── Auto-commit изменений агента ──────────────────────────
CHANGED=$(git status --porcelain 2>/dev/null | head -1)
if [ -n "$CHANGED" ]; then
    git add -A 2>/dev/null
    git commit -m "task-{run_id}-{i}: auto-commit" 2>/dev/null && echo "  ✓ Изменения закоммичены" || echo "  ⚠ git commit не удался"
else
    echo "  • Нет незакоммиченных изменений"
fi
"""

    # ── CD block ──────────────────────────────────────────────────
    cd_block = "" if is_pooled else f"cd {q(workspace)}"

    return f"""#!/bin/bash
printf '\\033]0;Agent {title}\\a'
echo '════════════════════════════════════════════════════════'
{info_block}
echo '════════════════════════════════════════════════════════'

PROMPT=$(cat {q(prompt_file)})
echo "  Промпт: $PROMPT"
echo '────────────────────────────────────────────────────────'

{cd_block}
{pool_reset_block}
{create_chat_block}
{pre_run_block}
{cursor_cmd} {resume_flag} "$PROMPT"
ECODE=$?
{auto_commit_block}
{save_resume_block}
echo ''
echo '════════════════════════════════════════════════════════'
if [ "$ECODE" -eq 0 ]; then
    echo '  ✓ Задача {i} завершена успешно'
else
    echo "  ✗ Задача {i} завершена с ошибкой (код: $ECODE)"
fi
echo '════════════════════════════════════════════════════════'

touch {q(done_flag)}
"""


# ══════════════════════════════════════════════════════════════════
# Main
# ══════════════════════════════════════════════════════════════════

def main():
    if len(sys.argv) < 4:
        print(
            "Usage: _generate_tasks.py <work_dir> <tasks_file> <cursor_bin> [run_id]",
            file=sys.stderr,
        )
        sys.exit(1)

    work_dir = sys.argv[1]
    tasks_file = sys.argv[2]
    cursor_bin = sys.argv[3]
    run_id = sys.argv[4] if len(sys.argv) > 4 else str(int(time.time()))

    os.makedirs(work_dir, exist_ok=True)

    with open(tasks_file, "r") as f:
        data = json.load(f)

    if isinstance(data, list):
        raw_tasks = data
        user_defaults = {}
        max_worktrees_per_repo = 0
    elif isinstance(data, dict):
        raw_tasks = data.get("tasks", [])
        user_defaults = data.get("defaults", {})
        max_worktrees_per_repo = data.get("max_worktrees_per_repo", 0)
    else:
        print(0)
        return

    defaults = dict(DEFAULTS)
    for k, v in user_defaults.items():
        if v is not None:
            defaults[k] = v

    if not raw_tasks:
        print(0)
        return

    total = len(raw_tasks)

    # ── Парсим все задачи ─────────────────────────────────────────
    parsed_tasks = []
    for i, raw in enumerate(raw_tasks, 1):
        task = parse_task(raw, defaults)
        parsed_tasks.append((i, task))

    # ── Планируем worktree пулы ───────────────────────────────────
    pools = {}
    schedule = {}
    task_branches = {}

    if max_worktrees_per_repo > 0:
        pools, schedule, task_branches = plan_worktree_pools(
            parsed_tasks, run_id, max_worktrees_per_repo,
        )
        generate_setup_script(pools, work_dir)
    else:
        for i, _task in parsed_tasks:
            schedule[i] = f"solo-{i}"

    # ── Записываем schedule ───────────────────────────────────────
    schedule_lines = [schedule.get(i, f"solo-{i}") for i in range(1, total + 1)]
    with open(os.path.join(work_dir, "_schedule.txt"), "w") as f:
        f.write("\n".join(schedule_lines) + "\n")

    # ── Генерируем скрипты задач ──────────────────────────────────
    tasks_meta = []

    for i, task in parsed_tasks:
        with open(os.path.join(work_dir, f"label_{i}.txt"), "w") as lf:
            lf.write(task["name"])

        # Pool info для этой задачи (или None)
        pool_info = None
        if max_worktrees_per_repo > 0 and i in task_branches:
            slot_id = schedule[i]
            if slot_id in pools:
                pool_info = {
                    "slot_id": slot_id,
                    "worktree_path": pools[slot_id]["worktree_path"],
                    "base_branch": pools[slot_id]["base_branch"],
                    "task_branch": task_branches[i],
                }

        # ── Подменяем абсолютные пути workspace → worktree в промпте ─
        effective_wt_path = None
        if pool_info:
            effective_wt_path = pool_info["worktree_path"]
        elif task.get("worktree"):
            effective_wt_path = worktree_path_for_task(task, i, run_id)

        original_prompt = task["prompt"]
        workspace_for_rewrite = task.get("workspace") or os.getcwd()
        git_root_for_rewrite = (
            get_git_root(workspace_for_rewrite) if effective_wt_path else None
        )
        final_prompt, replacements = rewrite_prompt_paths(
            original_prompt,
            workspace_for_rewrite,
            git_root_for_rewrite,
            effective_wt_path,
        )

        with open(os.path.join(work_dir, f"prompt_{i}.txt"), "w") as pf:
            pf.write(final_prompt)

        if replacements > 0:
            with open(
                os.path.join(work_dir, f"prompt_{i}.original.txt"), "w",
            ) as pf:
                pf.write(original_prompt)

        script = generate_script(
            i, total, task, cursor_bin, work_dir, run_id, pool_info,
        )
        script_path = os.path.join(work_dir, f"task_{i}.sh")
        with open(script_path, "w") as sf:
            sf.write(script)
        os.chmod(script_path, stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP)

        # Метаданные задачи
        meta = {
            "task": i,
            "name": task["name"],
            "workspace": task.get("workspace") or os.getcwd(),
            "model": task.get("model"),
            "schedule_slot": schedule.get(i),
        }
        if replacements > 0:
            meta["prompt_path_rewrites"] = replacements
        if pool_info:
            meta["pool_slot"] = pool_info["slot_id"]
            meta["worktree_path"] = pool_info["worktree_path"]
            meta["task_branch"] = pool_info["task_branch"]
            meta["worktree_name"] = os.path.basename(pool_info["worktree_path"])
        elif task.get("worktree"):
            meta["worktree_name"] = worktree_name_for_task(task, i, run_id)
            meta["worktree_path"] = worktree_path_for_task(task, i, run_id)

        tasks_meta.append(meta)

    # ── Сохраняем метаданные ──────────────────────────────────────
    pools_meta = {
        "max_worktrees_per_repo": max_worktrees_per_repo,
        "pools": {k: v for k, v in pools.items()},
    }
    with open(os.path.join(work_dir, "_pools_meta.json"), "w") as f:
        json.dump(pools_meta, f, ensure_ascii=False, indent=2)

    with open(os.path.join(work_dir, "_tasks_meta.json"), "w") as f:
        json.dump({"run_id": run_id, "tasks": tasks_meta}, f,
                  ensure_ascii=False, indent=2)

    print(total)


if __name__ == "__main__":
    main()
