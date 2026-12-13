"""
Логирование событий в таблицу `events` Supabase.

Запись выполняется асинхронно через общий ThreadPoolExecutor, чтобы не
блокировать HTTP-ответ и не порождать по потоку на каждое событие.
Транспорт — keep-alive сессия из shared.supabase (supabase_post).
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from shared.supabase import supabase_post

# Пул на 4 воркера: события пишутся параллельно, но без лавины потоков.
_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix='log-event')

# Уровни, которые исторически передавались вторым позиционным аргументом.
_LEVELS = {'info', 'warning', 'error', 'debug', 'critical'}


def _write_event(event_type, site_id, user_id, event_data):
    """Синхронная запись одного события. Вызывается в пуле."""
    try:
        payload = {
            'site_id': site_id,
            'user_id': user_id,
            'event_type': event_type,
            'event_data': event_data,
            'created_at': datetime.now(timezone.utc).isoformat(),
        }
        resp = supabase_post('events', payload)
        if resp.status_code not in (200, 201, 204):
            print(
                f'[EVENT ERROR] {event_type} site_id={site_id} '
                f'status={resp.status_code} body={resp.text[:200]}',
                flush=True,
            )
    except Exception as e:
        print(
            f'[EVENT ERROR] {event_type} site_id={site_id} '
            f'{type(e).__name__}: {e}',
            flush=True,
        )


def log_event(event_type, site_id=None, user_id=None, data=None, **kwargs):
    """
    Записывает событие в таблицу events (в фоне, не блокирует ответ).

    Поддерживает устаревшую форму вызова log_event("error", "some_action", ...):
    если второй позиционный аргумент — строка-уровень (info/warning/error/...),
    она трактуется как уровень, а третий позиционный аргумент — как действие.
    """
    # --- Совместимость со старыми вызовами ---
    if isinstance(site_id, str) and site_id.lower() in _LEVELS:
        level = site_id.lower()
        action = user_id if isinstance(user_id, str) else None
        user_id = None
        site_id = None
        if action:
            kwargs.setdefault('action', action)
        kwargs.setdefault('level', level)

    if data is not None and not isinstance(data, dict):
        kwargs.setdefault('data_raw', data)
        data = None

    event_data = {**(data or {}), **kwargs}

    try:
        _executor.submit(_write_event, event_type, site_id, user_id, event_data)
    except Exception as e:
        # Пул закрыт/перегружен — не роняем вызывающий код.
        print(f'[EVENT SUBMIT ERROR] {event_type}: {e}', flush=True)
