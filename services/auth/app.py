from flask import Blueprint, render_template, request, redirect, url_for, flash, session, jsonify
import os
import bcrypt
import json as json_module
from datetime import datetime, timedelta
from shared.utils import parse_site, detect_site_type
from shared.logger import log_event
from shared.supabase import get_supabase

auth_bp = Blueprint('auth', __name__)

def safe_supabase():
    """Возвращает клиент Supabase."""
    return get_supabase()

def login_required(f):
    """Декоратор: требует авторизацию для доступа к маршруту."""
    from functools import wraps
    @wraps(f)
    def decorated(*args, **kwargs):
        if 'user_id' not in session:
            flash('Войдите в систему', 'error')
            return redirect(url_for('auth.login'))
        return f(*args, **kwargs)
    return decorated

@auth_bp.route('/register', methods=['GET', 'POST'])
def register():
    """Регистрация нового пользователя."""
    if request.method == 'POST':
        email = request.form.get('email', '').strip()
        password = request.form.get('password', '').strip()
        password2 = request.form.get('password2', '').strip()

        if not email or not password:
            flash('Заполните все поля', 'error')
            return render_template('pages/register.html')
        if password != password2:
            flash('Пароли не совпадают', 'error')
            return render_template('pages/register.html')

        existing = safe_supabase().table('users').select('id').eq('email', email).execute()
        if existing.data:
            flash('Пользователь с таким email уже существует', 'error')
            return render_template('pages/register.html')

        password_hash = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
        safe_supabase().table('users').insert({
            'email': email,
            'password_hash': password_hash,
            'tariff': 'trial',
            'trial_ends_at': (datetime.utcnow() + timedelta(days=7)).isoformat(),
            'subscription_active': False
        }).execute()

        # Сохраняем выбранный тариф
        selected_tariff = request.args.get('tariff', 'trial')
        session['selected_tariff'] = selected_tariff
        log_event('user_registered')
        flash('Регистрация успешна!', 'success')
        return redirect(url_for('auth.login'))

    return render_template('pages/register.html')

@auth_bp.route('/login', methods=['GET', 'POST'])
def login():
    """Вход в систему."""
    if request.method == 'POST':
        email = request.form.get('email', '').strip()
        password = request.form.get('password', '').strip()

        if not email or not password:
            flash('Заполните все поля', 'error')
            return render_template('pages/login.html')

        user = safe_supabase().table('users').select('*').eq('email', email).execute()
        if not user.data:
            flash('Неверный email или пароль', 'error')
            return render_template('pages/login.html')

        user_data = user.data[0]
        if not bcrypt.checkpw(password.encode(), user_data['password_hash'].encode()):
            flash('Неверный email или пароль', 'error')
            return render_template('pages/login.html')

        session['user_id'] = user_data['id']
        session['user_email'] = user_data['email']
        session['tariff'] = user_data['tariff']
        # log_event('user_login', user_id=user_data['id'])
        flash('Добро пожаловать!', 'success')
        return redirect(url_for('auth.dashboard'))

    return render_template('pages/login.html')

@auth_bp.route('/logout')
def logout():
    """Выход из системы."""
    session.clear()
    flash('Вы вышли из системы', 'success')
    return redirect(url_for('index'))

@auth_bp.route('/dashboard')
@login_required
def dashboard():
    """Дашборд — список сайтов пользователя."""
    sites = safe_supabase().table('sites').select('*').eq('user_id', session['user_id']).execute()
    total_faq = 0
    for site in sites.data:
        faq_count = site.get('faq_count', 0) or 0
        site['faq_count'] = faq_count
        total_faq += faq_count
    return render_template('pages/dashboard.html', 
                          sites=sites.data, 
                          total_faq=total_faq,
                          tariff=session.get('tariff', 'trial'))


@auth_bp.route('/dashboard/ai-chat')
@login_required
def ai_chat_page():
    """Страница AI-чата."""
    return render_template('pages/ai_chat.html', user=session.get('user_email'))

