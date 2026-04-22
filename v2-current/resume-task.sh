#!/bin/bash
#
# Возобновление работы cursor agent для конкретной задачи из очереди.
#
# Использование:
#   ./resume-task.sh <registry.json> <task_number|list> [доп. флаги cursor agent]
#
# Примеры:
#   ./resume-task.sh /tmp/cursor-agent-queue-1743450000/registry.json list
#   ./resume-task.sh /tmp/cursor-agent-queue-1743450000/registry.json 7
#   ./resume-task.sh /tmp/cursor-agent-queue-1743450000/registry.json 7 --yolo
#   ./resume-task.sh /tmp/cursor-agent-queue-1743450000/registry.json 7 --print --yolo "доработай ещё вот это"
#
# Для pooled задач скрипт автоматически переключает ветку worktree
# на ветку задачи перед запуском resume.
#

set -euo pipefail

CURSOR_BIN="${CURSOR_BIN:-/Applications/Cursor.app/Contents/Resources/app/bin/cursor}"

if [ $# -lt 2 ]; then
    echo "Использование: $0 <registry.json> <task_number|list> [доп. флаги]"
    echo ""
    echo "Примеры:"
    echo "  $0 /tmp/cursor-agent-queue-*/registry.json list"
    echo "  $0 /tmp/cursor-agent-queue-*/registry.json 7"
    echo "  $0 /tmp/cursor-agent-queue-*/registry.json 7 --yolo"
    exit 1
fi

REGISTRY="$1"
ACTION="$2"
shift 2

if [ ! -f "$REGISTRY" ]; then
    echo "Файл не найден: $REGISTRY"
    exit 1
fi

# ── Режим list ────────────────────────────────────────────────────
if [ "$ACTION" = "list" ]; then
    python3 -c "
import json, sys
with open(sys.argv[1]) as f:
    reg = json.load(f)

print('════════════════════════════════════════════════════════')
print(f' Задачи из: {sys.argv[1]}')
print(f' Run ID: {reg[\"run_id\"]}')
print('════════════════════════════════════════════════════════')

for t in reg['tasks']:
    chat = '✓' if t.get('chat_id') else '✗'
    wt = '✓' if t.get('worktree_path') else '✗'
    status = t.get('status', '?')
    pool = t.get('pool_slot', '-')
    branch = t.get('task_branch', '-')
    name = t['name'][:50]
    print(f'  {t[\"task\"]:3d} | {status:7s} | chat:{chat} wt:{wt} | {pool:8s} | {branch:20s} | {name}')

print()

# Pool summary
pools = reg.get('worktree_pools', [])
if pools:
    print(f' Worktree пулы ({len(pools)}):')
    for p in pools:
        tasks = ', '.join(str(t) for t in p['tasks'])
        statuses = p.get('task_statuses', {})
        ok = sum(1 for s in statuses.values() if s == 'success')
        err = sum(1 for s in statuses.values() if s == 'error')
        print(f'   {p[\"slot_id\"]:10s} | {p[\"repo_name\"]:40s} | {len(p[\"tasks\"]):3d} задач (✓{ok} ✗{err})')
        print(f'              path: {p[\"worktree_path\"]}')
        print(f'              задачи: [{tasks}]')
    print()

print(f' Всего: {reg[\"total\"]} задач')
print('════════════════════════════════════════════════════════')
" "$REGISTRY"
    exit 0
fi

# ── Режим resume ──────────────────────────────────────────────────
TASK_NUM="$ACTION"

TASK_JSON=$(python3 -c "
import json, sys
with open(sys.argv[1]) as f:
    reg = json.load(f)
num = int(sys.argv[2])
for t in reg['tasks']:
    if t['task'] == num:
        json.dump(t, sys.stdout)
        sys.exit(0)
print('null')
" "$REGISTRY" "$TASK_NUM")

if [ "$TASK_JSON" = "null" ] || [ -z "$TASK_JSON" ]; then
    echo "Задача #$TASK_NUM не найдена в $REGISTRY"
    exit 1
fi

# Извлекаем поля задачи
CHAT_ID=$(echo "$TASK_JSON" | python3 -c "import json,sys; t=json.load(sys.stdin); print(t.get('chat_id',''))")
WORKTREE_PATH=$(echo "$TASK_JSON" | python3 -c "import json,sys; t=json.load(sys.stdin); print(t.get('worktree_path',''))")
TASK_NAME=$(echo "$TASK_JSON" | python3 -c "import json,sys; t=json.load(sys.stdin); print(t.get('name','')[:60])")
WORKSPACE=$(echo "$TASK_JSON" | python3 -c "import json,sys; t=json.load(sys.stdin); print(t.get('workspace',''))")
TASK_BRANCH=$(echo "$TASK_JSON" | python3 -c "import json,sys; t=json.load(sys.stdin); print(t.get('task_branch',''))")
POOL_SLOT=$(echo "$TASK_JSON" | python3 -c "import json,sys; t=json.load(sys.stdin); print(t.get('pool_slot',''))")

echo "════════════════════════════════════════════════════════"
echo "  Resume задачи #$TASK_NUM"
echo "  $TASK_NAME"
echo "────────────────────────────────────────────────────────"

# ── Для pooled задач: переключаем ветку в worktree ────────────────
if [ -n "$POOL_SLOT" ] && [ -n "$TASK_BRANCH" ] && [ -n "$WORKTREE_PATH" ] && [ -d "$WORKTREE_PATH" ]; then
    echo "  Pool:      $POOL_SLOT"
    echo "  Worktree:  $WORKTREE_PATH"
    echo "  Branch:    $TASK_BRANCH"

    CURRENT_BRANCH=$(git -C "$WORKTREE_PATH" branch --show-current 2>/dev/null || echo "detached")
    if [ "$CURRENT_BRANCH" != "$TASK_BRANCH" ]; then
        echo ""
        echo "  Переключение на ветку $TASK_BRANCH..."
        (
            cd "$WORKTREE_PATH"
            git stash --include-untracked 2>/dev/null || true
            git checkout "$TASK_BRANCH" 2>/dev/null || {
                echo "  ⚠ Ветка $TASK_BRANCH не найдена"
                exit 1
            }
        )
        echo "  ✓ Ветка переключена"
    else
        echo "  ✓ Уже на ветке $TASK_BRANCH"
    fi
fi

CMD_ARGS=("$CURSOR_BIN" "agent")

# Определяем workspace: worktree (если есть) или оригинальный
if [ -n "$WORKTREE_PATH" ] && [ -d "$WORKTREE_PATH" ]; then
    echo "  Worktree:  $WORKTREE_PATH"
    CMD_ARGS+=("--workspace" "$WORKTREE_PATH")
elif [ -n "$WORKSPACE" ]; then
    echo "  Workspace: $WORKSPACE"
    echo "  ⚠ Worktree не найден, используем оригинальный workspace"
    CMD_ARGS+=("--workspace" "$WORKSPACE")
fi

if [ -n "$CHAT_ID" ]; then
    echo "  Chat ID:   $CHAT_ID"
    CMD_ARGS+=("--resume" "$CHAT_ID")
else
    echo "  ⚠ Chat ID отсутствует, используем --resume (выбор из списка)"
    CMD_ARGS+=("--resume")
fi

# Добавляем пользовательские флаги
if [ $# -gt 0 ]; then
    CMD_ARGS+=("$@")
    echo "  Доп. флаги: $*"
fi

echo "════════════════════════════════════════════════════════"
echo ""
echo "  Запуск: ${CMD_ARGS[*]}"
echo ""

exec "${CMD_ARGS[@]}"
