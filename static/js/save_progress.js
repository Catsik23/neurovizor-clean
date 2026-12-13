function saveProgress() {
    fetch('/dashboard/api/save-progress', {method: 'POST'})
    .then(r => r.json())
    .then(data => {
        const h = document.getElementById('chatHistory');
        if (data.ok) {
            h.innerHTML += `<div class="chat-msg-bot" style="color:#34d399;margin:8px 0;">✅ Сохранено: commit ${data.commit}, файлов: ${data.files}</div>`;
        } else {
            h.innerHTML += `<div class="chat-msg-bot" style="color:var(--danger);margin:8px 0;">Ошибка: ${data.error || 'неизвестно'}</div>`;
        }
        h.scrollTop = h.scrollHeight;
    })
    .catch(err => {
        const h = document.getElementById('chatHistory');
        h.innerHTML += `<div class="chat-msg-bot" style="color:var(--danger);">Ошибка: ${escapeHtml(String(err))}</div>`;
    });
}
