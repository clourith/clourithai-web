const WEBHOOK_URL = 'https://n8n.clourithai.es/webhook/clourithai-chat';

const form = document.getElementById('chatForm');
const input = document.getElementById('chatInput');
const body = document.getElementById('chatBody');

let sending = false;

function addMessage(text, who = 'user') {
    const row = document.createElement('div');
    row.className = 'assistant-message';
    row.style.marginTop = '16px';

    if (who === 'user') row.style.marginLeft = 'auto';

    const avatar = document.createElement('div');
    avatar.className = 'message-avatar';
    avatar.textContent = who === 'user' ? 'T' : '✧';

    const content = document.createElement('div');
    content.className = 'message-content';
    content.style.padding = '9px 12px';
    content.style.borderRadius = '9px';
    content.style.background = who === 'user'
        ? 'rgba(63,104,210,.2)'
        : 'rgba(34,49,86,.5)';

    const p = document.createElement('p');
    p.style.margin = '0';
    p.textContent = text;

    content.appendChild(p);

    if (who === 'user') {
        row.append(content, avatar);
    } else {
        row.append(avatar, content);
    }

    body.appendChild(row);
    body.scrollTop = body.scrollHeight;

    return row;
}

async function sendMessage(message) {
    if (sending || !message.trim()) return;

    sending = true;
    addMessage(message, 'user');

    input.value = '';
    input.disabled = true;

    const loading = addMessage('ClourithAI está pensando...', 'assistant');

    try {
        const response = await fetch(WEBHOOK_URL, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json'
            },
            body: JSON.stringify({
                message: message
            })
        });

        const data = await response.json();

        if (!response.ok) {
            throw new Error(data.message || `Error HTTP ${response.status}`);
        }

        loading.querySelector('p').textContent =
            data.reply || 'No se recibió ninguna respuesta del modelo.';

    } catch (error) {
        loading.querySelector('p').textContent =
            'No he podido conectar con ClourithAI: ' + error.message;

        console.error('Error ClourithAI:', error);

    } finally {
        sending = false;
        input.disabled = false;
        input.focus();
    }
}

form.addEventListener('submit', (e) => {
    e.preventDefault();

    const message = input.value.trim();

    if (message) sendMessage(message);
});

document.querySelectorAll('.suggestion').forEach(button => {
    button.addEventListener('click', () => {
        input.value = button.dataset.prompt || '';
        input.focus();
    });
});

document.getElementById('newChat').addEventListener('click', () => {
    body.innerHTML = '';

    const intro = document.createElement('div');
    intro.className = 'assistant-message';

    const avatar = document.createElement('div');
    avatar.className = 'message-avatar';
    avatar.textContent = '✧';

    const content = document.createElement('div');
    content.className = 'message-content';

    const title = document.createElement('b');
    title.textContent = 'Conversación nueva';

    const paragraph = document.createElement('p');
    paragraph.textContent = '¿En qué puedo ayudarte?';

    content.append(title, paragraph);
    intro.append(avatar, content);
    body.appendChild(intro);

    input.focus();
});
