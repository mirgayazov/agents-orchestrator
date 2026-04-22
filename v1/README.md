# Cursor Agent Queue Runner — v1

Вторая версия оркестратора. Добавлен worktree pooling, slot-aware scheduling, registry для resume задач.

## Архитектура

```
v1/
├── run-agents.applescript   — основной скрипт-оркестратор (AppleScript)
├── _generate_tasks.py       — генератор скриптов + worktree pool planner
├── _build_registry.py       — сборщик registry.json после завершения
├── resume-task.sh           — скрипт возобновления задачи
└── agent-tasks.json         — пример файла задач
```

## Что нового по сравнению с v0

### Worktree Pooling
Вместо создания отдельного worktree на каждую задачу, создаётся пул из N worktree на репозиторий (`max_worktrees_per_repo`). Задачи распределяются по пулу round-robin. В одном worktree одновременно работает только один агент.

### Slot-aware Scheduling
Главный цикл теперь проверяет не просто количество свободных слотов, а также занятость конкретного worktree-слота. Задача запускается только если:
- Общее количество активных < `MAX_CONCURRENT`
- Слот задачи (worktree) не занят другой задачей

### Registry + Resume
После завершения всех задач `_build_registry.py` собирает `registry.json` с полной информацией: chat_id, worktree_path, branch, статус. С помощью `resume-task.sh` можно возобновить любую задачу.

### Другие улучшения
- **Auto-commit**: изменения агента автоматически коммитятся в ветку задачи
- **Chat ID**: создаётся заранее через `cursor agent create-chat` для поддержки resume
- **Branch per task**: каждая задача в пуле получает свою ветку (`task-<run_id>-<N>`)
- **Worktree reset**: перед каждой задачей worktree ресетится на base branch

## Как работает

1. `run-agents.applescript` вызывает `_generate_tasks.py` с `run_id`
2. Генератор планирует worktree пулы и создаёт `_setup_worktrees.sh`, `_schedule.txt`
3. AppleScript выполняет `_setup_worktrees.sh` (git worktree add)
4. Читает `_schedule.txt` для slot-aware распределения задач
5. Polling-цикл запускает задачи с учётом занятости слотов
6. По завершении — `_build_registry.py` собирает registry

## Запуск

```bash
osascript run-agents.applescript
```

## Мониторинг

```bash
tail -f /tmp/cursor-agent-queue-*/log_*.txt
```

## Resume задачи

```bash
# Список всех задач
./resume-task.sh /tmp/cursor-agent-queue-<id>/registry.json list

# Возобновить задачу #7
./resume-task.sh /tmp/cursor-agent-queue-<id>/registry.json 7

# С дополнительными флагами
./resume-task.sh /tmp/cursor-agent-queue-<id>/registry.json 7 --yolo --print
```

## Формат agent-tasks.json

```json
{
  "max_worktrees_per_repo": 4,
  "defaults": {
    "workspace": null,
    "model": "claude-opus-4-7-thinking-high",
    "yolo": true,
    "trust": true,
    "print": true,
    "worktree": true,
    "worktree_base": "master"
  },
  "tasks": [
    {
      "workspace": "/path/to/repo",
      "prompt": "Исправить баг X"
    }
  ]
}
```

## Генерируемые файлы (runtime)

| Файл | Описание |
|------|----------|
| `_setup_worktrees.sh` | Скрипт создания worktree пулов |
| `_schedule.txt` | Маппинг задача → слот (по строкам) |
| `_tasks_meta.json` | Метаданные задач |
| `_pools_meta.json` | Метаданные worktree пулов |
| `task_N.sh` | Bash-скрипт запуска задачи N |
| `prompt_N.txt` | Промпт задачи N |
| `label_N.txt` | Метка задачи N |
| `log_N.txt` | Лог выполнения задачи N |
| `done_N` | Флаг завершения задачи N |
| `chatid_N.txt` | Chat ID для resume |
| `worktree_N.txt` | Путь к worktree задачи |
| `branch_N.txt` | Имя ветки задачи |
| `registry.json` | Итоговый реестр задач |
