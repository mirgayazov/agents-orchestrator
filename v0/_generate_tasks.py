#!/usr/bin/env python3
"""
Генератор .sh скриптов для cursor agent queue.
Вызывается из run-agents.applescript.

Использование:
    python3 _generate_tasks.py <work_dir> <tasks_file> <cursor_bin>

Поддержка JSON-форматов:

  1) Массив (обратная совместимость):
     ["prompt 1", "prompt 2", {"prompt": "...", "model": "gpt-5"}]

  2) Объект с defaults + tasks:
     {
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

Выводит количество задач в stdout.
"""

import json
import os
import shlex
import stat
import sys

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


def build_cursor_cmd(task, cursor_bin):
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
    if task.get("worktree"):
        parts.append("-w")
    if task.get("worktree_base"):
        parts.extend(["--worktree-base", q(task["worktree_base"])])
    if task.get("workspace"):
        parts.extend(["--workspace", q(task["workspace"])])
    if task.get("extra_flags"):
        parts.append(task["extra_flags"])

    return " ".join(parts)


def generate_script(i, total, task, cursor_bin, work_dir):
    """Генерирует .sh скрипт для одной задачи."""
    q = shlex.quote
    prompt_file = os.path.join(work_dir, f"prompt_{i}.txt")
    done_flag = os.path.join(work_dir, f"done_{i}")
    workspace = task.get("workspace") or os.getcwd()
    name = task["name"]
    cursor_cmd = build_cursor_cmd(task, cursor_bin)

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

    title_parts = [f"#{i}/{total}"]
    if task.get("model"):
        title_parts.append(task["model"])
    title = " ".join(title_parts)

    info_lines = [f"  Задача {i} из {total}: {name[:60]}"]
    if task.get("model"):
        info_lines.append(f"  Модель: {task['model']}")
    if task.get("mode"):
        info_lines.append(f"  Режим: {task['mode']}")
    if workspace:
        info_lines.append(f"  Workspace: {workspace}")
    if task.get("worktree"):
        base = task.get("worktree_base") or "HEAD"
        info_lines.append(f"  Worktree: yes (base: {base})")
    info_block = "\n".join(f"echo '{line}'" for line in info_lines)

    return f"""#!/bin/bash
printf '\\033]0;Agent {title}\\a'
echo '════════════════════════════════════════════════════════'
{info_block}
echo '════════════════════════════════════════════════════════'

PROMPT=$(cat {q(prompt_file)})
echo "  Промпт: $PROMPT"
echo '────────────────────────────────────────────────────────'

cd {q(workspace)}
{pre_run_block}
{cursor_cmd} "$PROMPT"
ECODE=$?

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


def main():
    if len(sys.argv) < 4:
        print(
            "Usage: _generate_tasks.py <work_dir> <tasks_file> <cursor_bin>",
            file=sys.stderr,
        )
        sys.exit(1)

    work_dir = sys.argv[1]
    tasks_file = sys.argv[2]
    cursor_bin = sys.argv[3]

    os.makedirs(work_dir, exist_ok=True)

    with open(tasks_file, "r") as f:
        data = json.load(f)

    if isinstance(data, list):
        raw_tasks = data
        user_defaults = {}
    elif isinstance(data, dict):
        raw_tasks = data.get("tasks", [])
        user_defaults = data.get("defaults", {})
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

    for i, raw in enumerate(raw_tasks, 1):
        task = parse_task(raw, defaults)

        with open(os.path.join(work_dir, f"label_{i}.txt"), "w") as lf:
            lf.write(task["name"])

        prompt_file = os.path.join(work_dir, f"prompt_{i}.txt")
        with open(prompt_file, "w") as pf:
            pf.write(task["prompt"])

        script = generate_script(i, total, task, cursor_bin, work_dir)
        script_path = os.path.join(work_dir, f"task_{i}.sh")
        with open(script_path, "w") as sf:
            sf.write(script)
        os.chmod(script_path, stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP)

    print(total)


if __name__ == "__main__":
    main()
