const SESSION_STORAGE_PREFIX = 'clourithai_session_id_';

let currentUser = null;
let csrfToken = '';
let sessionId = '';
let sending = false;

const appShell = document.getElementById('appShell');
const loginScreen = document.getElementById('loginScreen');
const loginForm = document.getElementById('loginForm');
const loginError = document.getElementById('loginError');
const loginButton = document.getElementById('loginButton');
const loginUsername = document.getElementById('loginUsername');
const loginPassword = document.getElementById('loginPassword');
const logoutButton = document.getElementById('logoutButton');
const chatForm = document.getElementById('chatForm');
const chatInput = document.getElementById('chatInput');
const chatBody = document.getElementById('chatBody');

function createSessionId() {
    if (window.crypto && typeof window.crypto.randomUUID === 'function') {
        return window.crypto.randomUUID();
    }
    return 'session-' + Date.now() + '-' + Math.random().toString(36).slice(2);
}

function getSessionId(userId) {
    const key = SESSION_STORAGE_PREFIX + userId;
    let id = sessionStorage.getItem(key);
    if (!id) {
        id = createSessionId();
        sessionStorage.setItem(key, id);
    }
    return id;
}

function showLogin(message = '') {
    currentUser = null;
    csrfToken = '';
    appShell.classList.add('hidden');
    loginScreen.classList.remove('hidden');
    loginError.textContent = message;
    loginPassword.value = '';
}

function showApp(user, token) {
    currentUser = user;
    csrfToken = token || '';
    sessionId = getSessionId(user.id);
    loginScreen.classList.add('hidden');
    appShell.classList.remove('hidden');

    const username = user.username || 'Usuario';
    const initial = username.trim().charAt(0).toUpperCase() || 'U';
    const roleLabel = user.role === 'admin' ? 'Administrador' : 'Cuenta privada';

    document.getElementById('userName').textContent = username;
    document.getElementById('userRole').textContent = roleLabel;
    document.getElementById('userAvatar').textContent = initial;
    document.getElementById('topAvatar').textContent = initial;
    chatInput.focus();
}

async function parseResponse(response) {
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
        const message = data.detail || data.message || `Error HTTP ${response.status}`;
        const error = new Error(message);
        error.status = response.status;
        throw error;
    }
    return data;
}

async function restoreSession() {
    try {
        const response = await fetch('/api/v1/auth/session', {
            method: 'GET',
            credentials: 'same-origin',
            headers: { 'Accept': 'application/json' }
        });
        const data = await parseResponse(response);
        if (!data.authenticated || !data.user) {
            showLogin();
            return;
        }
        showApp(data.user, data.csrf_token);
    } catch (error) {
        showLogin('No se puede conectar con el servidor de ClourithAI.');
        console.error('Error restaurando sesión:', error);
    }
}

loginForm.addEventListener('submit', async (event) => {
    event.preventDefault();
    loginError.textContent = '';
    loginButton.disabled = true;
    loginButton.textContent = 'Comprobando acceso…';

    try {
        const response = await fetch('/api/v1/auth/login', {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json', 'Accept': 'application/json' },
            body: JSON.stringify({
                username: loginUsername.value.trim(),
                password: loginPassword.value
            })
        });
        const data = await parseResponse(response);
        showApp(data.user, data.csrf_token);
        loginPassword.value = '';
    } catch (error) {
        loginError.textContent = error.status === 401
            ? 'Usuario o contraseña incorrectos, o cuenta desactivada.'
            : error.message;
    } finally {
        loginButton.disabled = false;
        loginButton.innerHTML = 'Entrar en ClourithAI <span>→</span>';
    }
});

async function logout() {
    logoutButton.disabled = true;
    try {
        const response = await fetch('/api/v1/auth/logout', {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'X-CSRF-Token': csrfToken }
        });
        await parseResponse(response);
        if (currentUser) {
            sessionStorage.removeItem(SESSION_STORAGE_PREFIX + currentUser.id);
        }
        showLogin('Has cerrado la sesión.');
    } catch (error) {
        console.error('Error cerrando sesión:', error);
        addMessage('No he podido confirmar el cierre de sesión. Comprueba la conexión e inténtalo de nuevo.', 'assistant');
    } finally {
        logoutButton.disabled = false;
    }
}

logoutButton.addEventListener('click', logout);

function addMessage(text, who = 'user') {
    const row = document.createElement('div');
    row.className = 'assistant-message';
    row.style.marginTop = '16px';
    if (who === 'user') row.style.marginLeft = 'auto';

    const avatar = document.createElement('div');
    avatar.className = 'message-avatar';
    avatar.textContent = who === 'user'
        ? (currentUser?.username?.charAt(0).toUpperCase() || 'U')
        : '✧';

    const content = document.createElement('div');
    content.className = 'message-content';
    content.style.padding = '9px 12px';
    content.style.borderRadius = '9px';
    content.style.background = who === 'user'
        ? 'rgba(63,104,210,.2)'
        : 'rgba(34,49,86,.5)';

    const paragraph = document.createElement('p');
    paragraph.style.margin = '0';
    paragraph.textContent = text;
    content.appendChild(paragraph);

    if (who === 'user') row.append(content, avatar);
    else row.append(avatar, content);

    chatBody.appendChild(row);
    chatBody.scrollTop = chatBody.scrollHeight;
    return row;
}

async function sendMessage(message) {
    if (sending || !message.trim() || !currentUser) return;

    sending = true;
    addMessage(message, 'user');
    chatInput.value = '';
    chatInput.disabled = true;
    const loading = addMessage('ClourithAI está pensando…', 'assistant');

    try {
        const response = await fetch('/api/v1/chat', {
            method: 'POST',
            credentials: 'same-origin',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRF-Token': csrfToken,
                'X-Request-ID': createSessionId()
            },
            body: JSON.stringify({ sessionId, message })
        });
        const data = await parseResponse(response);
        loading.querySelector('p').textContent = data.reply || 'El modelo no devolvió una respuesta.';
    } catch (error) {
        loading.querySelector('p').textContent = error.status === 401
            ? 'Tu sesión ha caducado. Vuelve a iniciar sesión.'
            : 'No he podido completar la petición: ' + error.message;
        if (error.status === 401) showLogin('Tu sesión ha caducado. Inicia sesión de nuevo.');
        console.error('Error ClourithAI:', error);
    } finally {
        sending = false;
        chatInput.disabled = false;
        if (currentUser) chatInput.focus();
    }
}

chatForm.addEventListener('submit', (event) => {
    event.preventDefault();
    const message = chatInput.value.trim();
    if (message) sendMessage(message);
});

document.querySelectorAll('.suggestion').forEach(button => {
    button.addEventListener('click', () => {
        chatInput.value = button.dataset.prompt || '';
        chatInput.focus();
    });
});

document.getElementById('newChat').addEventListener('click', () => {
    if (!currentUser) return;
    sessionId = createSessionId();
    sessionStorage.setItem(SESSION_STORAGE_PREFIX + currentUser.id, sessionId);
    chatBody.innerHTML = '';
    addMessage('Conversación nueva. ¿En qué puedo ayudarte?', 'assistant');
    chatInput.focus();
});

restoreSession();
