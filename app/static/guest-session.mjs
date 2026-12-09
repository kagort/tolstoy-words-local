const nav = document.querySelector('[data-guest-session]');
if (nav) {
  const message = document.getElementById('guest-session-message');
  let active = true, lastSent = 0;
  async function post(path, body = {}) {
    const response = await fetch('/guest/' + path, {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Guest-CSRF': nav.dataset.csrf}, body: JSON.stringify(body)});
    if (response.status === 410) {
      active = false;
      // Remove rendered results when another tab ends the session or idle time expires.
      location.replace('/guest');
    }
    if (!response.ok) throw new Error('Не удалось выполнить действие. Обновите страницу и попробуйте снова.');
    return response.json();
  }
  for (const name of ['pointerdown', 'keydown', 'scroll']) document.addEventListener(name, () => {
    if (active && Date.now() - lastSent > 30000) {
      lastSent = Date.now();
      post('activity').catch(error => { message.textContent = error.message; });
    }
  }, {passive: true});
  nav.querySelector('[data-guest-end]').addEventListener('click', async () => {
    try { await post('end'); active = false; location.replace('/guest'); }
    catch (error) { message.textContent = error.message; }
  });
  const feedback = document.getElementById('guest-feedback');
  feedback?.addEventListener('submit', async event => {
    event.preventDefault();
    const result = document.getElementById('guest-feedback-message');
    try {
      await post('feedback', {text: document.getElementById('guest-feedback-text').value});
      feedback.reset(); result.textContent = 'Спасибо! Отзыв сохранён.';
    } catch (error) { result.textContent = error.message; }
  });
  async function check() {
    try {
      const response = await fetch('/guest/status', {cache: 'no-store'});
      if (response.status === 410 || (response.ok && !(await response.json()).active)) location.replace('/guest');
    } catch { message.textContent = 'Нет связи с сервером. Проверьте подключение.'; }
  }
  setInterval(check, 10000);
  window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); });
}
