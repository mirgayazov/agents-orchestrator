#!/usr/bin/osascript
(*
	Cursor Agent Queue Runner (headless)
	
	Читает JSON-массив промптов из файла и запускает каждый
	как фоновый процесс через `cursor agent`.
	
	Поддерживает worktree pooling: вместо отдельного worktree на каждую
	задачу, создаётся пул из N worktree на репозиторий. Задачи распределяются
	по слотам; в одном worktree одновременно работает только один агент.
	
	Никаких окон Terminal — вывод пишется в лог-файлы.
	Логи: /tmp/cursor-agent-queue-<id>/log_N.txt
	
	Запуск:
	    osascript run-agents.applescript
	
	Мониторинг логов:
	    tail -f /tmp/cursor-agent-queue-*/log_*.txt
*)

use AppleScript version "2.4"
use scripting additions

-- ══════════════════════════════════════════════════════════════════
-- КОНФИГУРАЦИЯ
-- ══════════════════════════════════════════════════════════════════

set MAX_CONCURRENT to 4
set POLL_INTERVAL to 5
set TASKS_FILE to "/Users/kamilmirgayazov/Projects/agents-orchestrator/agent-tasks.json"
set CURSOR_BIN to "/Applications/Cursor.app/Contents/Resources/app/bin/cursor"

-- Путь к Python-скриптам (рядом с этим скриптом)
set GENERATOR_PY to "/Users/kamilmirgayazov/Projects/agents-orchestrator/_generate_tasks.py"
set REGISTRY_PY to "/Users/kamilmirgayazov/Projects/agents-orchestrator/_build_registry.py"

-- ══════════════════════════════════════════════════════════════════
-- ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ
-- ══════════════════════════════════════════════════════════════════

on ts()
	do shell script "date '+%H:%M:%S'"
end ts

on logTs(msg)
	set t to my ts()
	log "[" & t & "] " & msg
end logTs

-- ══════════════════════════════════════════════════════════════════
-- ИНИЦИАЛИЗАЦИЯ
-- ══════════════════════════════════════════════════════════════════

set RUN_ID to do shell script "date +%s"
set WORK_DIR to "/tmp/cursor-agent-queue-" & RUN_ID

my logTs("INIT  генерация скриптов...")
set totalTasks to (do shell script "/usr/bin/python3 " & quoted form of GENERATOR_PY & " " & quoted form of WORK_DIR & " " & quoted form of TASKS_FILE & " " & quoted form of CURSOR_BIN & " " & RUN_ID) as integer
my logTs("INIT  сгенерировано " & totalTasks & " задач в " & WORK_DIR)

if totalTasks = 0 then
	display dialog "Задачи не найдены в " & TASKS_FILE buttons {"OK"} default button "OK" with icon caution
	return
end if

-- ── Создаём worktree пулы (если есть) ────────────────────────────
set setupScript to WORK_DIR & "/_setup_worktrees.sh"
set hasSetup to false
try
	do shell script "test -f " & quoted form of setupScript
	set hasSetup to true
end try

if hasSetup then
	my logTs("INIT  создание worktree пулов...")
	try
		do shell script "bash " & quoted form of setupScript & " 2>&1"
		my logTs("INIT  worktree пулы готовы")
	on error errMsg
		my logTs("INIT  ⚠ Ошибка создания worktree: " & errMsg)
	end try
else
	my logTs("INIT  worktree пулы не используются")
end if

-- ── Читаем schedule (слоты для каждой задачи) ────────────────────
set scheduleSlots to paragraphs of (do shell script "cat " & quoted form of (WORK_DIR & "/_schedule.txt"))

-- ── Состояние очереди ────────────────────────────────────────────
set pendingIds to {}
repeat with i from 1 to totalTasks
	copy i to end of pendingIds
end repeat

set activeIds to {}
set activeSlots to {}
set doneCount to 0
set pollCount to 0

-- ── Лог запуска ──────────────────────────────────────────────────
log "══════════════════════════════════════"
log " Cursor Agent Queue (headless)"
log " Задач: " & totalTasks & " | Слотов: " & MAX_CONCURRENT
log " Логи:  " & WORK_DIR
log "══════════════════════════════════════"

display notification ("Очередь: " & totalTasks & " задач, " & MAX_CONCURRENT & " слотов" & return & WORK_DIR) with title "Cursor Agent Queue"

my logTs("START очередь запущена")

-- ══════════════════════════════════════════════════════════════════
-- ГЛАВНЫЙ ЦИКЛ (slot-aware scheduling)
-- ══════════════════════════════════════════════════════════════════

