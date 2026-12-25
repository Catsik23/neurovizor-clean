from flask import Flask, render_template, request, jsonify, session
from flask.json.provider import DefaultJSONProvider

class NonEscapingJSONProvider(DefaultJSONProvider):
    ensure_ascii = False
    sort_keys = False
    def dumps(self, obj, **kwargs):
        import json
        return json.dumps(obj, ensure_ascii=False, **kwargs)
import time
from collections import defaultdict
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"

from services.auth.app import auth_bp
from services.ai.app import ai_bp
from services.crawler.app import crawler_bp
from services.neurocard.app import neurocard_bp
from shared.logger import log_event

app = Flask(__name__)
app.json = NonEscapingJSONProvider(app)
app.secret_key = os.environ.get('SECRET_KEY')
app.config['JSON_ESCAPE_FORWARD_SLASHES'] = False
app.json.sort_keys = False
if not app.secret_key:
    raise RuntimeError('SECRET_KEY env var is not set')

_demo_limits = defaultdict(list)

def check_demo_limit(ip):
    now = time.time()
    window = 3600
    max_requests = 3
    _demo_limits[ip] = [ts for ts in _demo_limits[ip] if now - ts < window]
    if len(_demo_limits[ip]) >= max_requests:
        return False, 0
    _demo_limits[ip].append(now)
    return True, max_requests - len(_demo_limits[ip])

app.register_blueprint(auth_bp)
app.register_blueprint(ai_bp)
app.register_blueprint(crawler_bp)
app.register_blueprint(neurocard_bp)

@app.route('/')
def index():
    """Главная страница — лендинг с AEO-аудитом."""
    return render_template('pages/index.html')

@app.route('/demo', methods=['POST'])
def demo():
    """Демо-эндпоинт: парсит сайт, генерирует FAQ и нейро-карточку."""
    ip = request.headers.get('X-Forwarded-For', request.remote_addr) or 'unknown'
    if ',' in ip:
        ip = ip.split(',')[0].strip()
    allowed, remaining = check_demo_limit(ip)
    if not allowed:
        return jsonify({'success': False, 'message': 'Лимит демо исчерпан. Попробуйте через час или зарегистрируйтесь — первые 7 дней бесплатно.', 'remaining': 0})
    
    from shared.utils import parse_site, ai_visibility_audit
    from services.ai.app import generate_faq
    from services.neurocard.app import generate_neuro_card_static

    url = request.form.get('url', '').strip()
    if not url:
        return jsonify({'success': False, 'message': 'Введите URL сайта'})

    result = parse_site(url)
    if not result['success']:
        return jsonify(result)

    audit = ai_visibility_audit(result['text'], result.get('html', ''))
    
    # Генерация FAQ: базовая (10 шт) + расширенная через семантику
    faq = generate_faq(result['title'], result['text'], result['phones'], result['emails'])
    
    filename = generate_neuro_card_static(result['domain'], result['title'], result['text'], result['phones'], result['emails'], faq, None)

    demo_site_id = 'demo-' + result['domain']

    # Индексация через краулер в фоне
    import threading
    def demo_index():
        try:
            from services.crawler.app import index_site
            index_site(demo_site_id, result.get('url', 'https://' + result.get('domain', '')), 'demo')
        except Exception as e:
            print('>>> DEMO INDEX ERROR:', str(e), flush=True)
            log_event('demo_index_error', error=str(e), site_id=demo_site_id)
    threading.Thread(target=demo_index, daemon=True).start()

    # Считаем количество найденных страниц
    pages_found = len(result.get('pages', []))

    return jsonify({
        'success': True, 'domain': result['domain'], 'title': result['title'],
        'pages_count': pages_found, 'ai_visibility_score': audit['score'], 'ai_visibility_details': audit['details'],
        'faq': faq, 'neuro_card_url': f'/neuro/{filename}', 'site_id': demo_site_id, 'remaining': remaining,
    })

