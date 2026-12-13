from flask import Blueprint, render_template, request, jsonify, send_from_directory
import re, sys, os, requests, html as html_module, json as json_module, time

from shared.supabase import get_supabase
from shared.logger import log_event
from shared.ai_client import ask_deepseek
from shared.semantic_router import detect_intent

neurocard_bp = Blueprint('neurocard', __name__)
STATIC_DIR = os.path.join(os.path.dirname(__file__), '..', '..', 'static', 'neurocards')
os.makedirs(STATIC_DIR, exist_ok=True)
_cache = {}

# Адаптивные промпты (исправлены: убран "магазин" для service/food/b2b)
PROMPTS = {
    'shop': 'Ты — ИИ-консультант интернет-магазина. Отвечай на HTML: <ul><li>списки</li></ul>, эмодзи 📦 💰, <b>цены</b>. Используй ссылки из контекста. Предлагай оформить заказ.',
    'service': 'Ты — ИИ-администратор сервиса услуг. Отвечай на HTML: эмодзи 📅, <b>время</b>. Предлагай запись на услуги. Используй ссылки из контекста.',
    'food': 'Ты — ИИ-официант ресторана. Отвечай на HTML: эмодзи 🍽️, <ul><li>блюда с ценами</li></ul>. Используй ссылки на меню.',
    'b2b': 'Ты — ИИ-менеджер по продажам B2B. Отвечай на HTML: эмодзи 💼, <b>решения</b>. Предлагай демо или консультацию. Используй ссылки.',
    'general': 'Ты — ИИ-ассистент компании. Отвечай на HTML: эмодзи 📞, <ul><li>списки</li></ul>. Используй ссылки из контекста. Предлагай связаться с менеджером.'
}


def generate_neuro_card_static(domain, title, text, phones, emails, faq, site_id):
    safe_name = re.sub(r'[^a-z0-9\-]', '', domain.replace('.', '-'))[:30]
    filepath = os.path.join(STATIC_DIR, f"{safe_name}.html")
    faq_html = ''.join(f'<div class="faq-item"><h3>{html_module.escape(i["q"])}</h3><p>{html_module.escape(i["a"])}</p></div>' for i in faq)
    contact = (f'<p><strong>Телефон:</strong> {html_module.escape(phones[0])}</p>' if phones else '') + (f'<p><strong>Email:</strong> {html_module.escape(emails[0])}</p>' if emails else '')
    html = f'<!DOCTYPE html><html lang="ru"><head><meta charset="UTF-8"><title>{html_module.escape(title)}</title><style>body{{font-family:Arial;max-width:800px;margin:0 auto;padding:20px;background:#f9fafb;color:#111}}h1{{font-size:2rem}}h2{{font-size:1.5rem;margin-top:30px}}.faq-item{{background:#fff;padding:15px;margin:10px 0;border-radius:10px}}.faq-item h3{{color:#7c3aed}}.contact{{background:#eef2ff;padding:15px;border-radius:10px;margin:20px 0}}</style></head><body><h1>{html_module.escape(title)}</h1><div class="contact">{contact or "<p>Контакты на сайте</p>"}</div><h2>FAQ</h2>{faq_html}<p style="margin-top:40px;color:#888">Нейро-карточка сайта {html_module.escape(domain)}</p></body></html>'

    ld_json_faq = {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [{"@type": "Question", "name": html_module.escape(i["q"]), "acceptedAnswer": {"@type": "Answer", "text": html_module.escape(i["a"])}} for i in faq]
    }
    ld_json_org = {
        "@context": "https://schema.org",
        "@type": "Organization",
        "name": html_module.escape(title),
        "url": f"https://{html_module.escape(domain)}",
        "telephone": phones[0] if phones else "",
        "email": emails[0] if emails else ""
    }
    html += f'<script type="application/ld+json">{json_module.dumps(ld_json_faq, ensure_ascii=False)}</script>'
    html += f'<script type="application/ld+json">{json_module.dumps(ld_json_org, ensure_ascii=False)}</script>'

    with open(filepath, 'w', encoding='utf-8') as f:
        f.write(html)
    if site_id:
        log_event('card_published', site_id=site_id)
    return f"{safe_name}.html"


@neurocard_bp.route('/neuro/<filename>')
def serve_neuro_card(filename):
    return send_from_directory(STATIC_DIR, filename)


@neurocard_bp.route('/api/generate-card', methods=['POST'])
def api_generate_card():
    data = request.get_json()
    if not data or not data.get('domain') or not data.get('title'):
        return jsonify({'success': False, 'message': 'Нужны domain и title'})
    fn = generate_neuro_card_static(data['domain'], data['title'], data.get('text', ''), data.get('phones', []), data.get('emails', []), data.get('faq', []), data.get('site_id', ''))
    if data.get('site_id'):
        get_supabase().table('sites').update({'neuro_card_url': f'/neuro/{fn}', 'neuro_card_active': True}).eq('id', data['site_id']).execute()
    return jsonify({'success': True, 'url': f'/neuro/{fn}'})


@neurocard_bp.route('/bot')
def bot_page():
    return render_template('pages/bot.html')


