#!/usr/bin/osascript
(*
	Cursor Agent Queue Runner (headless)
	
	Читает JSON-массив промптов из файла и запускает каждый
	как фоновый процесс через `cursor agent`.
	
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
set TASKS_FILE to "/Users/kamilmirgayazov/Projects/agents-orchestrator/v0/agent-tasks.json"
set CURSOR_BIN to "/Applications/Cursor.app/Contents/Resources/app/bin/cursor"

-- Путь к Python-генератору (рядом с этим скриптом)
set GENERATOR_PY to "/Users/kamilmirgayazov/Projects/agents-orchestrator/v0/_generate_tasks.py"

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
set totalTasks to (do shell script "/usr/bin/python3 " & quoted form of GENERATOR_PY & " " & quoted form of WORK_DIR & " " & quoted form of TASKS_FILE & " " & quoted form of CURSOR_BIN) as integer
my logTs("INIT  сгенерировано " & totalTasks & " задач в " & WORK_DIR)

if totalTasks = 0 then
	display dialog "Задачи не найдены в " & TASKS_FILE buttons {"OK"} default button "OK" with icon caution
	return
end if

-- Состояние очереди
set nextTask to 1
set activeIds to {}
set doneCount to 0
set pollCount to 0

log "══════════════════════════════════════"
log " Cursor Agent Queue (headless)"
log " Задач: " & totalTasks & " | Слотов: " & MAX_CONCURRENT
log " Логи:  " & WORK_DIR
log "══════════════════════════════════════"

display notification ("Очередь: " & totalTasks & " задач, " & MAX_CONCURRENT & " слотов" & return & WORK_DIR) with title "Cursor Agent Queue"

my logTs("START очередь запущена")

-- ══════════════════════════════════════════════════════════════════
-- ГЛАВНЫЙ ЦИКЛ
-- ══════════════════════════════════════════════════════════════════

repeat
	set pollCount to pollCount + 1
	
	-- ─── Фаза 1: проверить завершённые задачи ────────────────────
	set keepIds to {}
	set justFinished to {}
	
	repeat with i from 1 to count of activeIds
		set tid to item i of activeIds
		set doneFlag to WORK_DIR & "/done_" & tid
		set isDone to false
		
		try
			do shell script "test -f " & quoted form of doneFlag
			set isDone to true
		end try
		
		if isDone then
			set doneCount to doneCount + 1
			set taskLabel to do shell script "cat " & quoted form of (WORK_DIR & "/label_" & tid & ".txt")
			-- Попробовать прочитать размер лога
			set logSize to "?"
			try
				set logSize to do shell script "wc -c < " & quoted form of (WORK_DIR & "/log_" & tid & ".txt") & " | tr -d ' '"
			end try
			my logTs("DONE  задача " & tid & " завершена [" & doneCount & "/" & totalTasks & "] лог: " & logSize & " bytes — " & taskLabel)
			copy tid to end of justFinished
		else
			copy tid to end of keepIds
		end if
	end repeat
	
	set activeIds to keepIds
	
	-- ─── Фаза 2: запустить новые задачи в свободные слоты ────────
	repeat while (count of activeIds) < MAX_CONCURRENT and nextTask ≤ totalTasks
		set tid to nextTask
		set taskScript to WORK_DIR & "/task_" & tid & ".sh"
		set logFile to WORK_DIR & "/log_" & tid & ".txt"
		set taskLabel to do shell script "cat " & quoted form of (WORK_DIR & "/label_" & tid & ".txt")
		
		my logTs("LAUNCH задача " & tid & " запускается...")
		
		-- script -q создаёт PTY — cursor agent видит «настоящий» терминал и пишет вывод
		-- </dev/null &>/dev/null отрывает все fd от do shell script, иначе он блокируется
		do shell script "(script -q " & quoted form of logFile & " bash " & quoted form of taskScript & " </dev/null &>/dev/null &)"
		
		copy tid to end of activeIds
		set nextTask to nextTask + 1
		
		my logTs("LAUNCH задача " & tid & " запущена [слоты: " & (count of activeIds) & "/" & MAX_CONCURRENT & "] — " & taskLabel)
		my logTs("       лог: " & logFile)
		
		delay 1
	end repeat
	
	-- ─── Фаза 3: условие выхода ─────────────────────────────────
	if nextTask > totalTasks and (count of activeIds) = 0 then
		exit repeat
	end if
	
	-- ─── Фаза 4: статус-лог каждые 12 поллов (~60 сек) ──────────
	if pollCount mod 12 = 0 then
		set activeList to ""
		repeat with aid in activeIds
			if activeList is not "" then set activeList to activeList & ","
			set activeList to activeList & aid
		end repeat
		my logTs("POLL  #" & pollCount & " | активные: [" & activeList & "] | завершено: " & doneCount & "/" & totalTasks & " | очередь: " & ((totalTasks - nextTask + 1) as text) & " осталось")
	end if
	
	delay POLL_INTERVAL
end repeat

-- ══════════════════════════════════════════════════════════════════
-- ЗАВЕРШЕНИЕ
-- ══════════════════════════════════════════════════════════════════

my logTs("FINISH все " & totalTasks & " задач завершены!")
my logTs("FINISH логи: " & WORK_DIR)

log "══════════════════════════════════════"
log " Все " & totalTasks & " задач завершены!"
log " Логи: " & WORK_DIR
log "══════════════════════════════════════"

display notification ("Все " & totalTasks & " задач завершены!") with title "Cursor Agent Queue" sound name "Glass"