@auth_bp.route('/dashboard/api/project-files')
@login_required
def project_files_api():
    """Возвращает дерево файлов проекта (только безопасные расширения)."""
    import os
    base = '/opt/neurovizor'
    allowed_ext = ('.py', '.html', '.txt', '.json', '.cfg', '.ini', '.md',
                   '.js', '.css', '.svg', '.png', '.jpg', '.jpeg', '.gif', '.ico',
                   '.woff', '.woff2', '.ttf', '.map', '.yml', '.yaml', '.toml',
                   '.sh', '.sql')
    
    def scan(dir_path, rel_path=''):
        result = []
        try:
            for item in sorted(os.listdir(dir_path)):
                if item.startswith('.') or item in ('venv', '__pycache__', 'models', '.git'):
                    continue
                full = os.path.join(dir_path, item)
                rel = os.path.join(rel_path, item) if rel_path else item
                if os.path.isdir(full):
                    children = scan(full, rel)
                    if children:
                        result.append({'name': item, 'path': rel, 'type': 'dir', 'children': children})
                elif item.endswith(allowed_ext):
                    result.append({'name': item, 'path': rel, 'type': 'file'})
        except PermissionError:
            pass
        return result
    
    return jsonify({'tree': scan(base)})


@auth_bp.route('/dashboard/api/read-file')
@login_required
def read_file_api():
    """Возвращает содержимое файла (с защитой от path traversal)."""
    import os
    path = request.args.get('path', '').strip()
    if not path:
        return jsonify({'error': 'path обязателен'}), 400
    
    base = os.path.abspath('/opt/neurovizor')
    full = os.path.abspath(os.path.join(base, path))
    
    if not full.startswith(base + os.sep):
        return jsonify({'error': 'Доступ запрещён'}), 403
    
    if not os.path.isfile(full):
        return jsonify({'error': 'Файл не найден'}), 404
    
    try:
        with open(full, 'r', encoding='utf-8') as f:
            content = f.read()
        return jsonify({'content': content, 'path': path})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@auth_bp.route('/dashboard/api/conversation/<conversation_id>', methods=['GET'])
@login_required
def get_conversation(conversation_id):
    """Возвращает историю сообщений диалога (только своих)."""
    from shared.supabase import supabase_get
    user_id = session.get('user_id')
    owner = supabase_get('conversations', params={
        'id': f'eq.{conversation_id}',
        'user_id': f'eq.{user_id}',
        'select': 'id,build_mode,system_prompt,task_context',
        'limit': '1'
    })
    if owner.status_code != 200 or not owner.json():
        return jsonify({'error': 'Диалог не найден'}), 404
    owner_data = owner.json()[0]
    build_mode = bool(owner_data.get('build_mode'))
    system_prompt = owner_data.get('system_prompt') or ''
    task_context = owner_data.get('task_context') or ''
    resp = supabase_get('messages', params={
        'conversation_id': f'eq.{conversation_id}',
        'select': 'role,content',
        'order': 'created_at.asc'
    })
    if resp.status_code == 200:
        return jsonify({'messages': resp.json(), 'build_mode': build_mode,
                        'system_prompt': system_prompt, 'task_context': task_context})
    return jsonify({'error': 'Не удалось загрузить историю'}), 500