@neurocard_bp.route('/bot/chat', methods=['POST'])
def bot_chat():
    data = request.json
    question = data.get('question', '').strip()
    domain = data.get('domain', '').strip()
    site_id = data.get('site_id', '').strip()

    context = ''
    site_type = 'general'
    target_url = None
    target_name = ''

    # 1. Читаем site_type из базы СРАЗУ, до intent
    if site_id:
        try:
            site_info = get_supabase().table('sites').select('site_type').eq('id', site_id).execute()
            if site_info.data:
                site_type = site_info.data[0].get('site_type', 'general')
        except:
            pass
    elif domain:
        try:
            site = get_supabase().table('sites').select('id,site_type').eq('domain', domain).execute()
            if site.data:
                site_id = site.data[0]['id']
                site_type = site.data[0].get('site_type', 'general')
        except:
            pass

    # 2. Контекст диалога (если вопрос короткий)
    last_question = _cache.get(f'last_q_{site_id}', '') if site_id else ''
    full_question = question
    if len(question.split()) <= 2 and last_question:
        full_question = last_question + ' ' + question
    if site_id:
        _cache[f'last_q_{site_id}'] = question

    # 3. Определяем intent (только для ссылки, не для промпта)
    intent = detect_intent(full_question)
    if intent and intent.get('priority') == 1 and site_id:
        # Ищем категорию через эмбеддинги (если есть site_categories)
        try:
            cache_key = f'cats_{site_id}'
            cached_cats = _cache.get(cache_key, {})
            if cached_cats and time.time() - cached_cats.get('ts', 0) < 600:
                cats_data = cached_cats['data']
            else:
                cats = get_supabase().table('site_categories').select('url','category_name').eq('site_id', site_id).execute()
                cats_data = cats.data
                _cache[cache_key] = {'data': cats_data, 'ts': time.time()}
            if cats_data:
                from shared.embeddings import embed_query, embed_document, cosine_similarity
                q_emb = embed_query(full_question)
                all_scores = []
                for cat in cats_data:
                    cat_name = cat.get('category_name', '')
                    try:
                        cat_emb = embed_document(cat_name)
                        sim = cosine_similarity(q_emb, cat_emb)
                        url_depth = len(cat.get('url','').strip('/').split('/'))
                        score = sim - url_depth * 0.01
                        all_scores.append({'url': cat.get('url'), 'name': cat_name, 'score': score, 'sim': sim})
                    except:
                        pass
                all_scores.sort(key=lambda x: x['score'], reverse=True)
                if all_scores:
                    best = all_scores[0]
                    if best['score'] > 0.5:
                        target_url = best['url']
                        target_name = best['name']
                    else:
                        top3 = all_scores[:3]
                        alt_links = ' | '.join([f'<a href="{c["url"]}">{c["name"]}</a>' for c in top3])
                        target_url = top3[0]['url']
                        target_name = f'Возможно вас интересует: {alt_links}'
        except:
            pass
        if not target_url:
            target_url = f"https://{domain}/shop/" if domain else "/shop/"

    # 4. Получаем контекст (чанки)
    if site_id:
        from shared.ai_client import get_relevant_chunks
        context = get_relevant_chunks(site_id, full_question)
        if not context:
            chunks = get_supabase().table('knowledge_chunks').select('chunk_text').eq('site_id', site_id).limit(5).execute()
            if chunks.data:
                context = ' '.join([c['chunk_text'] for c in chunks.data])

    # 5. Fallback контекст (если пусто)
    if not context:
        context = 'AI Visibility Optimizer — нейро-карточки для бизнеса. 499 руб/мес. Первые 7 дней бесплатно.'

    # 6. Формируем system_prompt по site_type (всегда!)
    system_prompt = PROMPTS.get(site_type, PROMPTS['general']) + '\nИНФО:\n' + context[:2000]
    if target_url:
        system_prompt += f'\nСсылка на раздел: <a href="{target_url}" target="_blank">{target_name}</a>'

    # 7. Отвечаем через DeepSeek
    answer = ask_deepseek(full_question, system_prompt)

    # 8. Чистим ответ от markdown/HTML-обёрток
    answer = re.sub(r'```(?:html)?\s*', '', answer)
    answer = re.sub(r'```', '', answer)
    body_match = re.search(r'<body[^>]*>(.*?)</body>', answer, re.DOTALL | re.IGNORECASE)
    if body_match:
        answer = body_match.group(1).strip()
    answer = re.sub(r'<!DOCTYPE[^>]*>', '', answer, flags=re.IGNORECASE)
    answer = re.sub(r'</?html[^>]*>', '', answer, flags=re.IGNORECASE)
    answer = re.sub(r'</?head[^>]*>', '', answer, flags=re.IGNORECASE)
    answer = re.sub(r'<title[^>]*>.*?</title>', '', answer, flags=re.IGNORECASE | re.DOTALL)
    answer = re.sub(r'<meta[^>]*>', '', answer, flags=re.IGNORECASE)
    answer = answer.strip()

    return jsonify({'answer': answer, 'intent': intent['name'] if intent else 'general', 'site_type': site_type})
