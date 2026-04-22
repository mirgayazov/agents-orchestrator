# Cursor Agent Queue Runner — v2 (current)

Текущая версия оркестратора. Развитие v1 с добавлением автоматической перезаписи путей в промптах.

## Архитектура

```
v2-current/
├── run-agents.applescript   — основной скрипт-оркестратор (AppleScript)
├── _generate_tasks.py       — генератор скриптов + prompt path rewriting
├── _build_registry.py       — сборщик registry.json после завершения
├── resume-task.sh           — скрипт возобновления задачи
└── agent-tasks.json         — пример файла задач
```

## Что нового по сравнению с v1

### Prompt Path Rewriting
Новая функция `rewrite_prompt_paths()` автоматически заменяет абсолютные пути к workspace/git_root в тексте промпта на путь к worktree. Это решает проблему, когда агент «убегает» из worktree в основную папку репозитория, если в промпте явно указан абсолютный путь.

Пример: если промпт содержит `/Users/me/repo/src/file.js` и задача запускается в worktree `/Users/me/.cursor/worktrees/repo/pool-123-1`, то путь будет заменён на `/Users/me/.cursor/worktrees/repo/pool-123-1/src/file.js`.

При перезаписи оригинальный промпт сохраняется в `prompt_N.original.txt`, а метаданные задачи содержат поле `prompt_path_rewrites` с количеством замен.

### Остальное
- `run-agents.applescript` — идентичен v1
- `_build_registry.py` — идентичен v1
- `resume-task.sh` — идентичен v1

## Полный набор возможностей (наследие v0 + v1)

- **Параллельный запуск**: до N агентов одновременно
- **Headless**: без окон Terminal, вывод в лог-файлы
- **Worktree Pooling**: пул worktree на репозиторий с round-robin распределением
- **Slot-aware Scheduling**: задача запускается только если её worktree свободен
- **Registry + Resume**: возобновление задач через `resume-task.sh`
- **Auto-commit**: изменения агента коммитятся в ветку задачи
- **Prompt Path Rewriting**: абсолютные пути в промптах заменяются на пути worktree
- **JSON-конфиг**: гибкий формат с defaults, per-task override, модели, режимы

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
      "prompt": "Исправить файл /path/to/repo/src/bug.js"
    }
  ]
}
```

> Промпт выше содержит абсолютный путь `/path/to/repo/src/bug.js`.
> При запуске в worktree он будет автоматически заменён на `<worktree_path>/src/bug.js`.

## Эволюция версий

| Версия | Ключевое изменение |
|--------|-------------------|
| **v0** | Базовая FIFO-очередь, параллельный запуск агентов |
| **v1** | Worktree pooling, slot-aware scheduling, registry + resume |
| **v2** | Prompt path rewriting (автозамена абсолютных путей на worktree) |