@auth_bp.route('/dashboard/api/ai-chat', methods=['POST'])
@login_required
def ai_chat_api():
    data = request.get_json() or {}
    question = data.get('question', '').strip()
    conversation_id = data.get('conversation_id')
    confirm_action = data.get('confirm_action')
    user_id = session.get('user_id')
    
    # Проверка авторизации
    if not user_id:
        return jsonify({'error': 'Требуется авторизация'}), 401
    
    from shared.deepseek_agent import chat_with_tools, execute_tool, ALLOWED_ACTIONS
    from shared.supabase import supabase_get, supabase_post
    
    # --- ОБРАБОТКА ПОДТВЕРЖДЕНИЯ ДЕЙСТВИЯ ---
    if confirm_action:
        action = confirm_action.get('action')
        args = confirm_action.get('args', {})
        conv_id_from_confirm = confirm_action.get('conversation_id')
        
        # 1. Whitelist действий
        if action not in ALLOWED_ACTIONS:
            return jsonify({'error': f'Действие {action} запрещено'}), 403
        
        # 2. Проверка ownership conversation (пункт 10 аудита)
        if conv_id_from_confirm:
            owner_resp = supabase_get('conversations', params={
                'id': f'eq.{conv_id_from_confirm}',
                'user_id': f'eq.{user_id}',
                'select': 'id',
                'limit': '1'
            })
            if owner_resp.status_code != 200 or not owner_resp.json():
                return jsonify({'error': 'Диалог не найден'}), 404
            conversation_id = conv_id_from_confirm
        
        # 3. Выполняем инструмент с обработкой ошибок
        try:
            conv_bm = supabase_get('conversations', params={
                'id': f'eq.{conversation_id}',
                'select': 'build_mode',
                'limit': '1'
            })
            build_mode = bool(conv_bm.json()[0].get('build_mode')) if conv_bm.status_code == 200 and conv_bm.json() else False
            result = execute_tool(action, args, build_mode=build_mode)
        except Exception as e:
            return jsonify({"error": f"Ошибка выполнения: {str(e)}"}), 500
        
        # 3.1. Сохраняем в историю факт вызова и результат (чтобы модель помнила)
        if conversation_id:
            supabase_post("messages", {
                "conversation_id": conversation_id,
                "role": "assistant",
                "content": f"Выполняю {action} с аргументами: {json_module.dumps(args, ensure_ascii=False)}"
            })
            supabase_post("messages", {
                "conversation_id": conversation_id,
                "role": "assistant",
                "content": f"Результат {action}:\n{result}"
            })
        
        # 4. Возвращаем результат
        return jsonify({
            "answer": f"✅ Выполнено: {action}\n\nРезультат:\n```\n{result}\n```",
            "action": None,
            "conversation_id": conversation_id
        })
    
    # --- ОБЫЧНЫЙ ЗАПРОС ---
    if not question:
        return jsonify({'error': 'Пустой вопрос'}), 400
    
    # 1. Создаём conversation, если его нет (с возвратом id из POST)
    if not conversation_id:
        conv_resp = supabase_post('conversations', {
            'site_id': 'ai-chat',
            'user_id': user_id,
            'title': question[:50],
            'system_prompt': data.get('system_prompt', ''),
            'task_context': data.get('task_context', '')
        }, prefer='return=representation')
        
        try:
            payload = conv_resp.json()
            if not isinstance(payload, list) or not payload:
                raise ValueError('empty payload')
            conversation_id = payload[0]['id']
        except Exception:
            return jsonify({'error': 'Не удалось создать диалог'}), 500
    
    # 1.1. Читаем system_prompt/task_context из БД (аудит #11: не из клиента)
    conv_resp = supabase_get('conversations', params={
        'id': f'eq.{conversation_id}',
        'select': 'system_prompt,task_context',
        'limit': '1'
    })
    conv_data = conv_resp.json()[0] if conv_resp.status_code == 200 and conv_resp.json() else {}
    system_prompt = conv_data.get('system_prompt') or ''
    task_context = conv_data.get('task_context') or ''
    if task_context:
        system_prompt = system_prompt + '\n\nЗадача сейчас:\n' + task_context

    # 2. Загружаем историю из БД
    msgs_resp = supabase_get('messages', params={
        'conversation_id': f'eq.{conversation_id}',
        'select': 'role,content',
        'order': 'created_at.asc'
    })
    history_raw = msgs_resp.json() if msgs_resp.status_code == 200 else []
    # Фильтруем «мусор» из истории: [Tool Call] + текстовые «Запрашиваю выполнение...» / «Выполняю...» / и т.д.
    # (модель видит этот паттерн в истории и копирует его — перестаёт вызывать инструмент)
    _JUNK_PREFIXES = (
        '[Tool Call]',
        'Запрашиваю выполнение',
        'Запрашиваю:',
        'Выполняю run_command',
        'Выполняю:',
        'Выполняю с ',
        'Отправляю:',
        'Отправляю ',
        'Отдаю:',
        'Предлагаю выполнить',
        'Предлагаю действие',
        'Результат run_command:',
        'DSML',
    )
    history = [m for m in history_raw if not str(m.get('content', '')).startswith(_JUNK_PREFIXES)]
    
    # 3. Сохраняем сообщение пользователя
    supabase_post('messages', {
        'conversation_id': conversation_id,
        'role': 'user',
        'content': question
    })
    
    # 4. Вызываем DeepSeek
    tools, answer, _, usage = chat_with_tools(question, system_prompt, history)

    # Retry: если модель «свалилась» в текст (DSML / текстовый tool_call) — переотправить
    if not tools and answer and any(k in answer for k in ('run_command(', 'read_file(', 'write_file(', 'DSML')):
        retry_prompt = system_prompt + "\n\nВАЖНО: ты написал вызов инструмента ТЕКСТОМ. Вызови инструмент через tool_calls (структурированно), а не текстом."
        tools, answer, _, usage = chat_with_tools(question, retry_prompt, history)

    if tools:
        # Сохраняем ВСЕ tool_calls в БД осмысленным текстом (чтобы модель помнила)
        tools_desc = "; ".join([f'{t["name"]}({json_module.dumps(t["args"], ensure_ascii=False)})' for t in tools])
        supabase_post("messages", {
            "conversation_id": conversation_id,
            "role": "assistant",
            "content": f"Запрашиваю выполнение: {tools_desc}"
        })
        return jsonify({
            'answer': None,
            'tools': tools,
            'needs_confirm': True,
            'conversation_id': conversation_id
        })
    
    # 5. Сохраняем ответ ассистента (только если это не DSML-текст — иначе модель скопирует паттерн)
    _is_dsml = any(k in (answer or '') for k in ('run_command(', 'read_file(', 'write_file(', 'DSML'))
    if not _is_dsml:
        supabase_post('messages', {
            'conversation_id': conversation_id,
            'role': 'assistant',
            'content': answer,
            'tokens_in': usage.prompt_tokens if usage else 0,
            'tokens_out': usage.completion_tokens if usage else 0,
            'cache_hit': getattr(usage, 'prompt_cache_hit_tokens', 0) or 0,
            'cache_miss': getattr(usage, 'prompt_cache_miss_tokens', 0) or 0,
            'model': 'deepseek-chat'
        })
    
    # 6. Обновляем token_usage (с корректной датой)
    if usage:
        from datetime import datetime
        supabase_post('token_usage', {
            'user_id': user_id,
            'site_id': 'ai-chat',
            'day': datetime.utcnow().date().isoformat(),
            'tokens_in': usage.prompt_tokens,
            'tokens_out': usage.completion_tokens,
            'requests': 1
        })
    
    return jsonify({
        'answer': answer,
        'conversation_id': conversation_id,
        'cache_hit': getattr(usage, 'prompt_cache_hit_tokens', 0) or 0,
        'cache_miss': getattr(usage, 'prompt_cache_miss_tokens', 0) or 0,
        'total_tokens': getattr(usage, 'total_tokens', 0) or 0
    })

