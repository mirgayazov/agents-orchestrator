# Cursor Agent Queue Runner — v0

Первая версия оркестратора. Базовая очередь задач для параллельного запуска `cursor agent`.

## Архитектура

```
v0/
├── run-agents.applescript   — основной скрипт-оркестратор (AppleScript)
├── _generate_tasks.py       — генератор .sh скриптов для каждой задачи
└── agent-tasks.json         — пример файла задач
```

## Как работает

1. `run-agents.applescript` читает задачи из `agent-tasks.json`
2. Вызывает `_generate_tasks.py`, который генерирует:
   - `task_N.sh` — bash-скрипт запуска каждого агента
   - `prompt_N.txt` — текст промпта
   - `label_N.txt` — метка задачи
3. AppleScript запускает задачи параллельно (до `MAX_CONCURRENT` одновременно)
4. Polling-цикл каждые 5 сек проверяет `done_N` флаги завершения
5. Логи пишутся через `script -q` (PTY-эмуляция) в `/tmp/cursor-agent-queue-<id>/`

## Возможности

- **Параллельный запуск**: до 4 агентов одновременно (настраивается через `MAX_CONCURRENT`)
- **Headless**: без окон Terminal, весь вывод в лог-файлы
- **JSON-конфиг задач**: два формата — массив строк или объект с `defaults` + `tasks`
- **Настройки задач**: workspace, model, mode, yolo, trust, print, worktree, pre_run, extra_flags
- **macOS-уведомления**: при старте и завершении очереди

## Ограничения v0

- Простая очередь FIFO — задачи запускаются строго по порядку
- Нет worktree pooling (каждая задача с `worktree: true` создаёт отдельный worktree)
- Нет registry/resume — после завершения нельзя возобновить задачу
- Нет slot-aware scheduling — одинаковые worktree могут конфликтовать

## Запуск

```bash
osascript run-agents.applescript
```

## Мониторинг

```bash
tail -f /tmp/cursor-agent-queue-*/log_*.txt
```

## Формат agent-tasks.json

```json
{
  "defaults": {
    "workspace": "/path/to/repo",
    "model": "gpt-5.4-medium",
    "yolo": true,
    "trust": true,
    "print": true
  },
  "tasks": [
    {
      "prompt": "Сделай X",
      "model": "claude-opus-4-7-thinking-high"
    },
    "Простой промпт как строка"
  ]
}
```
