import os
import json
import subprocess

from openai import OpenAI
from shared.logger import log_event

DEEPSEEK_API_KEY = os.environ.get('DEEPSEEK_API_KEY', '')
client = OpenAI(api_key=DEEPSEEK_API_KEY, base_url="https://api.deepseek.com")

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Прочитать содержимое файла на сервере",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Полный путь к файлу"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Записать новый контент в файл (перезаписывает)",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"}
                },
                "required": ["path", "content"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": "Выполнить bash-команду на сервере",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string"}
                },
                "required": ["command"]
            }
        }
    }
]

ALLOWED_ACTIONS = ('read_file', 'write_file', 'run_command')

def _is_safe_path(path):
    """Проверяет, что путь внутри /opt/neurovizor."""
    import os
    base = '/opt/neurovizor'
    real = os.path.realpath(path)
    return real.startswith(base + os.sep)

def chat_with_tools(question, system_prompt, messages_history=None):
    messages = [{"role": "system", "content": system_prompt}]
    if messages_history:
        messages.extend(messages_history)
    messages.append({"role": "user", "content": question})

    try:
        response = client.chat.completions.create(
            model="deepseek-chat",
            messages=messages,
            tools=TOOLS,
            tool_choice="auto",
            temperature=0.3
        )
        
        msg = response.choices[0].message
        usage = response.usage
        
        if msg.tool_calls:
            # Возвращаем ВСЕ tool_calls (фронтенд выполнит по очереди)
            tools = []
            for tc in msg.tool_calls:
                try:
                    args = json.loads(tc.function.arguments)
                except json.JSONDecodeError:
                    log_event("DEEPSEEK_JSON_ERROR", raw=tc.function.arguments[:200])
                    return None, "Модель вернула невалидные аргументы. Попробуйте ещё раз.", messages, usage
                tools.append({
                    'id': tc.id,
                    'name': tc.function.name,
                    'args': args
                })
            return tools, None, messages, usage
        else:
            return None, msg.content, messages, usage
            
    except Exception as e:
        # Логируем детали, пользователю — общее сообщение
        log_event("DEEPSEEK_TOOL_ERROR", error=str(e), error_type=type(e).__name__)
        return None, "Ошибка сервиса AI. Попробуйте позже.", messages, None

import shlex
import re

ALLOWED_BINARIES = {
    'git', 'ls', 'cat', 'grep', 'find', 'python', 'python3',
    'pip', 'pytest', 'head', 'tail', 'wc', 'echo', 'pwd', 'diff',
    'cd', 'mkdir', 'touch', 'cp', 'mv', 'chmod', 'systemctl'
}

FORBIDDEN_PATTERNS = [
    r';', r'&&', r'\|\|', r'\$\(', r'`',
    r'\brm\b', r'\bmv\b', r'\bcp\b', r'\bcurl\b', r'\bwget\b',
    r'\bnc\b', r'\bbash\b', r'\bsh\b', r'\bsudo\b',
    r'\bchmod\b', r'\bchown\b', r'\bmkfs\b', r'\bdd\b',
    r'>\s*/', r'<\s*/'
]

def _split_shell(cmd: str) -> list:
    """Разбивает команду по &&, |, ; только вне кавычек (одинарных/двойных)."""
    parts = []
    cur = []
    quote = None
    i = 0
    n = len(cmd)
    while i < n:
        ch = cmd[i]
        if quote:
            cur.append(ch)
            if ch == '\\' and quote == '"' and i + 1 < n:
                cur.append(cmd[i + 1]); i += 2; continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch; cur.append(ch); i += 1; continue
        if ch == ';' or ch == '|':
            parts.append(''.join(cur)); cur = []; i += 1
            if ch == '|' and i < n and cmd[i] == '|':
                i += 1
            continue
        if ch == '&' and i + 1 < n and cmd[i + 1] == '&':
            parts.append(''.join(cur)); cur = []; i += 2; continue
        cur.append(ch); i += 1
    if cur:
        parts.append(''.join(cur))
    return [p.strip() for p in parts if p.strip()]