@auth_bp.route('/dashboard/sites/new', methods=['GET', 'POST'])
@login_required
def add_site():
    """Добавление нового сайта: парсинг, индексация, FAQ, нейро-карточка."""
    if request.method == 'POST':
        url = request.form.get('url', '').strip()
        if not url:
            flash('Введите URL сайта', 'error')
            return render_template('pages/add_site.html')
        if not url.startswith('http'):
            url = 'https://' + url

        result = parse_site(url)
        if not result['success']:
            flash(result.get('message', 'Ошибка анализа сайта'), 'error')
            return render_template('pages/add_site.html')

        # Сохраняем сайт
        site_result = safe_supabase().table('sites').insert({
            'user_id': session['user_id'],
            'url': url,
            'domain': result['domain'],
            'title': result['title'],
            'text_content': '',  # текст сохраним в чанках
            'faq': '[]',
            'site_type': detect_site_type(result['text']),
            'contacts': '{"phones": [], "emails": []}',
            'neuro_card_url': '',
            'neuro_card_active': False,
            'tariff': request.form.get('tariff', 'trial')
        }).execute()
        
        site_id = site_result.data[0]['id']

        # === ЗАПУСКАЕМ КОНВЕЙЕР В ФОНЕ ===
        from threading import Thread
        
        def run_pipeline(url, site_id, result, user_id):
            import json as json_module
            from services.crawler.app import index_site
            from services.ai.app import generate_faq
            from services.neurocard.app import generate_neuro_card_static
            
            faq = []
            card_url = ''
            
            try:
                import threading
                thread = threading.Thread(target=index_site, args=(site_id, url, user_id), daemon=True)
                thread.start()
            except Exception as e:
                log_event('pipeline_indexing_error', site_id=site_id, user_id=user_id, error=str(e))
            
            try:
                faq = generate_faq(result['title'], result['text'], result['phones'], result['emails'])
            except Exception as e:
                log_event('pipeline_faq_error', site_id=site_id, user_id=user_id, error=str(e))
            
            try:
                filename = generate_neuro_card_static(
                    result['domain'], result['title'], result['text'],
                    result['phones'], result['emails'], faq, site_id
                )
                card_url = f'/neuro/{filename}'
            except Exception as e:
                log_event('pipeline_card_error', site_id=site_id, user_id=user_id, error=str(e))
            
            try:
                safe_supabase().table('sites').update({
                    'faq': json_module.dumps(faq, ensure_ascii=False),
                    'faq_count': len(faq),
                    'neuro_card_url': card_url,
                    'neuro_card_active': bool(faq and card_url)
                }).eq('id', site_id).execute()
                log_event('pipeline_completed', site_id=site_id, user_id=user_id)
            except Exception as e:
                log_event('pipeline_update_error', site_id=site_id, user_id=user_id, error=str(e))
        
        Thread(target=run_pipeline, args=(url, site_id, result, session['user_id']), daemon=True).start()

        log_event('site_added', site_id=site_id, user_id=session['user_id'])
        flash('Сайт добавлен! Индексация займёт 1-2 минуты.', 'success')
        return redirect(url_for('auth.dashboard'))

    return render_template('pages/add_site.html')