repeat
	set pollCount to pollCount + 1
	
	-- ─── Фаза 1: проверить завершённые задачи ────────────────────
	set keepIds to {}
	set keepSlots to {}
	
	repeat with i from 1 to count of activeIds
		set tid to item i of activeIds
		set tidSlot to item i of activeSlots
		set doneFlag to WORK_DIR & "/done_" & tid
		set isDone to false
		
		try
			do shell script "test -f " & quoted form of doneFlag
			set isDone to true
		end try
		
		if isDone then
			set doneCount to doneCount + 1
			set taskLabel to do shell script "cat " & quoted form of (WORK_DIR & "/label_" & tid & ".txt")
			set logSize to "?"
			try
				set logSize to do shell script "wc -c < " & quoted form of (WORK_DIR & "/log_" & tid & ".txt") & " | tr -d ' '"
			end try
			my logTs("DONE  задача " & tid & " [" & tidSlot & "] завершена [" & doneCount & "/" & totalTasks & "] лог: " & logSize & " bytes — " & taskLabel)
		else
			copy tid to end of keepIds
			copy tidSlot to end of keepSlots
		end if
	end repeat
	
	set activeIds to keepIds
	set activeSlots to keepSlots
	
	-- ─── Фаза 2: запустить задачи в свободные слоты ──────────────
	-- Задача запускается только если:
	--   (a) общее кол-во активных < MAX_CONCURRENT
	--   (b) слот задачи не занят другой активной задачей
	
	set launchedIds to {}
	
	repeat with pIdx from 1 to count of pendingIds
		if (count of activeIds) ≥ MAX_CONCURRENT then exit repeat
		
		set tid to item pIdx of pendingIds
		set tidSlot to item tid of scheduleSlots
		
		-- Проверяем: занят ли слот?
		set slotBusy to false
		repeat with s in activeSlots
			if (s as text) = (tidSlot as text) then
				set slotBusy to true
				exit repeat
			end if
		end repeat
		
		if not slotBusy then
			-- Запускаем задачу
			set taskScript to WORK_DIR & "/task_" & tid & ".sh"
			set logFile to WORK_DIR & "/log_" & tid & ".txt"
			set taskLabel to do shell script "cat " & quoted form of (WORK_DIR & "/label_" & tid & ".txt")
			
			my logTs("LAUNCH задача " & tid & " [" & tidSlot & "] запускается...")
			
			do shell script "(script -q " & quoted form of logFile & " bash " & quoted form of taskScript & " </dev/null &>/dev/null &)"
			
			copy tid to end of activeIds
			copy tidSlot to end of activeSlots
			copy tid to end of launchedIds
			
			my logTs("LAUNCH задача " & tid & " запущена [активных: " & (count of activeIds) & "/" & MAX_CONCURRENT & "] [" & tidSlot & "] — " & taskLabel)
			my logTs("       лог: " & logFile)
			
			delay 1
		end if
	end repeat
	
	-- Убираем запущенные задачи из pending
	if (count of launchedIds) > 0 then
		set newPending to {}
		repeat with pid in pendingIds
			set wasLaunched to false
			repeat with lid in launchedIds
				if (pid as integer) = (lid as integer) then
					set wasLaunched to true
					exit repeat
				end if
			end repeat
			if not wasLaunched then copy (pid as integer) to end of newPending
		end repeat
		set pendingIds to newPending
	end if
	
	-- ─── Фаза 3: условие выхода ─────────────────────────────────
	if (count of pendingIds) = 0 and (count of activeIds) = 0 then
		exit repeat
	end if
	
	-- ─── Фаза 4: статус-лог каждые 12 поллов (~60 сек) ──────────
	if pollCount mod 12 = 0 then
		set activeList to ""
		repeat with i from 1 to count of activeIds
			set aid to item i of activeIds
			set aSlot to item i of activeSlots
			if activeList is not "" then set activeList to activeList & ", "
			set activeList to activeList & aid & "(" & aSlot & ")"
		end repeat
		my logTs("POLL  #" & pollCount & " | активные: [" & activeList & "] | завершено: " & doneCount & "/" & totalTasks & " | ожидание: " & (count of pendingIds))
	end if
	
	delay POLL_INTERVAL
end repeat

-- ══════════════════════════════════════════════════════════════════
-- ЗАВЕРШЕНИЕ
-- ══════════════════════════════════════════════════════════════════

my logTs("FINISH все " & totalTasks & " задач завершены!")
my logTs("FINISH логи: " & WORK_DIR)

-- Собираем registry.json для resume
set registryPath to ""
try
	set registryPath to do shell script "/usr/bin/python3 " & quoted form of REGISTRY_PY & " " & quoted form of WORK_DIR
	my logTs("FINISH registry: " & registryPath)
on error errMsg
	my logTs("FINISH ⚠ Ошибка сборки registry: " & errMsg)
end try

log "══════════════════════════════════════"
log " Все " & totalTasks & " задач завершены!"
log " Логи:     " & WORK_DIR
if registryPath is not "" then
	log " Registry: " & registryPath
	log ""
	log " Resume задачи:"
	log "   ./resume-task.sh " & registryPath & " <номер>"
	log " Список задач:"
	log "   ./resume-task.sh " & registryPath & " list"
end if
log "══════════════════════════════════════"

display notification ("Все " & totalTasks & " задач завершены!" & return & "Resume: resume-task.sh " & WORK_DIR & "/registry.json list") with title "Cursor Agent Queue" sound name "Glass"