@app.route('/admin/errors')
def admin_errors():
    if not session.get('user_id'):
        return jsonify({'error': 'Access denied'}), 403
    """Админ-дашборд ошибок за 24 часа."""
    from datetime import datetime as dt, timedelta
    from shared.supabase import get_supabase
    
    since = (dt.utcnow() - timedelta(hours=24)).isoformat()
    events = get_supabase().table('events') \
        .select('*') \
        .gte('created_at', since) \
        .order('created_at', desc=True) \
        .limit(100) \
        .execute()
    
    # Группировка по event_type
    from collections import Counter
    error_counts = Counter()
    recent = []
    for e in (events.data or []):
        etype = e.get('event_type', 'unknown')
        error_counts[etype] += 1
        if len(recent) < 20:
            recent.append(e)
    
    html = '<!DOCTYPE html><html><head><meta charset="UTF-8"><title>Admin Errors</title>'
    html += '<style>body{font-family:monospace;background:#0a0a1a;color:#e0e0e0;padding:20px}'
    html += 'h1{color:#c084fc}table{border-collapse:collapse;width:100%}'
    html += 'th,td{border:1px solid #333;padding:8px;text-align:left}'
    html += 'th{background:#1a1a2e}.error{color:#ff4d6a}.warn{color:#ff9100}</style></head><body>'
    html += '<h1>🔴 Admin Errors (24h)</h1>'
    
    html += '<h2>By Type</h2><table><tr><th>Type</th><th>Count</th></tr>'
    for etype, count in error_counts.most_common():
        cls = 'error' if 'error' in etype.lower() or 'failed' in etype.lower() else 'warn'
        html += f'<tr><td class="{cls}">{etype}</td><td>{count}</td></tr>'
    html += '</table>'
    
    html += '<h2>Recent (20)</h2><table><tr><th>Time</th><th>Type</th><th>Data</th></tr>'
    for e in recent:
        html += f'<tr><td>{e.get("created_at","")[:19]}</td>'
        html += f'<td>{e.get("event_type","")}</td>'
        html += f'<td>{e.get("event_data",{})}</td></tr>'
    html += '</table></body></html>'
    
    return html


@app.route('/payment')
def payment():
    """Страница оплаты (заглушка)."""
    return render_template('pages/payment.html')

@app.route('/debug/embed')
def debug_embed():
    import os
    if os.environ.get('DEBUG') != '1':
        return jsonify({'error': 'Not found'}), 404
    try:
        from shared.embeddings import embed_document
        r1 = len(embed_document("test1"))
        r2 = len(embed_document("test2"))
        return jsonify({"first": r1, "second": r2, "offline": os.environ.get("HF_HUB_OFFLINE")})
    except Exception as e:
        return jsonify({"error": str(e), "type": type(e).__name__}), 500

@app.route('/test-embed')
def test_embed():
    import os
    if os.environ.get('DEBUG') != '1':
        return jsonify({'error': 'Not found'}), 404
    result = {
        'HF_HUB_OFFLINE': os.environ.get('HF_HUB_OFFLINE'),
        'TRANSFORMERS_OFFLINE': os.environ.get('TRANSFORMERS_OFFLINE'),
    }
    try:
        from shared.embeddings import embed_document
        emb = embed_document('test')
        result['embedding_len'] = len(emb)
        result['status'] = 'ok'
    except Exception as e:
        result['error'] = str(e)
    return jsonify(result)

@app.route('/health')
def health():
    try:
        from shared.ai_client import get_model
        from shared.supabase import get_supabase
        get_model()
        get_supabase().table('users').select('id').limit(1).execute()
        return 'ready'
    except:
        return 'loading', 503

# === ПРОГРЕВ МОДЕЛИ ПРИ СТАРТЕ ===
print(">>> Preloading embedding model...", flush=True)
import time as _time
_t0 = _time.time()
from shared.embeddings import embed_document
_ = embed_document("model warmup")
print(f">>> Model ready in {_time.time()-_t0:.1f}s", flush=True)

@app.route('/about')
def about():
    return render_template('pages/about.html')

@app.route('/blog')
def blog():
    return render_template('pages/blog.html')

@app.route('/terms')
def terms():
    return render_template('pages/terms.html')

@app.route('/public-offer')
def public_offer():
    return render_template('pages/public_offer.html')

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port, debug=False)