@auth_bp.route('/dashboard/sites/<site_id>')
@login_required
def site_card(site_id):
    """Карточка сайта: FAQ, код виджета, нейро-карточка."""
    site = safe_supabase().table('sites').select('*').eq('id', site_id).eq('user_id', session['user_id']).execute()
    if not site.data:
        flash('Сайт не найден', 'error')
        return redirect(url_for('auth.dashboard'))

    site_data = site.data[0]
    # Парсим faq один раз
    faq_raw = site_data.get('faq', '[]')
    if isinstance(faq_raw, str):
        try:
            site_data['faq_list'] = json_module.loads(faq_raw)
        except:
            site_data['faq_list'] = []
    else:
        site_data['faq_list'] = faq_raw if faq_raw else []
    site_data['faq_count'] = len(site_data['faq_list'])
    # Контакты
    contacts_raw = site_data.get('contacts', '{}')
    if isinstance(contacts_raw, str):
        try:
            site_data['contacts'] = json_module.loads(contacts_raw)
        except:
            site_data['contacts'] = {}
    return render_template('pages/site_card.html', site=site_data)


@auth_bp.route('/dashboard/sites/<site_id>/delete', methods=['POST'])
@login_required
def delete_site(site_id):
    site = safe_supabase().table('sites').select('*').eq('id', site_id).eq('user_id', session['user_id']).execute()
    if not site.data:
        flash('Сайт не найден', 'error')
        return redirect(url_for('auth.dashboard'))
    
    safe_supabase().table('sites').delete().eq('id', site_id).execute()
    safe_supabase().table('knowledge_chunks').delete().eq('site_id', site_id).execute()
    safe_supabase().table('extracted_entities').delete().eq('site_id', site_id).execute()
    log_event('site_deleted', site_id=site_id, user_id=session['user_id'])
    flash('Сайт удалён', 'success')
    return redirect(url_for('auth.dashboard'))


@auth_bp.route('/dashboard/api/analytics')
@login_required
def api_analytics():
    """API: просмотры за 7 дней."""
    from datetime import datetime as dt, timedelta
    from collections import Counter
    
    since = (dt.utcnow() - timedelta(days=7)).isoformat()
    
    # Получаем просмотры для сайтов пользователя
    user_sites = safe_supabase().table('sites').select('id').eq('user_id', session['user_id']).execute()
    site_ids = [s['id'] for s in (user_sites.data or [])]
    
    if not site_ids:
        return jsonify({'labels': [], 'values': []})
    
    events = safe_supabase().table('analytics').select('created_at').in_('site_id', site_ids).eq('event_type', 'pageview').gte('created_at', since).limit(1000).execute()
    
    # Группируем по дням
    by_day = Counter()
    for e in (events.data or []):
        day = e['created_at'][:10] if e.get('created_at') else None
        if day:
            by_day[day] += 1
    
    # Заполняем все 7 дней
    labels = []
    values = []
    for i in range(6, -1, -1):
        day = (dt.utcnow() - timedelta(days=i)).strftime('%Y-%m-%d')
        labels.append(day)
        values.append(by_day.get(day, 0))
    
    return jsonify({'labels': labels, 'values': values})

@auth_bp.route('/dashboard/api/queries')
@login_required
def api_queries():
    """API: поисковые запросы."""
    supabase = get_supabase()
    user_sites = supabase.table('sites').select('id').eq('user_id', session['user_id']).execute()
    site_ids = [s['id'] for s in (user_sites.data or [])]
    
    if not site_ids:
        return jsonify({'queries': []})
    
    events = supabase.table('analytics').select('ip').in_('site_id', site_ids).eq('event_type', 'search_query').order('created_at', desc=True).limit(10).execute()
    
    queries = [e['ip'] for e in (events.data or []) if e.get('ip')]
    return jsonify({'queries': queries})