def _is_safe_command(cmd: str, build_mode: bool = False) -> tuple:
    """Проверяет команду на безопасность. Возвращает (ok, reason)."""
    if not cmd or len(cmd) > 2000:
        return False, "пустая или слишком длинная команда"
    
    # Запрещаем опасные паттерны (кроме && и |, их будем разбирать)
    if build_mode:
        FORBIDDEN = [r'\n', r'\r', r'\$\(', r'`', r'\brm\b', r'\bsudo\b',
                     r'\bmkfs\b', r'\bdd\b',
                     r'>\s*/(?!dev/null)', r'<\s*/(?!dev/null)']
    else:
        FORBIDDEN = [r'\n', r'\r', r'\$\(', r'`', r'\brm\b', r'\bmv\b', r'\bcp\b',
                     r'\bcurl\b', r'\bwget\b', r'\bnc\b', r'\bbash\b', r'\bsh\b',
                     r'\bsudo\b', r'\bchmod\b', r'\bchown\b', r'\bmkfs\b', r'\bdd\b',
                     r'>\s*/(?!dev/null)', r'<\s*/(?!dev/null)']
    for pat in FORBIDDEN:
        if re.search(pat, cmd):
            return False, f"запрещённая конструкция: {pat}"
    
    # Разбиваем по && и |
    parts = _split_shell(cmd)
    for part in parts:
        part = part.strip()
        if not part:
            continue
        try:
            tokens = shlex.split(part)
        except ValueError as e:
            return False, f"не удалось разобрать: {e}"
        if not tokens:
            continue
        binary = tokens[0]
        if not build_mode and binary not in ALLOWED_BINARIES:
            return False, f"бинарник {binary} не в whitelist"
        if binary == 'systemctl':
            allowed_sub = {'status', 'restart', 'start', 'stop'}
            if len(tokens) < 3 or tokens[1] not in allowed_sub or tokens[2] != 'neurovizor':
                return False, "systemctl: разрешён только status/restart/start/stop neurovizor"
            continue
        for arg in tokens[1:]:
            if arg.startswith('/') and not arg.startswith('/opt/neurovizor'):
                return False, f"путь вне проекта: {arg}"
    return True, ""

def execute_tool(action, args, build_mode: bool = False):
    import os
    try:
        if action == "read_file":
            path = args.get("path", "")
            if not _is_safe_path(path):
                return "Ошибка: доступ только к файлам проекта"
            if not os.path.isfile(path):
                return f"Ошибка: файл не найден: {path}"
            if os.path.getsize(path) > 1024 * 1024:  # 1 МБ
                return "Ошибка: файл слишком большой (> 1 МБ)"
            with open(path, 'r', encoding='utf-8', errors='replace') as f:
                return f.read()
        elif action == "write_file":
            path = args.get("path", "")
            if not _is_safe_path(path):
                return "Ошибка: доступ только к файлам проекта"
            # Создаём директорию, если её нет (пункт 17 аудита)
            dir_path = os.path.dirname(path)
            if dir_path:
                os.makedirs(dir_path, exist_ok=True)
            with open(path, 'w', encoding='utf-8') as f:
                f.write(args.get("content", ""))
            return "OK: файл записан"
        elif action == "run_command":
            cmd = args.get("command", "")
            ok, reason = _is_safe_command(cmd, build_mode=build_mode)
            if not ok:
                return f"Ошибка: команда отклонена ({reason})"
            result = subprocess.run(
                cmd, shell=True, capture_output=True, text=True,
                timeout=30, cwd='/opt/neurovizor',
                encoding='utf-8', errors='replace'
            )
            return f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        else:
            return f"Неизвестный инструмент: {action}"
    except subprocess.TimeoutExpired:
        return "Ошибка: команда не выполнилась за 30 секунд"
    except Exception as e:
        log_event("TOOL_EXEC_ERROR", action=action, error=str(e), error_type=type(e).__name__)
        return "Ошибка выполнения инструмента"