@auth_bp.route('/dashboard/settings', methods=['GET', 'POST'])
@login_required
def settings():
    """Настройки профиля: ключи Яндекса, тариф."""
    if request.method == 'POST':
        api_key = request.form.get('yandex_api_key', '').strip()
        folder_id = request.form.get('yandex_folder_id', '').strip()
        safe_supabase().table('users').update({
            'yandex_api_key_encrypted': api_key,
            'yandex_folder_id_encrypted': folder_id
        }).eq('id', session['user_id']).execute()
        flash('Настройки сохранены', 'success')
        return redirect(url_for('auth.dashboard'))

    user = safe_supabase().table('users').select('*').eq('id', session['user_id']).execute()
    return render_template('pages/settings.html', user=user.data[0] if user.data else {})

@auth_bp.route('/dashboard/api/save-progress', methods=['POST'])
def save_progress():
    import subprocess, datetime
    from shared.supabase import supabase_get
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'ok': False, 'error': 'Требуется авторизация'}), 401
    project = '/opt/neurovizor'
    data = request.get_json() or {}
    conversation_id = data.get('conversation_id')
    try:
        # 1. git add -A
        r1 = subprocess.run(['git', 'add', '-A'], cwd=project,
                            capture_output=True, text=True, timeout=30)
        if r1.returncode != 0:
            return jsonify({'ok': False, 'error': 'git add: ' + r1.stderr.strip()}), 500
        # 2. Собираем исчерпывающее сообщение (автоматически)
        ts = datetime.datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')
        lines = [f'progress: {ts}']
        # 2.1. Файлы с типом (M/A/D) + stat (+/-)
        ns = subprocess.run(['git', 'diff', '--cached', '--name-status'], cwd=project,
                            capture_output=True, text=True, timeout=10)
        st = subprocess.run(['git', 'diff', '--cached', '--stat'], cwd=project,
                            capture_output=True, text=True, timeout=10)
        name_status = (ns.stdout or '').strip().splitlines()
        stat_lines = (st.stdout or '').strip().splitlines()
        file_count = len(name_status)
        if name_status:
            lines.append('')
            lines.append(f'Files ({file_count}):')
            for row in name_status:
                parts = row.split('\t', 1)
                if len(parts) == 2:
                    lines.append(f'  {parts[0]} {parts[1]}')
        if stat_lines:
            lines.append('')
            lines.append('Stat:')
            for row in stat_lines[:-1]:  # последняя строка — итог "N files changed"
                lines.append('  ' + row.strip())
        # 2.2. Контекст (task_context из чата, если передан conversation_id)
        if conversation_id:
            try:
                conv = supabase_get('conversations', params={
                    'id': f'eq.{conversation_id}',
                    'user_id': f'eq.{user_id}',
                    'select': 'title,task_context',
                    'limit': '1'
                })
                if conv.status_code == 200 and conv.json():
                    c = conv.json()[0]
                    ctx_title = (c.get('title') or '').strip()
                    ctx_task = (c.get('task_context') or '').strip()
                    if ctx_title or ctx_task:
                        lines.append('')
                        lines.append(f'Context: conversation {conversation_id}')
                        if ctx_title:
                            lines.append(f'  title: {ctx_title[:80]}')
                        if ctx_task:
                            lines.append(f'  task: {ctx_task[:200]}')
            except Exception:
                pass
        # 2.3. Ветка + ahead origin
        br = subprocess.run(['git', 'rev-parse', '--abbrev-ref', 'HEAD'], cwd=project,
                            capture_output=True, text=True, timeout=10)
        branch = (br.stdout or '').strip() or 'unknown'
        ahead = ''
        try:
            ah = subprocess.run(['git', 'rev-list', '--count', f'origin/{branch}..HEAD'],
                                cwd=project, capture_output=True, text=True, timeout=10)
            if ah.returncode == 0:
                ahead_n = int((ah.stdout or '0').strip() or 0)
                if ahead_n > 0:
                    ahead = f' (ahead of origin/{branch} by {ahead_n} commits — not pushed)'
        except Exception:
            pass
        lines.append('')
        lines.append(f'Branch: {branch}{ahead}')
        msg = '\n'.join(lines)
        # 3. git commit
        r2 = subprocess.run(['git', 'commit', '-m', msg], cwd=project,
                            capture_output=True, text=True, timeout=30)
        if r2.returncode != 0:
            combined = (r2.stdout or '') + (r2.stderr or '')
            if 'nothing to commit' in combined or 'nothing added' in combined:
                return jsonify({'ok': True, 'commit': 'no-changes', 'files': 0, 'message': ''})
            return jsonify({'ok': False, 'error': 'git commit: ' + r2.stderr.strip()}), 500
        # 4. Hash + возврат
        r3 = subprocess.run(['git', 'rev-parse', '--short', 'HEAD'], cwd=project,
                            capture_output=True, text=True, timeout=10)
        commit_hash = (r3.stdout or '').strip() or 'unknown'
        return jsonify({'ok': True, 'commit': commit_hash, 'files': file_count, 'message': msg})
    except subprocess.TimeoutExpired:
        return jsonify({'ok': False, 'error': 'git timeout'}), 500
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500

@auth_bp.route('/dashboard/api/health', methods=['POST'])
def api_health():
    import subprocess
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'ok': False, 'error': 'Требуется авторизация'}), 401
    try:
        r = subprocess.run(['curl', '-s', '-m', '10', 'http://127.0.0.1:8000/health'],
                           capture_output=True, text=True, timeout=15)
        status = (r.stdout or '').strip() or 'unknown'
        r2 = subprocess.run(['git', 'rev-parse', '--short', 'HEAD'],
                            cwd='/opt/neurovizor', capture_output=True, text=True, timeout=10)
        commit = (r2.stdout or '').strip() or 'unknown'
        return jsonify({'ok': True, 'status': status, 'commit': commit})
    except subprocess.TimeoutExpired:
        return jsonify({'ok': False, 'error': 'timeout'}), 500
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@auth_bp.route('/dashboard/api/conversations', methods=['GET'])
@login_required
def list_conversations():
    from shared.supabase import supabase_get
    user_id = session.get('user_id')
    resp = supabase_get('conversations', params={
        'user_id': f'eq.{user_id}',
        'select': 'id,title,updated_at,build_mode',
        'order': 'updated_at.desc',
        'limit': '50'
    })
    if resp.status_code == 200:
        return jsonify({'conversations': resp.json()})
    return jsonify({'error': 'Не удалось загрузить список'}), 500

@auth_bp.route('/dashboard/api/build-mode', methods=['GET'])
@login_required
def get_build_mode():
    from shared.supabase import supabase_get
    conversation_id = request.args.get('conversation_id')
    user_id = session.get('user_id')
    if not conversation_id:
        return jsonify({'ok': False, 'error': 'conversation_id обязателен'}), 400
    resp = supabase_get('conversations', params={
        'id': f'eq.{conversation_id}',
        'user_id': f'eq.{user_id}',
        'select': 'build_mode',
        'limit': '1'
    })
    if resp.status_code != 200 or not resp.json():
        return jsonify({'ok': False, 'error': 'Диалог не найден'}), 404
    return jsonify({'build_mode': bool(resp.json()[0].get('build_mode'))})

@auth_bp.route('/dashboard/api/build-mode', methods=['POST'])
@login_required
def set_build_mode():
    from shared.supabase import supabase_get, supabase_patch
    data = request.get_json() or {}
    conversation_id = data.get('conversation_id')
    enabled = bool(data.get('enabled'))
    user_id = session.get('user_id')
    if not conversation_id:
        return jsonify({'ok': False, 'error': 'conversation_id обязателен'}), 400
    owner = supabase_get('conversations', params={
        'id': f'eq.{conversation_id}',
        'user_id': f'eq.{user_id}',
        'select': 'id',
        'limit': '1'
    })
    if owner.status_code != 200 or not owner.json():
        return jsonify({'ok': False, 'error': 'Диалог не найден'}), 404
    supabase_patch('conversations', params={'id': f'eq.{conversation_id}'}, json_data={'build_mode': enabled})
    return jsonify({'ok': True, 'build_mode': enabled})

@auth_bp.route('/dashboard/api/conversation/<conversation_id>', methods=['PATCH'])
@login_required
def rename_conversation(conversation_id):
    from shared.supabase import supabase_get, supabase_patch
    data = request.get_json() or {}
    update = {}
    if 'title' in data:
        title = (data.get('title') or '').strip()[:100]
        if not title:
            return jsonify({'ok': False, 'error': 'Пустое название'}), 400
        update['title'] = title
    if 'system_prompt' in data:
        update['system_prompt'] = data.get('system_prompt') or ''
    if 'task_context' in data:
        update['task_context'] = data.get('task_context') or ''
    if not update:
        return jsonify({'ok': False, 'error': 'Нет полей для обновления'}), 400
    user_id = session.get('user_id')
    owner = supabase_get('conversations', params={
        'id': f'eq.{conversation_id}', 'user_id': f'eq.{user_id}', 'select': 'id', 'limit': '1'
    })
    if owner.status_code != 200 or not owner.json():
        return jsonify({'ok': False, 'error': 'Диалог не найден'}), 404
    supabase_patch('conversations', params={'id': f'eq.{conversation_id}'}, json_data=update)
    return jsonify({'ok': True, **update})

@auth_bp.route('/dashboard/api/conversation/<conversation_id>', methods=['DELETE'])
@login_required
def delete_conversation(conversation_id):
    from shared.supabase import supabase_get, supabase_delete
    user_id = session.get('user_id')
    owner = supabase_get('conversations', params={
        'id': f'eq.{conversation_id}', 'user_id': f'eq.{user_id}', 'select': 'id', 'limit': '1'
    })
    if owner.status_code != 200 or not owner.json():
        return jsonify({'ok': False, 'error': 'Диалог не найден'}), 404
    supabase_delete('messages', params={'conversation_id': f'eq.{conversation_id}'})
    supabase_delete('conversations', params={'id': f'eq.{conversation_id}'})
    return jsonify({'ok': True})

@auth_bp.route('/dashboard/api/token-usage', methods=['GET'])
@login_required
def get_token_usage():
    import os, json as _json, urllib.request
    from shared.supabase import supabase_get
    user_id = session.get('user_id')
    conversation_id = request.args.get('conversation_id')

    # 1. Per-chat: сумма tokens по messages
    per_chat = {'tokens_in': 0, 'tokens_out': 0, 'total': 0, 'cache_hit': 0, 'cache_miss': 0, 'cache_percent': 0}
    if conversation_id:
        r = supabase_get('messages', params={
            'conversation_id': f'eq.{conversation_id}',
            'select': 'tokens_in,tokens_out,cache_hit,cache_miss'
        })
        if r.status_code == 200:
            for m in r.json():
                per_chat['tokens_in'] += int(m.get('tokens_in') or 0)
                per_chat['tokens_out'] += int(m.get('tokens_out') or 0)
                per_chat['cache_hit'] += int(m.get('cache_hit') or 0)
                per_chat['cache_miss'] += int(m.get('cache_miss') or 0)
            per_chat['total'] = per_chat['tokens_in'] + per_chat['tokens_out']
            _cache_total = per_chat['cache_hit'] + per_chat['cache_miss']
            per_chat['cache_percent'] = round((per_chat['cache_hit'] / _cache_total) * 100) if _cache_total > 0 else 0

    # 2. Global: сумма по token_usage (user_id)
    global_usage = {'tokens_in': 0, 'tokens_out': 0, 'total': 0}
    r2 = supabase_get('token_usage', params={
        'user_id': f'eq.{user_id}',
        'select': 'tokens_in,tokens_out'
    })
    if r2.status_code == 200:
        for row in r2.json():
            global_usage['tokens_in'] += int(row.get('tokens_in') or 0)
            global_usage['tokens_out'] += int(row.get('tokens_out') or 0)
        global_usage['total'] = global_usage['tokens_in'] + global_usage['tokens_out']

    # 3. Balance DeepSeek + конвертация CNY→RUB по курсу ЦБ
    balance = {'CNY': '0.00', 'USD': '0.00', 'RUB': '0.00', 'rate': None, 'available': False}
    api_key = os.environ.get('DEEPSEEK_API_KEY')
    if api_key:
        try:
            req = urllib.request.Request(
                'https://api.deepseek.com/user/balance',
                headers={'Authorization': f'Bearer {api_key}'}
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = _json.loads(resp.read().decode('utf-8'))
                if data.get('is_available'):
                    for bi in data.get('balance_infos', []):
                        cur = bi.get('currency')
                        if cur in ('CNY', 'USD'):
                            balance[cur] = bi.get('total_balance', '0.00')
                    balance['available'] = True
        except Exception:
            pass

    # 4. Курс CNY→RUB (ЦБ РФ, cbr-xml-daily)
    if balance['available'] and balance['CNY']:
        try:
            req2 = urllib.request.Request('https://www.cbr-xml-daily.ru/daily_json.js')
            with urllib.request.urlopen(req2, timeout=10) as resp2:
                cbr = _json.loads(resp2.read().decode('utf-8'))
                cny_rate = cbr.get('Valute', {}).get('CNY', {}).get('Value')
                if cny_rate:
                    balance['rate'] = cny_rate
                    try:
                        balance['RUB'] = f"{float(balance['CNY']) * float(cny_rate):.2f}"
                    except Exception:
                        pass
        except Exception:
            pass

    return jsonify({
        'per_chat': per_chat,
        'global': global_usage,
        'balance': balance
    })
