const SESSION_STORAGE_PREFIX = 'clourithai_session_id_';

let currentUser = null;
let csrfToken = '';
let sessionId = '';
let sending = false;
let activeWorkspaceFileId = null;
let activeWorkspaceSha = null;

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
const voiceInputButton = document.getElementById('voiceInputButton');
const voiceInputStatus = document.getElementById('voiceInputStatus');

let voiceRecorder = null;
let voiceStream = null;
let voiceChunks = [];
let voiceIsListening = false;
let voiceBaseText = '';

function setVoiceStatus(message, state = '') {
    if (!voiceInputStatus) return;
    voiceInputStatus.textContent = message;
    voiceInputStatus.dataset.state = state;
}

function resetVoiceButton() {
    voiceIsListening = false;
    voiceInputButton?.classList.remove('is-listening');
    voiceInputButton?.setAttribute('aria-pressed', 'false');
    voiceInputButton?.setAttribute('aria-label', 'Dictar mensaje por voz');
    if (voiceInputButton) voiceInputButton.title = 'Dictar por voz';
}

function stopVoiceInput() {
    if (voiceRecorder && voiceRecorder.state !== 'inactive') {
        voiceRecorder.stop();
    }
}

async function startVoiceInput() {
    if (voiceIsListening) {
        stopVoiceInput();
        return;
    }
    if (!window.isSecureContext) {
        setVoiceStatus('El dictado local requiere una conexión HTTPS.', 'error');
        return;
    }
    try {
        const status = await apiRequest('/api/v1/transcription/status');
        if (!status.available) {
            const message = status.reason === 'model_not_installed'
                ? 'El dictado está pendiente: el administrador debe instalar el modelo local de voz y configurar VOICE_MODEL_PATH.'
                : status.reason === 'worker_unavailable'
                    ? 'El servicio de transcripción local no está disponible. Comprueba que voice-worker esté activo.'
                    : 'El servicio de transcripción local todavía no está preparado.';
            setVoiceStatus(message, 'error');
            return;
        }
    } catch (error) {
        setVoiceStatus('No se pudo comprobar el servicio local de transcripción: ' + error.message, 'error');
        return;
    }
    if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
        setVoiceStatus('Este navegador no permite grabar audio para transcripción local.', 'error');
        return;
    }
    try {
        voiceStream = await navigator.mediaDevices.getUserMedia({ audio: true });
        const candidates = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4'];
        const mimeType = candidates.find(type => MediaRecorder.isTypeSupported(type)) || '';
        voiceRecorder = new MediaRecorder(voiceStream, mimeType ? { mimeType } : undefined);
        voiceChunks = [];
        voiceBaseText = chatInput.value.trimEnd();
        voiceRecorder.ondataavailable = event => {
            if (event.data?.size) voiceChunks.push(event.data);
        };
        voiceRecorder.onerror = () => {
            setVoiceStatus('Se ha producido un error al grabar el audio.', 'error');
            resetVoiceButton();
            voiceStream?.getTracks().forEach(track => track.stop());
            voiceStream = null;
        };
        voiceRecorder.onstart = () => {
            voiceIsListening = true;
            voiceInputButton?.classList.add('is-listening');
            voiceInputButton?.setAttribute('aria-pressed', 'true');
            voiceInputButton?.setAttribute('aria-label', 'Detener dictado por voz');
            if (voiceInputButton) voiceInputButton.title = 'Detener dictado';
            setVoiceStatus('Grabando. Pulsa de nuevo para transcribir localmente en tu VPS.', 'listening');
        };
        voiceRecorder.onstop = async () => {
            resetVoiceButton();
            voiceStream?.getTracks().forEach(track => track.stop());
            voiceStream = null;
            const blob = new Blob(voiceChunks, { type: voiceRecorder?.mimeType || 'audio/webm' });
            voiceChunks = [];
            if (!blob.size) {
                setVoiceStatus('No se ha capturado audio. Vuelve a intentarlo.', 'error');
                return;
            }
            setVoiceStatus('Transcribiendo en el servicio local de ClourithAI…', 'listening');
            const extension = blob.type.includes('mp4') ? 'mp4' : blob.type.includes('ogg') ? 'ogg' : 'webm';
            const form = new FormData();
            form.append('audio', blob, 'recording.' + extension);
            form.append('language', 'es');
            try {
                const response = await fetch('/api/v1/transcription', {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: { 'X-CSRF-Token': csrfToken },
                    body: form
                });
                const data = await parseResponse(response);
                const transcript = String(data.text || '').trim();
                if (!transcript) {
                    setVoiceStatus('No se ha reconocido voz en el audio.', 'error');
                    return;
                }
                chatInput.value = [voiceBaseText, transcript].filter(Boolean).join(voiceBaseText ? ' ' : '');
                chatInput.dispatchEvent(new Event('input', { bubbles: true }));
                setVoiceStatus('Transcripción local añadida. Revísala y pulsa Enviar cuando quieras.', 'success');
                chatInput.focus();
            } catch (error) {
                setVoiceStatus(error.status === 503
                    ? 'El servicio de transcripción local no está disponible. Comprueba que el voice-worker esté activo.'
                    : 'No se pudo transcribir el audio: ' + error.message, 'error');
                if (error.status === 401) showLogin('Tu sesión ha caducado. Inicia sesión de nuevo.');
            }
        };
        voiceRecorder.start(500);
    } catch (error) {
        resetVoiceButton();
        voiceStream?.getTracks().forEach(track => track.stop());
        voiceStream = null;
        setVoiceStatus(error.name === 'NotAllowedError'
            ? 'No hay permiso para usar el micrófono. Autorízalo en el navegador.'
            : 'No se pudo iniciar el micrófono: ' + error.message, 'error');
    }
}

voiceInputButton?.addEventListener('click', () => {
    if (voiceIsListening) stopVoiceInput();
    else startVoiceInput();
});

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

async function loadConversationHistory() {
    const container = document.getElementById('conversationHistory');
    if (!container || !currentUser) return;
    try {
        const data = await apiRequest('/api/v1/conversations?limit=40');
        container.replaceChildren();
        const conversations = data.conversations || [];
        if (!conversations.length) {
            const empty = document.createElement('p');
            empty.className = 'history-empty';
            empty.textContent = 'Tus conversaciones aparecerán aquí.';
            container.appendChild(empty);
            return [];
        }
        conversations.forEach(conversation => {
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'history-item' + (conversation.id === sessionId ? ' active' : '');
            button.dataset.conversationId = conversation.id;
            button.classList.toggle('active', conversation.id === sessionId);
            button.textContent = conversation.title || 'Nueva conversación';
            button.title = conversation.preview || button.textContent;
            button.addEventListener('click', () => loadConversation(conversation.id));
            container.appendChild(button);
        });
        return conversations;
    } catch (error) {
        console.error('No se pudo cargar el historial privado:', error);
        container.replaceChildren();
        const empty = document.createElement('p');
        empty.className = 'history-empty';
        empty.textContent = 'No se pudo cargar el historial.';
        container.appendChild(empty);
        if (error.status === 401) showLogin('Tu sesión ha caducado. Inicia sesión de nuevo.');
        return [];
    }
}

async function loadConversation(conversationId) {
    if (!currentUser || sending || !conversationId) return;
    try {
        const data = await apiRequest('/api/v1/conversations/' + encodeURIComponent(conversationId) + '/messages?limit=200');
        sessionId = conversationId;
        sessionStorage.setItem(SESSION_STORAGE_PREFIX + currentUser.id, sessionId);
        chatBody.replaceChildren();
        const messages = data.messages || [];
        if (!messages.length) {
            addMessage('Esta conversación todavía no tiene mensajes.', 'assistant');
        } else {
            messages.forEach(item => {
                if (item.role === 'user' || item.role === 'assistant') addMessage(item.content, item.role);
            });
        }
        document.querySelectorAll('#conversationHistory .history-item').forEach(button => {
            button.classList.toggle('active', button.dataset.conversationId === sessionId);
        });
        chatInput.focus();
    } catch (error) {
        console.error('No se pudo abrir la conversación:', error);
        if (error.status === 401) showLogin('Tu sesión ha caducado. Inicia sesión de nuevo.');
        else alert('No se pudo abrir esta conversación: ' + error.message);
    }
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
    loadCollaborationModels();
    loadConversationHistory().then(conversations => {
        if (conversations.some(item => item.id === sessionId)) loadConversation(sessionId);
    });
}

async function parseResponse(response) {
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
        const detail = data.detail;
        const message = typeof detail === 'string'
            ? detail
            : (detail?.message || data.message || `Error HTTP ${response.status}`);
        const error = new Error(message);
        error.status = response.status;
        error.detail = detail;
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
    const loading = addMessage('ClourithAI está organizando la respuesta…', 'assistant');

    try {
        const mode = document.getElementById('collaborationMode')?.value || 'direct';
        const primaryModel = document.getElementById('collaborationPrimaryModel')?.value || null;
        const reviewerModel = document.getElementById('collaborationReviewerModel')?.value || null;
        const advisorModel = document.getElementById('collaborationAdvisorModel')?.value || null;
        const response = await fetch('/api/v1/collaboration/run', {
            method: 'POST',
            credentials: 'same-origin',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRF-Token': csrfToken,
                'X-Request-ID': createSessionId()
            },
            body: JSON.stringify({
                sessionId,
                prompt: message,
                mode,
                primary_model: primaryModel,
                reviewer_model: mode === 'direct' ? null : reviewerModel,
                advisor_model: ['council', 'planner'].includes(mode) ? advisorModel : null
            })
        });
        const data = await parseResponse(response);
        const assistantReply = data.reply || 'Los modelos no devolvieron una respuesta.';
        loading.querySelector('p').textContent = assistantReply;
        const exportBar = document.createElement('div');
        exportBar.className = 'chat-export-actions';
        const markdownRows = assistantReply.split('\\n')
            .filter(line => /^\\s*\\|.*\\|\\s*$/.test(line))
            .map(line => line.trim().replace(/^\\||\\|$/g, '').split('|').map(cell => cell.trim()))
            .filter(row => row.length && !row.every(cell => /^:?-{3,}:?$/.test(cell)));
        const createExport = async (format) => {
            const payload = {
                format,
                filename: 'respuesta-clourithai-' + new Date().toISOString().slice(0, 10),
                title: 'Respuesta de ClourithAI',
                content: assistantReply,
                ...(format === 'xlsx' ? { rows: markdownRows } : {})
            };
            const created = await apiRequest('/api/v1/files/generated/structured', {
                method: 'POST',
                body: JSON.stringify(payload)
            });
            const link = document.createElement('a');
            link.href = created.download_url;
            link.download = created.name;
            link.textContent = 'Descargar ' + created.name;
            link.className = 'chat-export-link';
            exportBar.replaceChildren(link);
        };
        [['pdf', 'Guardar PDF'], ['docx', 'Guardar Word'], ...(markdownRows.length ? [['xlsx', 'Guardar Excel']] : [])].forEach(([format, label]) => {
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'small-action';
            button.textContent = label;
            button.addEventListener('click', async () => {
                button.disabled = true;
                try { await createExport(format); }
                catch (error) { alert('No se pudo generar el archivo: ' + error.message); }
                finally { button.disabled = false; }
            });
            exportBar.appendChild(button);
        });
        if (currentUser?.role === 'admin') {
            const telegramButton = document.createElement('button');
            telegramButton.type = 'button';
            telegramButton.className = 'small-action';
            telegramButton.textContent = 'Enviar a Telegram';
            telegramButton.addEventListener('click', async () => {
                telegramButton.disabled = true;
                telegramButton.textContent = 'Enviando…';
                try {
                    const result = await fetch('/api/v1/telegram/send', {
                        method: 'POST',
                        credentials: 'same-origin',
                        headers: {
                            'Content-Type': 'application/json',
                            'X-CSRF-Token': csrfToken
                        },
                        body: JSON.stringify({ text: assistantReply })
                    });
                    const data = await parseResponse(result);
                    telegramButton.textContent = data.sent ? 'Enviado a Telegram ✓' : 'No enviado';
                } catch (error) {
                    telegramButton.textContent = 'Reintentar envío a Telegram';
                    alert('No se pudo enviar a Telegram: ' + error.message);
                } finally {
                    telegramButton.disabled = false;
                }
            });
            exportBar.appendChild(telegramButton);
        }
        loading.querySelector('.message-content')?.appendChild(exportBar);
        if (Array.isArray(data.participants) && data.participants.length) {
            const detail = document.createElement('small');
            detail.className = 'message-time';
            detail.textContent = 'Equipo: ' + data.participants.map(item => item.model).join(' → ') +
                (data.elapsed_seconds != null ? ' · ' + data.elapsed_seconds + ' s' : '');
            loading.querySelector('.message-content')?.appendChild(detail);
        }
        if (Array.isArray(data.knowledge_sources) && data.knowledge_sources.length) {
            const sources = document.createElement('div');
            sources.className = 'knowledge-chat-sources';
            const label = document.createElement('small');
            label.textContent = 'Fuentes de tus documentos: ';
            sources.appendChild(label);
            data.knowledge_sources.forEach((source, index) => {
                if (index) sources.append(' · ');
                const link = document.createElement('a');
                link.href = '/api/v1/files/' + encodeURIComponent(source.file_id) + '/download';
                link.textContent = source.filename + ' (fragmento ' + (source.chunk_index + 1) + ')';
                link.target = '_blank';
                link.rel = 'noopener noreferrer';
                sources.appendChild(link);
            });
            loading.querySelector('.message-content')?.appendChild(sources);
        }
        await loadConversationHistory();
    } catch (error) {
        loading.querySelector('p').textContent = error.status === 401
            ? 'Tu sesión ha caducado. Vuelve a iniciar sesión.'
            : 'No he podido completar la colaboración: ' + error.message;
        if (error.status === 401) showLogin('Tu sesión ha caducado. Inicia sesión de nuevo.');
        console.error('Error ClourithAI:', error);
    } finally {
        sending = false;
        chatInput.disabled = false;
        if (currentUser) chatInput.focus();
    }
}

async function loadCollaborationModels() {
    const primary = document.getElementById('collaborationPrimaryModel');
    const reviewer = document.getElementById('collaborationReviewerModel');
    const advisor = document.getElementById('collaborationAdvisorModel');
    if (!primary || !reviewer || !advisor || !currentUser) return;
    try {
        const data = await apiRequest('/api/v1/models');
        const models = (data.models || []).map(item => item.name || item.model).filter(Boolean);
        [primary, reviewer, advisor].forEach(select => {
            const previous = select.value;
            select.replaceChildren();
            models.forEach(name => {
                const option = document.createElement('option');
                option.value = name;
                option.textContent = name;
                select.appendChild(option);
            });
            if (models.includes(previous)) select.value = previous;
        });
        if (models.length > 1 && (!reviewer.value || reviewer.value === primary.value)) {
            reviewer.value = models.find(name => name !== primary.value) || '';
        }
        if (models.length > 2 && (!advisor.value || [primary.value, reviewer.value].includes(advisor.value))) {
            advisor.value = models.find(name => ![primary.value, reviewer.value].includes(name)) || '';
        }
        const modeSelect = document.getElementById('collaborationMode');
        const availability = document.getElementById('collaborationAvailability');
        const reviewerField = document.getElementById('reviewerModelField');
        const advisorField = document.getElementById('advisorModelField');
        if (modeSelect) {
            [...modeSelect.options].forEach(option => {
                if (option.value === 'direct') option.disabled = false;
                else if (['council', 'planner'].includes(option.value)) option.disabled = models.length < 3;
                else option.disabled = models.length < 2;
            });
            if (['council', 'planner'].includes(modeSelect.value) && models.length < 3) modeSelect.value = models.length > 1 ? 'peer_review' : 'direct';
            else if (modeSelect.value !== 'direct' && models.length < 2) modeSelect.value = 'direct';
            reviewerField?.classList.toggle('hidden', modeSelect.value === 'direct');
            advisorField?.classList.toggle('hidden', !['council', 'planner'].includes(modeSelect.value));
        }
        if (availability) {
            availability.textContent = models.length > 2
                ? 'Puedes usar revisión doble, Consejo o Planificador. Los modelos se ejecutan por turnos para cuidar la RAM.'
                : models.length > 1
                    ? 'Hay dos modelos disponibles para revisión. El Consejo necesita tres modelos distintos.'
                    : 'Solo hay un modelo local autorizado. Instala o autoriza más modelos para activar la colaboración.';
        }
    } catch (error) {
        console.warn('No se pudo cargar el inventario de modelos para colaboración:', error);
    }
}

async function searchPrivateKnowledge(query) {
    const container = document.getElementById('knowledgeResults');
    if (!container) return;
    addEmptyState(container, 'Buscando en tus documentos…');
    try {
        const data = await apiRequest('/api/v1/knowledge/search?q=' + encodeURIComponent(query));
        container.replaceChildren();
        if (!data.results?.length) {
            addEmptyState(container, 'No se encontraron coincidencias en tus archivos indexados.');
            return;
        }
        data.results.forEach(result => {
            const row = document.createElement('article');
            row.className = 'knowledge-result';
            const link = document.createElement('a');
            link.href = '/api/v1/files/' + encodeURIComponent(result.file_id) + '/download';
            link.textContent = result.filename;
            const snippet = document.createElement('p');
            snippet.textContent = result.snippet;
            row.append(link, snippet);
            container.appendChild(row);
        });
    } catch (error) {
        addEmptyState(container, 'No se pudo buscar: ' + error.message);
    }
}

document.getElementById('knowledgeSearchForm')?.addEventListener('submit', event => {
    event.preventDefault();
    const query = String(new FormData(event.currentTarget).get('query') || '').trim();
    if (query.length >= 2) searchPrivateKnowledge(query);
});


async function reindexPrivateKnowledge() {
    const feedback = document.getElementById('knowledgeIndexFeedback');
    const button = document.getElementById('reindexKnowledge');
    if (!button || !currentUser) return;
    button.disabled = true;
    if (feedback) feedback.textContent = 'Generando embeddings locales para tus documentos…';
    try {
        const data = await apiRequest('/api/v1/knowledge/reindex', { method: 'POST' });
        if (feedback) feedback.textContent = data.indexed
            ? data.indexed + ' fragmentos indexados con ' + data.model + '. El chat ya puede consultar estos documentos.'
            : (data.message || 'No hay documentos indexables.');
    } catch (error) {
        if (feedback) feedback.textContent = 'No se pudo indexar: ' + error.message;
    } finally {
        button.disabled = false;
    }
}

document.getElementById('reindexKnowledge')?.addEventListener('click', reindexPrivateKnowledge);

async function loadFiles() {
    const container = document.getElementById('myFiles');
    const count = document.getElementById('fileCount');
    if (!container || !currentUser) return;
    addEmptyState(container, 'Cargando tus archivos…');
    try {
        const [data, quota] = await Promise.all([
            apiRequest('/api/v1/files'),
            apiRequest('/api/v1/files/quota')
        ]);
        const files = data.files || [];
        if (count) count.textContent = String(files.length);
        const usage = document.getElementById('fileStorageUsage');
        if (usage) {
            usage.textContent = 'Almacenamiento: ' + formatBytes(quota.used_bytes) + ' / ' +
                formatBytes(quota.limit_bytes) + (quota.usage_percent == null ? '' : ' · ' + quota.usage_percent + '%');
        }
        container.replaceChildren();
        if (!files.length) {
            addEmptyState(container, 'Todavía no has subido archivos.');
            return;
        }
        files.forEach(file => {
            const row = document.createElement('article');
            row.className = 'file-item';
            const details = document.createElement('div');
            details.className = 'file-details';
            const name = document.createElement('b');
            name.textContent = file.name;
            const meta = document.createElement('small');
            meta.textContent = (file.media_type || 'Archivo') + ' · ' + formatBytes(file.size_bytes) +
                (file.created_at ? ' · ' + new Date(file.created_at).toLocaleString() : '');
            details.append(name, meta);
            const actions = document.createElement('div');
            actions.className = 'file-actions';
            const download = document.createElement('a');
            download.className = 'secondary-action';
            download.href = '/api/v1/files/' + encodeURIComponent(file.id) + '/download';
            download.textContent = 'Descargar';
            const remove = document.createElement('button');
            remove.type = 'button';
            remove.className = 'secondary-action';
            remove.textContent = 'Borrar';
            remove.addEventListener('click', () => deletePrivateFile(file.id, file.name));
            actions.append(download, remove);
            row.append(details, actions);
            container.appendChild(row);
        });
    } catch (error) {
        addEmptyState(container, 'No se pudieron cargar tus archivos: ' + error.message);
    }
}

async function deletePrivateFile(fileId, filename) {
    if (!window.confirm('¿Borrar "' + filename + '" de tu almacenamiento privado?')) return;
    try {
        await apiRequest('/api/v1/files/' + encodeURIComponent(fileId), { method: 'DELETE' });
        await loadFiles();
    } catch (error) {
        window.alert('No se pudo borrar el archivo: ' + error.message);
    }
}

document.getElementById('fileUploadForm')?.addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const input = form.querySelector('input[type="file"]');
    const feedback = document.getElementById('fileUploadFeedback');
    const submit = form.querySelector('button[type="submit"]');
    if (!input?.files?.length) return;
    submit.disabled = true;
    if (feedback) feedback.textContent = 'Subiendo archivo de forma privada…';
    try {
        const body = new FormData(form);
        await apiRequest('/api/v1/files', { method: 'POST', body });
        form.reset();
        if (feedback) feedback.textContent = 'Archivo guardado en tu espacio privado.';
        await loadFiles();
    } catch (error) {
        if (feedback) feedback.textContent = 'No se pudo subir el archivo: ' + error.message;
    } finally {
        submit.disabled = false;
    }
});
document.getElementById('generatedFileForm')?.addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const filename = String(data.get('filename') || '').trim();
    const content = String(data.get('content') || '');
    const feedback = document.getElementById('generatedFileFeedback');
    const submit = form.querySelector('button[type="submit"]');
    if (!filename) return;
    submit.disabled = true;
    if (feedback) feedback.textContent = 'Creando archivo en tu almacenamiento privado…';
    try {
        await apiRequest('/api/v1/files/generated', {
            method: 'POST',
            body: JSON.stringify({ filename, content })
        });
        form.reset();
        if (feedback) feedback.textContent = 'Archivo creado y guardado. Puedes descargarlo desde tu lista.';
        await loadFiles();
    } catch (error) {
        if (feedback) feedback.textContent = 'No se pudo crear el archivo: ' + error.message;
    } finally {
        submit.disabled = false;
    }
});

const structuredFormat = document.getElementById('structuredArtifactFormat');
const structuredContent = document.getElementById('structuredArtifactContent');
const structuredHelp = document.getElementById('structuredArtifactHelp');

function updateStructuredArtifactHelp() {
    if (!structuredFormat || !structuredContent || !structuredHelp) return;
    const format = structuredFormat.value;
    const examples = {
        docx: ['Escribe el documento en Markdown…', 'Word acepta texto, encabezados #, ##, ### y listas con guiones.'],
        pdf: ['Escribe el contenido del PDF en Markdown…', 'PDF acepta texto, encabezados #, ##, ### y listas con guiones.'],
        xlsx: ['[["Nombre","Edad"],["Ana","32"],["Luis","28"]]', 'Excel requiere una matriz JSON: cada fila es una lista de celdas. Las celdas se guardan como texto para evitar fórmulas maliciosas.'],
        zip: ['[{"filename":"README.md","content":"Hola"},{"filename":"config.json","content":"{}"}]', 'ZIP requiere una lista JSON de archivos, cada uno con filename y content. No se admiten rutas ni subdirectorios.']
    };
    structuredContent.placeholder = examples[format][0];
    structuredHelp.textContent = examples[format][1];
    structuredContent.required = true;
}

structuredFormat?.addEventListener('change', updateStructuredArtifactHelp);
updateStructuredArtifactHelp();

document.getElementById('structuredArtifactForm')?.addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const format = String(data.get('format') || 'docx');
    const filename = String(data.get('filename') || '').trim();
    const raw = String(data.get('content') || '');
    const feedback = document.getElementById('structuredArtifactFeedback');
    const submit = form.querySelector('button[type="submit"]');
    if (!filename || !raw.trim()) return;
    const payload = {
        format,
        filename,
        title: String(data.get('title') || '').trim() || null
    };
    try {
        if (format === 'docx' || format === 'pdf') payload.content = raw;
        else if (format === 'xlsx') payload.rows = JSON.parse(raw);
        else if (format === 'zip') payload.files = JSON.parse(raw);
    } catch (error) {
        if (feedback) feedback.textContent = 'El contenido no es JSON válido: ' + error.message;
        return;
    }
    submit.disabled = true;
    if (feedback) feedback.textContent = 'Generando archivo…';
    try {
        const result = await apiRequest('/api/v1/files/generated/structured', {
            method: 'POST',
            body: JSON.stringify(payload)
        });
        if (feedback) feedback.textContent = result.name + ' creado y guardado en tu espacio privado.';
        form.reset();
        updateStructuredArtifactHelp();
        await loadFiles();
    } catch (error) {
        if (feedback) feedback.textContent = 'No se pudo generar el archivo: ' + error.message;
    } finally {
        submit.disabled = false;
    }
});
document.getElementById('refreshFiles')?.addEventListener('click', loadFiles);

async function reviewAgentRepository(repository) {
    try {
        const report = await apiRequest('/api/v1/agents/catalog/review?repo=' + encodeURIComponent(repository));
        const checks = (report.checks || []).map(item => item.id + ': ' + item.status + ' — ' + item.detail).join('\\n');
        const pin = report.pinned_commit_sha || 'No verificado';
        let supply = null;
        let securityScan = null;
        let staticScan = null;
        if (report.commit_pin_verified) {
            supply = await apiRequest(
                '/api/v1/agents/catalog/supply-chain?repo=' + encodeURIComponent(repository) +
                '&commit_sha=' + encodeURIComponent(pin)
            );
            securityScan = await apiRequest(
                '/api/v1/agents/catalog/security-scan?repo=' + encodeURIComponent(repository) +
                '&commit_sha=' + encodeURIComponent(pin)
            );
            try {
                staticScan = await apiRequest(
                    '/api/v1/agents/catalog/static-scan?repo=' + encodeURIComponent(repository) +
                    '&commit_sha=' + encodeURIComponent(pin)
                );
            } catch (scanError) {
                staticScan = { scan_status: 'unavailable', risk_level: 'not_assessed', error: scanError.message };
            }
        }
        const staticSummary = staticScan?.scan_status === 'unavailable'
            ? 'Análisis estático no disponible: ' + (staticScan.error || 'sin detalles')
            : staticScan
                ? 'Análisis estático: ' + staticScan.risk_level + ' · ' + staticScan.finding_count +
                    ' hallazgos · ' + staticScan.source_files_inspected + ' archivos inspeccionados' +
                    (staticScan.findings?.length ? '\\n' + staticScan.findings.slice(0, 20).map(item =>
                        item.path + (item.line ? ':' + item.line : '') + ' · ' + item.rule + ' (' + item.severity + ')'
                    ).join('\\n') : '')
                : 'Análisis estático no ejecutado.';
        const vulnerabilitySummary = !securityScan
            ? 'Consulta OSV no ejecutada.'
            : securityScan.scan_status === 'unavailable'
                ? 'La consulta de vulnerabilidades no está disponible; no se puede interpretar como resultado limpio.'
                : securityScan.vulnerable_packages?.length
                    ? securityScan.vulnerable_packages.map(item =>
                        item.package + '@' + item.version + ': ' +
                        item.vulnerabilities.map(vulnerability => vulnerability.id).join(', ')
                    ).join('\\n') + (securityScan.scan_status === 'partial'
                        ? '\\nResultado parcial: puede haber vulnerabilidades adicionales no consultadas.' : '')
                    : securityScan.scan_status === 'partial'
                        ? 'Consulta OSV parcial; no se puede interpretar como resultado limpio.'
                        : (securityScan.dependency_count
                            ? 'Sin avisos OSV devueltos para las versiones exactas consultadas.'
                            : 'No se detectaron versiones exactas compatibles en los lockfiles admitidos.');
        window.alert(
            'Revisión preliminar de ' + repository +
            '\\nEstado: ' + report.review_status +
            '\\nCommit fijado: ' + pin +
            '\\nInstalación habilitada: no' +
            (supply ? '\\nManifiestos: ' + supply.manifest_count +
                '\\nScripts ejecutables: ' + supply.executable_script_count +
                '\\nWorkflows CI: ' + supply.workflow_count +
                '\\nAvisos de cadena de suministro: ' + (supply.warnings.join(', ') || 'ninguno') : '') +
            (securityScan ? '\\nSBOM CycloneDX: ' + securityScan.dependency_count + ' dependencias exactas' +
                '\\nConsulta OSV: ' + securityScan.scan_status +
                '\\nPaquetes con vulnerabilidades: ' + securityScan.vulnerable_package_count +
                '\\n' + vulnerabilitySummary : '') +
            '\\n' + staticSummary +
            '\\n\\n' + checks +
            '\\n\\nEl análisis solo cubre versiones exactas detectadas en lockfiles compatibles. No es una auditoría completa ni autoriza instalación.'
        );
        if (currentUser?.role !== 'admin' || !report.commit_pin_verified) return;
        const decision = window.prompt(
            'Guardar decisión para el commit ' + pin + ':\\n' +
            'review_required = pendiente\\nblocked = bloqueado\\napproved_for_sandbox = apto para revisión en sandbox\\n\\nEscribe una de las tres opciones:',
            'review_required'
        );
        if (!['review_required', 'blocked', 'approved_for_sandbox'].includes(decision)) return;
        const notes = window.prompt('Notas de revisión (no incluyas secretos):', '') || '';
        await apiRequest('/api/v1/agents/reviews', {
            method: 'POST',
            body: JSON.stringify({
                repository,
                commit_sha: pin,
                decision,
                license_id: report.license || 'NO_DECLARED_LICENSE',
                review_notes: notes
            })
        });
        await loadAgentReviews();
        window.alert('Decisión guardada. La instalación y ejecución siguen desactivadas.');
    } catch (error) {
        window.alert('No se pudo completar la revisión: ' + error.message);
    }
}

async function loadAgentReviews() {
    const container = document.getElementById('agentReviewRegistry');
    if (!container || currentUser?.role !== 'admin') return;
    try {
        const data = await apiRequest('/api/v1/agents/reviews?limit=100');
        container.replaceChildren();
        if (!data.reviews?.length) {
            addEmptyState(container, 'Todavía no hay revisiones registradas.');
            return;
        }
        data.reviews.forEach(review => {
            const row = document.createElement('article');
            row.className = 'template-admin-row';
            const info = document.createElement('div');
            const title = document.createElement('b');
            title.textContent = review.repository;
            const meta = document.createElement('small');
            meta.textContent = review.decision + ' · ' + review.license_id + ' · ' + review.commit_sha.slice(0, 12);
            const notes = document.createElement('small');
            notes.textContent = review.review_notes || 'Sin notas';
            info.append(title, meta, notes);
            const link = document.createElement('a');
            link.href = 'https://github.com/' + encodeURIComponent(review.repository).replace('%2F', '/') +
                '/commit/' + encodeURIComponent(review.commit_sha);
            link.target = '_blank';
            link.rel = 'noopener noreferrer';
            link.textContent = 'Ver commit';
            row.append(info, link);
            container.appendChild(row);
        });
    } catch (error) {
        addEmptyState(container, 'No se pudieron cargar las revisiones: ' + error.message);
    }
}

function renderAgentCards(container, items) {
    container.replaceChildren();
    if (!items?.length) {
        addEmptyState(container, 'No hay proyectos que mostrar.');
        return;
    }
    items.forEach(item => {
        const card = document.createElement('article');
        card.className = 'agent-card';
        const title = document.createElement('a');
        title.href = item.url || '#';
        title.target = '_blank';
        title.rel = 'noopener noreferrer';
        title.textContent = item.name || 'Repositorio sin nombre';
        const description = document.createElement('p');
        description.textContent = item.description || 'Sin descripción disponible.';
        const metadata = document.createElement('small');
        metadata.textContent = [
            '★ ' + (item.stars ?? 0),
            'Licencia: ' + (item.license || 'No declarada'),
            item.language || 'Lenguaje no declarado',
            item.last_push ? 'Último push: ' + new Date(item.last_push).toLocaleDateString() : 'Actividad no disponible'
        ].join(' · ');
        const status = document.createElement('span');
        status.className = 'agent-review-status';
        status.textContent = item.archived ? 'Bloqueado · archivado' : 'Pendiente de revisión de seguridad';
        const note = document.createElement('small');
        note.textContent = 'Instalación: desactivada';
        card.append(title, description, metadata, status, note);
        if (currentUser?.role === 'admin' && item.name && !item.archived) {
            const review = document.createElement('button');
            review.type = 'button';
            review.className = 'small-action';
            review.textContent = 'Evaluar repositorio';
            review.addEventListener('click', () => reviewAgentRepository(item.name));
            card.appendChild(review);
        }
        container.appendChild(card);
    });
}

async function loadAgents() {
    const shortlist = document.getElementById('agentShortlist');
    if (!shortlist || !currentUser) return;
    addEmptyState(shortlist, 'Consultando proyectos conocidos…');
    try {
        const data = await apiRequest('/api/v1/agents/catalog/shortlist');
        renderAgentCards(shortlist, data.results || []);
        if (currentUser?.role === 'admin') await loadAgentReviews();
    } catch (error) {
        addEmptyState(shortlist, 'No se pudo cargar el catálogo: ' + error.message);
    }
}

async function searchAgentCatalog(query) {
    const results = document.getElementById('agentSearchResults');
    if (!results) return;
    addEmptyState(results, 'Buscando en GitHub…');
    try {
        const data = await apiRequest('/api/v1/agents/catalog/search?q=' + encodeURIComponent(query));
        renderAgentCards(results, data.results || []);
    } catch (error) {
        addEmptyState(results, 'No se pudo completar la búsqueda: ' + error.message);
    }
}

async function loadCodeScaffolds() {
    const container = document.getElementById('codeScaffoldCatalog');
    if (!container) return;
    try {
        const data = await apiRequest('/api/v1/files/scaffolds');
        container.replaceChildren();
        (data.templates || []).forEach(template => {
            const row = document.createElement('article');
            row.className = 'template-admin-row';
            const info = document.createElement('div');
            const title = document.createElement('b');
            title.textContent = template.name;
            const description = document.createElement('small');
            description.textContent = template.description;
            info.append(title, description);
            const state = document.createElement('small');
            state.textContent = 'Generación de archivos · ejecución desactivada';
            row.append(info, state);
            container.appendChild(row);
        });
    } catch (error) {
        addEmptyState(container, 'No se pudieron cargar las plantillas: ' + error.message);
    }
}

document.getElementById('codeScaffoldForm')?.addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const feedback = document.getElementById('codeScaffoldFeedback');
    const button = form.querySelector('button[type="submit"]');
    button.disabled = true;
    feedback.textContent = 'Generando estructura del proyecto…';
    try {
        const result = await apiRequest('/api/v1/files/scaffolds', {
            method: 'POST',
            body: JSON.stringify({
                template_id: data.get('template_id'),
                project_name: data.get('project_name'),
                description: data.get('description') || ''
            })
        });
        feedback.textContent = result.name + ' creado (' + result.file_count +
            ' archivos). Se ha guardado en tu espacio privado.';
        const link = document.createElement('a');
        link.href = result.download_url;
        link.className = 'secondary-action';
        link.textContent = 'Descargar proyecto ZIP';
        link.style.display = 'inline-flex';
        link.style.marginTop = '10px';
        feedback.appendChild(document.createTextNode(' '));
        feedback.appendChild(link);
        await loadFiles();
    } catch (error) {
        feedback.textContent = 'No se pudo generar el proyecto: ' + error.message;
    } finally {
        button.disabled = false;
    }
});

async function runWebResearch(query, language) {
    const results = document.getElementById('webResearchResults');
    const feedback = document.getElementById('webResearchFeedback');
    if (!results) return;
    addEmptyState(results, 'Buscando fuentes…');
    if (feedback) feedback.textContent = '';
    try {
        const data = await apiRequest(
            '/api/v1/research/search?q=' + encodeURIComponent(query) +
            '&language=' + encodeURIComponent(language) + '&limit=10'
        );
        results.replaceChildren();
        if (!data.results?.length) addEmptyState(results, 'No se encontraron resultados para esta consulta.');
        data.results.forEach((result, index) => {
            const row = document.createElement('article');
            row.className = 'research-result';
            const title = document.createElement('a');
            title.href = result.url;
            title.target = '_blank';
            title.rel = 'noopener noreferrer';
            title.textContent = (index + 1) + '. ' + result.title;
            const snippet = document.createElement('p');
            snippet.textContent = result.content || 'Sin resumen disponible.';
            const meta = document.createElement('small');
            meta.textContent = [result.engine, result.category, result.published_date].filter(Boolean).join(' · ') || 'Fuente externa';
            row.append(title, snippet, meta);
            results.appendChild(row);
        });
        if (feedback) feedback.textContent = data.result_count + ' resultados · Motor: ' + data.engine;
    } catch (error) {
        addEmptyState(results, 'No se pudo completar la búsqueda: ' + error.message);
        if (feedback) feedback.textContent = 'Comprueba que SearXNG esté configurado y disponible.';
    }
}

document.getElementById('webResearchForm')?.addEventListener('submit', event => {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const query = String(data.get('query') || '').trim();
    if (query.length >= 2) runWebResearch(query, String(data.get('language') || 'es-ES'));
});

document.getElementById('agentSearchForm')?.addEventListener('submit', event => {
    event.preventDefault();
    const query = String(new FormData(event.currentTarget).get('query') || '').trim();
    if (query.length >= 2) searchAgentCatalog(query);
});
document.getElementById('refreshAgents')?.addEventListener('click', loadAgents);

async function loadIntegrationWorkspace() {
    const connectionsEl = document.getElementById('integrationConnections');
    const credentialsEl = document.getElementById('integrationCredentials');
    if (!connectionsEl || !credentialsEl || !currentUser) return;
    try {
        const [connectionData, credentialData] = await Promise.all([
            apiRequest('/api/v1/integrations/connections'),
            apiRequest('/api/v1/auth/credentials')
        ]);
        connectionsEl.replaceChildren();
        const connections = connectionData.connections || [];
        if (!connections.length) {
            addEmptyState(connectionsEl, 'Todavía no tienes conexiones externas.');
        } else {
            connections.forEach(connection => {
                const card = document.createElement('article');
                card.className = 'integration-item';
                const title = document.createElement('b');
                title.textContent = connection.label + ' · ' + connection.external_username;
                const meta = document.createElement('small');
                meta.textContent = 'GitHub · ' + connection.status + ' · Permisos: ' +
                    ((connection.scopes || []).join(', ') || 'no declarados');
                const actions = document.createElement('div');
                actions.className = 'integration-actions';
                const repos = document.createElement('button');
                repos.type = 'button';
                repos.className = 'secondary-action';
                repos.textContent = 'Ver repositorios';
                repos.disabled = connection.status !== 'active';
                repos.addEventListener('click', () => loadGitHubRepositories(connection.id));
                const disconnect = document.createElement('button');
                disconnect.type = 'button';
                disconnect.className = 'secondary-action';
                disconnect.textContent = 'Desconectar';
                disconnect.disabled = connection.status !== 'active';
                disconnect.addEventListener('click', () => disconnectIntegration(connection.id));
                actions.append(repos, disconnect);
                card.append(title, meta, actions);
                connectionsEl.appendChild(card);
            });
        }

        credentialsEl.replaceChildren();
        const credentials = credentialData.credentials || [];
        if (!credentials.length) {
            addEmptyState(credentialsEl, 'No hay credenciales guardadas.');
        } else {
            credentials.forEach(credential => {
                const card = document.createElement('article');
                card.className = 'integration-item';
                const title = document.createElement('b');
                title.textContent = credential.label + ' · ' + credential.provider;
                const meta = document.createElement('small');
                meta.textContent = credential.is_active
                    ? 'Activa · termina en ' + (credential.masked_suffix || '••••')
                    : 'Revocada';
                const actions = document.createElement('div');
                actions.className = 'integration-actions';
                if (credential.provider === 'github' && credential.is_active) {
                    const connect = document.createElement('button');
                    connect.type = 'button';
                    connect.className = 'secondary-action';
                    connect.textContent = 'Conectar';
                    connect.addEventListener('click', () => connectGithubCredential(credential.id, credential.label));
                    actions.appendChild(connect);
                    const revoke = document.createElement('button');
                    revoke.type = 'button';
                    revoke.className = 'secondary-action';
                    revoke.textContent = 'Revocar clave';
                    revoke.addEventListener('click', () => revokeIntegrationCredential(credential.id));
                    actions.appendChild(revoke);
                }
                card.append(title, meta, actions);
                credentialsEl.appendChild(card);
            });
        }
    } catch (error) {
        addEmptyState(connectionsEl, 'No se pudieron cargar las conexiones: ' + error.message);
        addEmptyState(credentialsEl, 'No se pudieron cargar las credenciales.');
    }
}

async function githubOperationHeaders(operation, connectionId, payload) {
    const canonicalPayload = { ...payload };
    delete canonicalPayload.confirm;
    const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(JSON.stringify(canonicalPayload)));
    const fingerprint = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('');
    const storageKey = 'clourithai_github_operation_' + operation + '_' + connectionId + '_' + fingerprint;
    let key = null;
    try { key = sessionStorage.getItem(storageKey); } catch (_) {}
    if (!key) {
        key = crypto.randomUUID();
        try { sessionStorage.setItem(storageKey, key); } catch (_) {}
    }
    return { headers: { 'Idempotency-Key': key }, storageKey, key };
}

function clearGithubOperationKey(operation) {
    if (!operation?.storageKey) return;
    try {
        if (sessionStorage.getItem(operation.storageKey) === operation.key) {
            sessionStorage.removeItem(operation.storageKey);
        }
    } catch (_) {}
}

async function connectGithubCredential(credentialId, label) {
    const feedback = document.getElementById('githubConnectFeedback');
    try {
        await apiRequest('/api/v1/integrations/github/connect', {
            method: 'POST',
            body: JSON.stringify({ credential_id: credentialId, label })
        });
        if (feedback) feedback.textContent = 'GitHub conectado correctamente. Las escrituras requieren permisos del token y confirmación.';
        await loadIntegrationWorkspace();
    } catch (error) {
        if (feedback) feedback.textContent = 'No se pudo conectar GitHub: ' + error.message;
    }
}

async function createGithubBranch(connectionId, repository) {
    const branchName = window.prompt('Nombre de la nueva rama:');
    if (!branchName?.trim()) return;
    const base = window.prompt('Crear desde la rama:', 'main');
    if (!base?.trim()) return;
    const approved = window.confirm(
        'Vas a crear la rama ' + branchName + ' en ' + repository +
        '\\nPartiendo de: ' + base +
        '\\n\\nEsta acción modificará el repositorio en GitHub. ¿Continuar?'
    );
    if (!approved) return;
    try {
        const payload = { repository, branch: branchName.trim(), base: base.trim(), confirm: true };
        const operationHeaders = await githubOperationHeaders('branch.create', connectionId, payload);
        const result = await apiRequest('/api/v1/integrations/' + encodeURIComponent(connectionId) + '/github/branches', {
            method: 'POST',
            headers: operationHeaders.headers,
            body: JSON.stringify(payload)
        });
        clearGithubOperationKey(operationHeaders);
        window.alert('Rama creada: ' + result.branch + '\\nCommit base: ' + result.sha);
    } catch (error) {
        window.alert('No se pudo crear la rama: ' + error.message);
    }
}

async function createGithubPullRequest(connectionId, repository) {
    const head = window.prompt('Rama de origen (head), por ejemplo feature/mi-cambio:');
    if (!head?.trim()) return;
    const base = window.prompt('Rama de destino (base):', 'main');
    if (!base?.trim()) return;
    const title = window.prompt('Título del pull request:');
    if (!title?.trim()) return;
    const body = window.prompt('Descripción del pull request (opcional):', '') || '';
    const approved = window.confirm(
        'Vas a crear un pull request en ' + repository +
        '\\nDe: ' + head + '\\nHacia: ' + base +
        '\\n\\nEsta acción será visible en GitHub. ¿Continuar?'
    );
    if (!approved) return;
    try {
        const payload = { repository, title: title.trim(), head: head.trim(), base: base.trim(), body, confirm: true };
        const operationHeaders = await githubOperationHeaders('pull_request.create', connectionId, payload);
        const result = await apiRequest('/api/v1/integrations/' + encodeURIComponent(connectionId) + '/github/pull-requests', {
            method: 'POST',
            headers: operationHeaders,
            body: JSON.stringify(payload)
        });
        clearGithubOperationKey(operationHeaders);
        window.alert('Pull request creado: #' + result.number + '\\n' + result.url);
    } catch (error) {
        window.alert('No se pudo crear el pull request: ' + error.message);
    }
}

async function commitGithubFile(connectionId, repository) {
    const path = window.prompt('Ruta del archivo dentro del repositorio (por ejemplo src/app.py):');
    if (!path?.trim()) return;
    const branch = window.prompt('Rama donde guardar el commit:', 'main');
    if (!branch?.trim()) return;
    const message = window.prompt('Mensaje del commit:');
    if (!message?.trim()) return;
    const content = window.prompt('Contenido de texto completo del archivo:');
    if (content === null) return;
    if (content.length > 100000) {
        window.alert('El contenido supera el límite de 100.000 caracteres.');
        return;
    }
    const approved = window.confirm(
        'Vas a crear o reemplazar ' + path + ' en ' + repository +
        '\\nRama: ' + branch +
        '\\nMensaje: ' + message +
        '\\n\\nEsta acción escribirá contenido en GitHub y creará un commit. ¿Continuar?'
    );
    if (!approved) return;
    try {
        const payload = {
            repository, path: path.trim(), content, message: message.trim(),
            branch: branch.trim(), confirm: true
        };
        const operationHeaders = await githubOperationHeaders('file.commit', connectionId, payload);
        const result = await apiRequest('/api/v1/integrations/' + encodeURIComponent(connectionId) + '/github/files', {
            method: 'POST',
            headers: operationHeaders,
            body: JSON.stringify(payload)
        });
        clearGithubOperationKey(operationHeaders);
        window.alert('Commit creado: ' + result.commit_sha + '\\n' + result.commit_url);
    } catch (error) {
        window.alert('No se pudo crear el commit: ' + error.message);
    }
}

async function loadGitHubRepositories(connectionId) {
    const container = document.getElementById('githubRepositories');
    addEmptyState(container, 'Consultando repositorios de GitHub…');
    try {
        const data = await apiRequest('/api/v1/integrations/' + encodeURIComponent(connectionId) + '/github/repos');
        container.replaceChildren();
        if (!data.repositories?.length) {
            addEmptyState(container, 'No se encontraron repositorios en esta página.');
            return;
        }
        data.repositories.forEach(repository => {
            const row = document.createElement('div');
            row.className = 'integration-item';
            const link = document.createElement('a');
            link.href = repository.url;
            link.target = '_blank';
            link.rel = 'noopener noreferrer';
            link.textContent = repository.full_name || repository.name || 'Repositorio';
            const meta = document.createElement('small');
            meta.textContent = (repository.private ? 'Privado' : 'Público') +
                (repository.archived ? ' · Archivado' : '') +
                (repository.description ? ' · ' + repository.description : '');
            const actions = document.createElement('div');
            actions.className = 'integration-actions';
            const pullRequest = document.createElement('button');
            pullRequest.type = 'button';
            pullRequest.className = 'small-action';
            pullRequest.textContent = 'Crear pull request';
            pullRequest.disabled = repository.archived;
            pullRequest.addEventListener('click', () => createGithubPullRequest(connectionId, repository.full_name));
            const createBranch = document.createElement('button');
            createBranch.type = 'button';
            createBranch.className = 'small-action';
            createBranch.textContent = 'Crear rama';
            createBranch.disabled = repository.archived;
            createBranch.addEventListener('click', () => createGithubBranch(connectionId, repository.full_name));
            const commitFile = document.createElement('button');
            commitFile.type = 'button';
            commitFile.className = 'small-action';
            commitFile.textContent = 'Crear commit de archivo';
            commitFile.disabled = repository.archived;
            commitFile.addEventListener('click', () => commitGithubFile(connectionId, repository.full_name));
            actions.appendChild(createBranch);
            actions.appendChild(pullRequest);
            actions.appendChild(commitFile);
            row.append(link, meta, actions);
            container.appendChild(row);
        });
    } catch (error) {
        addEmptyState(container, 'No se pudieron consultar los repositorios: ' + error.message);
    }
}

async function disconnectIntegration(connectionId) {
    if (!window.confirm('¿Desconectar esta cuenta de GitHub? La credencial guardada no se eliminará.')) return;
    try {
        await apiRequest('/api/v1/integrations/connections/' + encodeURIComponent(connectionId), { method: 'DELETE' });
        await loadIntegrationWorkspace();
        addEmptyState(document.getElementById('githubRepositories'), 'Conexión desconectada.');
    } catch (error) {
        window.alert('No se pudo desconectar: ' + error.message);
    }
}

async function revokeIntegrationCredential(credentialId) {
    if (!window.confirm('¿Revocar esta credencial? Las conexiones que dependan de ella también quedarán revocadas.')) return;
    try {
        await apiRequest('/api/v1/auth/credentials/' + encodeURIComponent(credentialId), { method: 'DELETE' });
        await loadIntegrationWorkspace();
    } catch (error) {
        window.alert('No se pudo revocar la credencial: ' + error.message);
    }
}

const githubConnectForm = document.getElementById('githubConnectForm');
githubConnectForm?.addEventListener('submit', async event => {
    event.preventDefault();
    const formData = new FormData(githubConnectForm);
    const label = String(formData.get('label') || '').trim();
    const apiKey = String(formData.get('api_key') || '');
    const feedback = document.getElementById('githubConnectFeedback');
    const submit = githubConnectForm.querySelector('button[type="submit"]');
    if (!label || !apiKey) return;
    submit.disabled = true;
    if (feedback) feedback.textContent = 'Guardando credencial cifrada y verificando GitHub…';
    try {
        const credential = await apiRequest('/api/v1/auth/credentials', {
            method: 'POST',
            body: JSON.stringify({ provider: 'github', label, api_key: apiKey })
        });
        githubConnectForm.querySelector('[name="api_key"]').value = '';
        await connectGithubCredential(credential.id, label);
        await loadIntegrationWorkspace();
    } catch (error) {
        if (feedback) feedback.textContent = 'No se pudo guardar o conectar la credencial: ' + error.message;
    } finally {
        submit.disabled = false;
    }
});
document.getElementById('refreshIntegrations')?.addEventListener('click', loadIntegrationWorkspace);

document.getElementById('collaborationMode')?.addEventListener('change', event => {
    const reviewerField = document.getElementById('reviewerModelField');
    const advisorField = document.getElementById('advisorModelField');
    reviewerField?.classList.toggle('hidden', event.target.value === 'direct');
    advisorField?.classList.toggle('hidden', !['council', 'planner'].includes(event.target.value));
    if (event.target.value !== 'direct') loadCollaborationModels();
});
document.getElementById('collaborationAdvisorModel')?.addEventListener('change', () => {
    const primaryValue = document.getElementById('collaborationPrimaryModel')?.value;
    const reviewerValue = document.getElementById('collaborationReviewerModel')?.value;
    const advisor = document.getElementById('collaborationAdvisorModel');
    if (advisor && [primaryValue, reviewerValue].includes(advisor.value)) {
        const alternative = [...advisor.options].find(option => option.value && ![primaryValue, reviewerValue].includes(option.value));
        if (alternative) advisor.value = alternative.value;
    }
});

document.getElementById('collaborationReviewerModel')?.addEventListener('change', () => {
    const primaryValue = document.getElementById('collaborationPrimaryModel')?.value;
    const reviewerValue = document.getElementById('collaborationReviewerModel')?.value;
    const advisor = document.getElementById('collaborationAdvisorModel');
    if (advisor && [primaryValue, reviewerValue].includes(advisor.value)) {
        const alternative = [...advisor.options].find(option => option.value && ![primaryValue, reviewerValue].includes(option.value));
        if (alternative) advisor.value = alternative.value;
    }
});

document.getElementById('collaborationPrimaryModel')?.addEventListener('change', () => {
    const primaryValue = document.getElementById('collaborationPrimaryModel').value;
    const reviewer = document.getElementById('collaborationReviewerModel');
    const advisor = document.getElementById('collaborationAdvisorModel');
    if (reviewer && reviewer.value === primaryValue) {
        const alternative = [...reviewer.options].find(option => option.value && option.value !== primaryValue);
        if (alternative) reviewer.value = alternative.value;
    }
    if (advisor && [primaryValue, reviewer?.value].includes(advisor.value)) {
        const alternative = [...advisor.options].find(option => option.value && ![primaryValue, reviewer?.value].includes(option.value));
        if (alternative) advisor.value = alternative.value;
    }
});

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
    loadConversationHistory();
    chatInput.focus();
});

restoreSession();


// ---------- Private workspace navigation and module API ----------
async function apiRequest(path, options = {}) {
    const method = (options.method || 'GET').toUpperCase();
    const headers = { 'Accept': 'application/json', ...(options.headers || {}) };
    if (options.body && !(options.body instanceof FormData) && !headers['Content-Type']) headers['Content-Type'] = 'application/json';
    if (!['GET', 'HEAD', 'OPTIONS'].includes(method) && csrfToken) {
        headers['X-CSRF-Token'] = csrfToken;
    }
    const response = await fetch(path, {
        ...options,
        method,
        headers,
        credentials: 'same-origin'
    });
    try {
        return await parseResponse(response);
    } catch (error) {
        if (error.status === 401) showLogin('Tu sesión ha caducado. Inicia sesión de nuevo.');
        throw error;
    }
}


let imageStudioRefreshTimer = null;

async function loadImageModels() {
    const select = document.getElementById('imageModelSelect');
    if (!select) return [];
    const previous = select.value;
    try {
        const data = await apiRequest('/api/v1/images/models');
        select.replaceChildren();
        const placeholder = document.createElement('option');
        placeholder.value = '';
        placeholder.textContent = data.models?.length ? 'Selecciona un modelo…' : 'No tienes modelos autorizados';
        select.append(placeholder);
        (data.models || []).forEach(model => {
            const option = document.createElement('option');
            option.value = model.id;
            option.textContent = model.display_name;
            select.append(option);
        });
        if ((data.models || []).some(model => model.id === previous)) select.value = previous;
        return data.models || [];
    } catch (error) {
        select.replaceChildren();
        const option = document.createElement('option');
        option.value = '';
        option.textContent = 'No se pudieron cargar los modelos';
        select.append(option);
        return [];
    }
}

function imageJobLabel(job) {
    const labels = {
        queued: 'En cola',
        running: 'Generando',
        completed: 'Completada',
        failed: 'Error',
        cancelled: 'Cancelada'
    };
    return labels[job.status] || job.status;
}

async function loadImageGallery() {
    const gallery = document.getElementById('imageGallery');
    const empty = document.getElementById('imageGalleryEmpty');
    if (!gallery) return;
    try {
        const data = await apiRequest('/api/v1/images/jobs');
        gallery.replaceChildren();
        const jobs = data.jobs || [];
        if (empty) empty.hidden = jobs.length > 0;
        jobs.forEach(job => {
            const card = document.createElement('article');
            card.className = 'image-job-card';
            const header = document.createElement('div');
            header.className = 'image-job-head';
            const status = document.createElement('strong');
            status.textContent = imageJobLabel(job);
            const progress = document.createElement('span');
            progress.textContent = job.progress_percent + '%';
            header.append(status, progress);
            card.append(header);
            const progressTrack = document.createElement('div');
            progressTrack.className = 'image-job-progress';
            progressTrack.setAttribute('role', 'progressbar');
            progressTrack.setAttribute('aria-valuemin', '0');
            progressTrack.setAttribute('aria-valuemax', '100');
            progressTrack.setAttribute('aria-valuenow', String(Math.max(0, Math.min(100, Number(job.progress_percent) || 0))));
            const progressFill = document.createElement('span');
            progressFill.style.width = Math.max(0, Math.min(100, Number(job.progress_percent) || 0)) + '%';
            progressTrack.append(progressFill);
            card.append(progressTrack);
            if (job.status === 'completed' && job.has_output) {
                const preview = document.createElement('img');
                preview.className = 'image-job-preview';
                preview.alt = job.prompt;
                preview.loading = 'lazy';
                preview.src = '/api/v1/images/jobs/' + encodeURIComponent(job.id) + '/download';
                card.append(preview);
                const download = document.createElement('a');
                download.className = 'secondary-action image-job-download';
                download.href = preview.src;
                download.textContent = 'Descargar PNG';
                download.setAttribute('download', 'clourithai-' + job.id + '.png');
                card.append(download);
            } else {
                const detail = document.createElement('p');
                detail.className = 'image-job-detail';
                detail.textContent = job.status === 'failed'
                    ? 'No se pudo completar: ' + (job.error_code || 'error del motor')
                    : (job.progress_stage || 'Esperando al worker');
                card.append(detail);
                if (job.status === 'running' && typeof job.updated_at === 'string') {
                    const lastActivity = Date.parse(job.updated_at);
                    const inactiveFor = Date.now() - lastActivity;
                    if (Number.isFinite(lastActivity) && inactiveFor > 120000) {
                        const warning = document.createElement('p');
                        warning.className = 'image-job-stale-warning';
                        warning.setAttribute('role', 'status');
                        const inactiveMinutes = Math.floor(inactiveFor / 60000);
                        warning.textContent = 'Sin actividad reciente (' + inactiveMinutes +
                            ' min). Estamos comprobando el estado. No vuelvas a enviar este trabajo.';
                        card.append(warning);
                    }
                }
            }
            const prompt = document.createElement('p');
            prompt.className = 'image-job-prompt';
            prompt.textContent = job.prompt;
            card.append(prompt);
            if (job.status === 'queued' || job.status === 'running') {
                const cancel = document.createElement('button');
                cancel.type = 'button';
                cancel.className = 'secondary-action';
                cancel.textContent = 'Cancelar';
                cancel.addEventListener('click', async () => {
                    cancel.disabled = true;
                    try {
                        await apiRequest('/api/v1/images/jobs/' + encodeURIComponent(job.id), { method: 'DELETE' });
                        await loadImageGallery();
                    } catch (error) {
                        cancel.disabled = false;
                        const detail = document.createElement('p');
                        detail.className = 'image-job-detail';
                        detail.textContent = 'No se pudo cancelar: ' + error.message;
                        card.append(detail);
                    }
                });
                card.append(cancel);
            }
            gallery.append(card);
        });
        if (jobs.some(job => job.status === 'queued' || job.status === 'running')) {
            if (imageStudioRefreshTimer) clearTimeout(imageStudioRefreshTimer);
            imageStudioRefreshTimer = setTimeout(loadImageGallery, 4000);
        } else if (imageStudioRefreshTimer) {
            clearTimeout(imageStudioRefreshTimer);
            imageStudioRefreshTimer = null;
        }
    } catch (error) {
        if (empty) {
            empty.hidden = false;
            empty.textContent = 'No se pudo cargar la galería: ' + error.message;
        }
    }
}

document.getElementById('generateImageButton')?.addEventListener('click', async () => {
    const prompt = document.getElementById('imagePrompt')?.value.trim();
    const negativePrompt = document.getElementById('imageNegativePrompt')?.value.trim() || '';
    const modelId = document.getElementById('imageModelSelect')?.value;
    const aspect = document.getElementById('imageAspect')?.value || '1:1';
    const feedback = document.getElementById('imageGenerationFeedback');
    const button = document.getElementById('generateImageButton');
    if (!prompt || !modelId) {
        if (feedback) feedback.textContent = 'Escribe una descripción y selecciona un modelo autorizado.';
        return;
    }
    const dimensions = aspect === '3:2' ? [768, 512] : aspect === '2:3' ? [512, 768] : [512, 512];
    button.disabled = true;
    if (feedback) feedback.textContent = 'Enviando el trabajo a la cola local…';
    try {
        const key = (window.crypto?.randomUUID?.() || ('img-' + Date.now() + '-' + Math.random().toString(16).slice(2)));
        const result = await apiRequest('/api/v1/images/jobs', {
            method: 'POST',
            headers: { 'Idempotency-Key': key },
            body: JSON.stringify({
                model_id: modelId,
                prompt,
                negative_prompt: negativePrompt,
                width: dimensions[0],
                height: dimensions[1],
                steps: 20
            })
        });
        if (feedback) feedback.textContent = result.job?.status === 'queued'
            ? 'Trabajo añadido a la cola local.'
            : 'Trabajo recibido.';
        document.getElementById('imagePrompt').value = '';
        await loadImageGallery();
    } catch (error) {
        if (feedback) feedback.textContent = 'No se pudo crear la imagen: ' + error.message;
    } finally {
        button.disabled = false;
        await loadImageStudioStatus();
    }
});

async function loadImageStudioStatus() {
    const state = document.getElementById('imageBackendState');
    const message = document.getElementById('imageBackendMessage');
    const provider = document.getElementById('imageBackendProvider');
    const availability = document.getElementById('imageGenerationAvailability');
    const workerAvailability = document.getElementById('imageWorkerAvailability');
    const queueAvailability = document.getElementById('imageQueueAvailability');
    const prompt = document.getElementById('imagePrompt');
    const aspect = document.getElementById('imageAspect');
    const quality = document.getElementById('imageQuality');
    const generate = document.getElementById('generateImageButton');
    if (!state || !message) return;
    state.textContent = 'Comprobando…';
    state.className = 'service-status not_configured';
    try {
        const data = await apiRequest('/api/v1/images/status');
        const adminPanel = document.getElementById('imageAdminPanel');
        if (adminPanel) adminPanel.hidden = currentUser?.role !== 'admin';
        if (currentUser?.role === 'admin') await loadImageAdminModels();
        await loadImageModels();
        await loadImageGallery();
        provider.textContent = data.provider === 'comfyui' ? 'ComfyUI local' : 'Motor local';
        message.textContent = data.message || 'Estado del motor actualizado.';
        state.textContent = data.state === 'ready' ? 'Motor conectado' :
            data.state === 'backend_unavailable' ? 'Motor no disponible' :
            data.state === 'invalid_configuration' ? 'Configuración no válida' : 'Pendiente de configuración';
        state.className = 'service-status ' + (data.available ? 'healthy' :
            data.state === 'backend_unavailable' || data.state === 'invalid_configuration' ? 'unavailable' : 'not_configured');
        availability.textContent = data.generation_enabled ? 'Disponible' : 'Pendiente de validación';
        if (workerAvailability) {
            workerAvailability.textContent = data.worker_running === true
                ? 'Activo y con bloqueo exclusivo'
                : data.worker_enabled === true ? 'Habilitado, pero no operativo' : 'Desactivado';
        }
        if (queueAvailability) {
            queueAvailability.textContent = data.queue_state === 'idle'
                ? 'Vacía'
                : data.queue_state === 'busy'
                    ? (Number(data.queue_running || 0) + ' en ejecución · ' + Number(data.queue_pending || 0) + ' pendientes')
                    : 'No disponible';
        }
        // Never enable generation based on backend reachability alone. The server
        // must explicitly expose a reviewed, enabled generation workflow.
        const enabled = data.generation_enabled === true;
        [prompt, aspect, quality, generate, document.getElementById('imageModelSelect'), document.getElementById('imageNegativePrompt')].forEach(control => { if (control) control.disabled = !enabled; });
    } catch (error) {
        state.textContent = 'No se pudo comprobar';
        state.className = 'service-status unavailable';
        message.textContent = error.status === 401
            ? 'Tu sesión ha caducado. Inicia sesión de nuevo.'
            : 'No se pudo consultar el motor local: ' + error.message;
        availability.textContent = 'No verificado';
        if (workerAvailability) workerAvailability.textContent = 'No verificado';
        if (queueAvailability) queueAvailability.textContent = 'No verificado';
        [prompt, aspect, quality, generate, document.getElementById('imageModelSelect'), document.getElementById('imageNegativePrompt')].forEach(control => { if (control) control.disabled = true; });
        if (error.status === 401) showLogin('Tu sesión ha caducado. Inicia sesión de nuevo.');
    }
}

async function loadImageAdminModels() {
    const panel = document.getElementById('imageAdminPanel');
    const list = document.getElementById('imageAdminModels');
    if (!panel || !list || currentUser?.role !== 'admin') return;
    panel.hidden = false;
    list.replaceChildren();
    const loading = document.createElement('div');
    loading.className = 'empty-state';
    loading.textContent = 'Cargando catálogo…';
    list.append(loading);
    try {
        const [data, usersData] = await Promise.all([
            apiRequest('/api/v1/images/admin/models'),
            apiRequest('/api/v1/admin/users?limit=500')
        ]);
        list.replaceChildren();
        if (!data.models?.length) {
            const empty = document.createElement('div');
            empty.className = 'empty-state';
            empty.textContent = 'Todavía no hay modelos registrados.';
            list.append(empty);
            return;
        }
        data.models.forEach(model => {
            const card = document.createElement('article');
            card.className = 'image-admin-model';
            const head = document.createElement('div');
            head.className = 'image-admin-model-head';
            const identity = document.createElement('div');
            const title = document.createElement('strong');
            title.textContent = model.display_name;
            const slug = document.createElement('div');
            slug.className = 'image-admin-model-meta';
            slug.textContent = model.slug + ' · ' + model.status + (model.enabled ? ' · activo' : ' · inactivo');
            identity.append(title, slug);
            const status = document.createElement('span');
            status.className = 'service-status ' + (model.enabled ? 'healthy' : 'not_configured');
            status.textContent = model.enabled ? 'Habilitado' : 'Deshabilitado';
            head.append(identity, status);
            const meta = document.createElement('div');
            meta.className = 'image-admin-model-meta';
            meta.textContent = 'Archivo: ' + model.checkpoint_file + ' · Licencia: ' + model.license_id +
                ' · Instalado: ' + (model.installed ? 'sí' : 'no') + ' · SHA-256: ' + model.sha256 +
                (model.source_url ? ' · Origen: ' + model.source_url : ' · Origen no indicado');
            card.append(head, meta);

            const actions = document.createElement('div');
            actions.className = 'image-admin-model-actions';
            if (!model.installed) {
                const file = document.createElement('input');
                file.type = 'file';
                file.accept = '.safetensors,application/octet-stream';
                file.setAttribute('aria-label', 'Checkpoint para ' + model.display_name);
                const upload = document.createElement('button');
                upload.type = 'button';
                upload.className = 'secondary-action';
                upload.textContent = 'Subir checkpoint';
                upload.addEventListener('click', async () => {
                    const selected = file.files?.[0];
                    if (!selected) {
                        setImageAdminFeedback('Selecciona el archivo ' + model.checkpoint_file + '.', true);
                        return;
                    }
                    if (selected.name !== model.checkpoint_file) {
                        setImageAdminFeedback('El nombre del archivo no coincide con el registrado.', true);
                        return;
                    }
                    upload.disabled = true;
                    setImageAdminFeedback('Subiendo y verificando SHA-256 y estructura safetensors. No cierres esta página…');
                    try {
                        const body = new FormData();
                        body.append('checkpoint', selected, selected.name);
                        await apiRequest('/api/v1/images/admin/models/' + encodeURIComponent(model.id) + '/upload', {
                            method: 'POST', body
                        });
                        setImageAdminFeedback('Checkpoint instalado y verificado. Revisa la licencia y aprueba el modelo.');
                        await loadImageAdminModels();
                    } catch (error) {
                        setImageAdminFeedback('No se pudo instalar el checkpoint: ' + error.message, true);
                        upload.disabled = false;
                    }
                });
                actions.append(file, upload);
            }
            if (model.installed && !model.enabled) {
                const remove = document.createElement('button');
                remove.type = 'button';
                remove.className = 'secondary-action';
                remove.textContent = 'Retirar checkpoint';
                remove.addEventListener('click', async () => {
                    if (!window.confirm('Se eliminará el archivo local de este modelo. Los trabajos activos impedirán la operación. ¿Continuar?')) return;
                    remove.disabled = true;
                    try {
                        await apiRequest('/api/v1/images/admin/models/' + encodeURIComponent(model.id) + '/checkpoint?confirm=true', { method: 'DELETE' });
                        setImageAdminFeedback('Checkpoint retirado. Puedes cargar una versión nueva con el mismo nombre.');
                        await loadImageAdminModels();
                    } catch (error) {
                        setImageAdminFeedback('No se pudo retirar el checkpoint: ' + error.message, true);
                        remove.disabled = false;
                    }
                });
                actions.append(remove);
            }
            if (model.installed && model.status !== 'ready') {
                const approve = document.createElement('button');
                approve.type = 'button';
                approve.className = 'secondary-action';
                approve.textContent = 'Aprobar modelo revisado';
                approve.addEventListener('click', async () => {
                    if (!window.confirm('Confirma que has revisado el origen y la licencia de este modelo.')) return;
                    approve.disabled = true;
                    try {
                        await apiRequest('/api/v1/images/admin/models/' + encodeURIComponent(model.id) + '/review?approved=true', { method: 'POST' });
                        setImageAdminFeedback('Modelo aprobado. Sigue deshabilitado hasta que lo actives.');
                        await loadImageAdminModels();
                    } catch (error) {
                        setImageAdminFeedback('No se pudo aprobar: ' + error.message, true);
                        approve.disabled = false;
                    }
                });
                actions.append(approve);
            }
            if (model.status === 'ready') {
                const toggle = document.createElement('button');
                toggle.type = 'button';
                toggle.className = model.enabled ? 'secondary-action' : 'primary-action';
                toggle.textContent = model.enabled ? 'Desactivar modelo' : 'Activar modelo';
                toggle.addEventListener('click', async () => {
                    const enabled = !model.enabled;
                    if (enabled && !window.confirm('Activar este modelo para que pueda asignarse a usuarios?')) return;
                    toggle.disabled = true;
                    try {
                        await apiRequest('/api/v1/images/admin/models/' + encodeURIComponent(model.id) + '/activation?enabled=' + enabled, { method: 'POST' });
                        setImageAdminFeedback(enabled ? 'Modelo activado. Aún debes conceder acceso a cada usuario.' : 'Modelo desactivado.');
                        await loadImageAdminModels();
                    } catch (error) {
                        setImageAdminFeedback('No se pudo cambiar el estado: ' + error.message, true);
                        toggle.disabled = false;
                    }
                });
                actions.append(toggle);
            }
            card.append(actions);

            if (model.enabled) {
                const grant = document.createElement('div');
                grant.className = 'image-admin-grant';
                const userLabel = document.createElement('label');
                userLabel.textContent = 'Cuenta';
                const userSelect = document.createElement('select');
                const placeholder = document.createElement('option');
                placeholder.value = '';
                placeholder.textContent = 'Selecciona un usuario';
                userSelect.append(placeholder);
                (usersData.users || []).filter(item => item.role !== 'admin').forEach(item => {
                    const option = document.createElement('option');
                    option.value = item.id;
                    option.textContent = item.username + (item.is_active ? '' : ' · desactivado');
                    option.disabled = !item.is_active;
                    userSelect.append(option);
                });
                userLabel.append(userSelect);
                const grantButton = document.createElement('button');
                grantButton.type = 'button';
                grantButton.className = 'secondary-action';
                grantButton.textContent = 'Autorizar';
                grantButton.addEventListener('click', async () => {
                    if (!userSelect.value) {
                        setImageAdminFeedback('Selecciona una cuenta para conceder acceso.', true);
                        return;
                    }
                    grantButton.disabled = true;
                    try {
                        await apiRequest('/api/v1/images/admin/models/' + encodeURIComponent(model.id) + '/grants', {
                            method: 'POST',
                            body: JSON.stringify({ user_id: userSelect.value, allowed: true, max_concurrent: 1 })
                        });
                        setImageAdminFeedback('Permiso concedido para ' + userSelect.selectedOptions[0].textContent + '.');
                    } catch (error) {
                        setImageAdminFeedback('No se pudo conceder el permiso: ' + error.message, true);
                    } finally {
                        grantButton.disabled = false;
                    }
                });
                const revokeButton = document.createElement('button');
                revokeButton.type = 'button';
                revokeButton.className = 'secondary-action';
                revokeButton.textContent = 'Revocar';
                revokeButton.addEventListener('click', async () => {
                    if (!userSelect.value) {
                        setImageAdminFeedback('Selecciona una cuenta para revocar el acceso.', true);
                        return;
                    }
                    revokeButton.disabled = true;
                    try {
                        await apiRequest('/api/v1/images/admin/models/' + encodeURIComponent(model.id) + '/grants', {
                            method: 'POST',
                            body: JSON.stringify({ user_id: userSelect.value, allowed: false, max_concurrent: 1 })
                        });
                        setImageAdminFeedback('Permiso revocado para ' + userSelect.selectedOptions[0].textContent + '.');
                    } catch (error) {
                        setImageAdminFeedback('No se pudo revocar el permiso: ' + error.message, true);
                    } finally {
                        revokeButton.disabled = false;
                    }
                });
                grant.append(userLabel, grantButton, revokeButton);
                card.append(grant);
            }
            list.append(card);
        });
    } catch (error) {
        list.replaceChildren();
        const failed = document.createElement('div');
        failed.className = 'empty-state';
        failed.textContent = 'No se pudo cargar el catálogo: ' + error.message;
        list.append(failed);
    }
}

function setImageAdminFeedback(message, isError = false) {
    const feedback = document.getElementById('imageAdminFeedback');
    if (!feedback) return;
    feedback.textContent = message;
    feedback.dataset.state = isError ? 'error' : 'success';
}

document.getElementById('imageModelRegisterForm')?.addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const values = Object.fromEntries(new FormData(form).entries());
    values.source_url = values.source_url.trim() || null;
    const button = form.querySelector('button[type="submit"]');
    button.disabled = true;
    setImageAdminFeedback('Registrando metadatos del modelo…');
    try {
        const result = await apiRequest('/api/v1/images/admin/models', {
            method: 'POST',
            body: JSON.stringify(values)
        });
        form.reset();
        setImageAdminFeedback('Modelo registrado como pendiente de revisión. Ahora puedes subir el checkpoint desde el catálogo.');
        await loadImageAdminModels();
    } catch (error) {
        setImageAdminFeedback('No se pudo registrar el modelo: ' + error.message, true);
    } finally {
        button.disabled = false;
    }
});

document.getElementById('refreshImageModels')?.addEventListener('click', loadImageAdminModels);

document.getElementById('refreshImageStudio')?.addEventListener('click', loadImageStudioStatus);

function showWorkspaceView(view) {
    if (view !== 'images' && imageStudioRefreshTimer) {
        clearTimeout(imageStudioRefreshTimer);
        imageStudioRefreshTimer = null;
    }
    if (view !== 'automations' && automationRefreshTimer) {
        clearTimeout(automationRefreshTimer);
        automationRefreshTimer = null;
    }
    document.querySelector('.content-grid').classList.toggle('hidden', view !== 'home');
    document.querySelectorAll('.module-view').forEach(section => {
        section.classList.toggle('hidden', section.id !== view + 'View');
    });
    document.querySelectorAll('.main-nav [data-view]').forEach(link => {
        link.classList.toggle('active', link.dataset.view === view);
    });
    const labels = { home: 'Inicio', images: 'Estudio de imágenes', projects: 'Proyectos', calendar: 'Calendario', automations: 'Automatizaciones', admin: 'Administración', models: 'Modelos', integrations: 'Conexiones', agents: 'Agentes', research: 'Investigación web', code: 'Code Studio', files: 'Archivos' };
    document.querySelector('.breadcrumb b').textContent = labels[view] || 'Inicio';
    if (view === 'projects') loadProjects();
    if (view === 'calendar') loadCalendar();
    if (view === 'automations') loadAutomations();
    if (view === 'admin' && currentUser?.role === 'admin') { loadAdminWorkspace(); loadCoolifyAdminWorkspace(); }
    if (view === 'models' && currentUser?.role === 'admin') loadModelHub();
    if (view === 'integrations') loadIntegrationWorkspace();
    if (view === 'agents') loadAgents();
    if (view === 'code') loadProjectWorkspace();
    if (view === 'code') loadCodeScaffolds();
    if (view === 'files') loadFiles();
    if (view === 'images') { loadImageStudioStatus(); loadImageGallery(); }
}

document.querySelectorAll('.main-nav [data-view]').forEach(link => {
    link.addEventListener('click', event => {
        event.preventDefault();
        const view = link.dataset.view;
        if (view === 'admin' && currentUser?.role !== 'admin') return;
        showWorkspaceView(view);
    });
});

const projectsList = document.getElementById('projectsList');
const projectDetail = document.getElementById('projectDetail');
const createProjectForm = document.getElementById('createProjectForm');
const createTaskForm = document.getElementById('createTaskForm');
let selectedProjectId = null;
let draggedTask = null;
let calendarMonth = new Date();
let selectedTaskForAutomation = null;
let automationRefreshTimer = null;

function addEmptyState(container, message) {
    container.replaceChildren();
    const empty = document.createElement('div');
    empty.className = 'empty-state';
    empty.textContent = message;
    container.appendChild(empty);
}

async function loadProjectWorkspace() {
    const select = document.getElementById('workspaceProjectSelect');
    if (!select) return;
    try {
        const data = await apiRequest('/api/v1/projects');
        const current = select.value;
        select.replaceChildren();
        const placeholder = document.createElement('option');
        placeholder.value = '';
        placeholder.textContent = 'Selecciona un proyecto…';
        select.appendChild(placeholder);
        (data.projects || []).filter(project => project.status !== 'archived').forEach(project => {
            const option = document.createElement('option');
            option.value = project.id;
            option.textContent = project.name;
            select.appendChild(option);
        });
        if ((data.projects || []).some(project => project.id === current && project.status !== 'archived')) {
            select.value = current;
            await loadWorkspaceFiles();
        } else {
            activeWorkspaceFileId = null;
            activeWorkspaceSha = null;
            document.getElementById('workspaceFileList')?.replaceChildren();
            const empty = document.createElement('div');
            empty.className = 'empty-state';
            empty.textContent = 'Selecciona un proyecto para abrir sus archivos.';
            document.getElementById('workspaceFileList')?.appendChild(empty);
        }
    } catch (error) {
        setWorkspaceFeedback('No se pudieron cargar los proyectos: ' + error.message, true);
    }
}

function setWorkspaceFeedback(message, isError = false) {
    const feedback = document.getElementById('workspaceFeedback');
    if (feedback) {
        feedback.textContent = message;
        feedback.dataset.state = isError ? 'error' : 'success';
    }
}

async function loadWorkspaceFiles() {
    const select = document.getElementById('workspaceProjectSelect');
    const list = document.getElementById('workspaceFileList');
    if (!select?.value || !list) return;
    activeWorkspaceFileId = null;
    activeWorkspaceSha = null;
    document.getElementById('workspaceFilePath').value = '';
    document.getElementById('workspaceFileContent').value = '';
    document.getElementById('deleteWorkspaceFile').disabled = true;
    document.getElementById('previewWorkspaceHtml').disabled = true;
    document.getElementById('workspaceHtmlPreview').srcdoc = '';
    try {
        const data = await apiRequest('/api/v1/projects/' + encodeURIComponent(select.value) + '/workspace/files');
        list.replaceChildren();
        if (!data.files?.length) {
            const empty = document.createElement('div');
            empty.className = 'empty-state';
            empty.textContent = 'Este proyecto todavía no tiene archivos. Crea uno con una ruta como src/main.py.';
            list.appendChild(empty);
        }
        data.files.forEach(file => {
            const row = document.createElement('button');
            row.type = 'button';
            row.className = 'workspace-file-item';
            row.textContent = file.relative_path + ' · ' + file.size_bytes + ' bytes';
            row.addEventListener('click', () => openWorkspaceFile(file.id));
            list.appendChild(row);
        });
        setWorkspaceFeedback(data.file_count + ' archivos · ' + data.total_bytes + ' bytes. La ejecución está desactivada.');
    } catch (error) {
        setWorkspaceFeedback('No se pudieron cargar los archivos: ' + error.message, true);
    }
}

async function openWorkspaceFile(fileId) {
    const projectId = document.getElementById('workspaceProjectSelect')?.value;
    if (!projectId) return;
    try {
        const file = await apiRequest('/api/v1/projects/' + encodeURIComponent(projectId) +
            '/workspace/files/' + encodeURIComponent(fileId));
        activeWorkspaceFileId = file.id;
        activeWorkspaceSha = file.sha256;
        document.getElementById('workspaceFilePath').value = file.relative_path;
        document.getElementById('workspaceFileContent').value = file.content;
        document.getElementById('deleteWorkspaceFile').disabled = false;
        document.getElementById('previewWorkspaceHtml').disabled = !file.relative_path.toLowerCase().endsWith('.html');
        document.getElementById('workspaceHtmlPreview').srcdoc = '';
        setWorkspaceFeedback('Archivo abierto · SHA-256 ' + file.sha256.slice(0, 12) + '…');
    } catch (error) {
        setWorkspaceFeedback('No se pudo abrir el archivo: ' + error.message, true);
    }
}

async function saveWorkspaceFile() {
    const projectId = document.getElementById('workspaceProjectSelect')?.value;
    const relativePath = document.getElementById('workspaceFilePath')?.value.trim();
    const content = document.getElementById('workspaceFileContent')?.value ?? '';
    if (!projectId) return setWorkspaceFeedback('Selecciona primero un proyecto.', true);
    if (!relativePath) return setWorkspaceFeedback('Indica la ruta del archivo.', true);
    const button = document.getElementById('saveWorkspaceFile');
    button.disabled = true;
    try {
        const url = '/api/v1/projects/' + encodeURIComponent(projectId) + '/workspace/files';
        let result;
        if (activeWorkspaceFileId) {
            result = await apiRequest(url + '/' + encodeURIComponent(activeWorkspaceFileId), {
                method: 'PUT',
                body: JSON.stringify({ content, expected_sha256: activeWorkspaceSha })
            });
        } else {
            result = await apiRequest(url, {
                method: 'POST',
                body: JSON.stringify({ relative_path: relativePath, content })
            });
        }
        activeWorkspaceFileId = result.id;
        activeWorkspaceSha = result.sha256;
        document.getElementById('deleteWorkspaceFile').disabled = false;
        setWorkspaceFeedback('Archivo guardado correctamente.');
        await loadWorkspaceFiles();
        await openWorkspaceFile(result.id);
    } catch (error) {
        setWorkspaceFeedback('No se pudo guardar: ' + error.message, true);
    } finally {
        button.disabled = false;
    }
}

async function deleteWorkspaceFile() {
    const projectId = document.getElementById('workspaceProjectSelect')?.value;
    if (!projectId || !activeWorkspaceFileId) return;
    if (!window.confirm('¿Eliminar este archivo del workspace? Esta acción no se puede deshacer.')) return;
    try {
        await apiRequest('/api/v1/projects/' + encodeURIComponent(projectId) +
            '/workspace/files/' + encodeURIComponent(activeWorkspaceFileId), { method: 'DELETE' });
        activeWorkspaceFileId = null;
        activeWorkspaceSha = null;
        document.getElementById('workspaceFilePath').value = '';
        document.getElementById('workspaceFileContent').value = '';
        document.getElementById('deleteWorkspaceFile').disabled = true;
        document.getElementById('previewWorkspaceHtml').disabled = true;
        document.getElementById('workspaceHtmlPreview').srcdoc = '';
        await loadWorkspaceFiles();
        setWorkspaceFeedback('Archivo eliminado.');
    } catch (error) {
        setWorkspaceFeedback('No se pudo eliminar: ' + error.message, true);
    }
}

document.getElementById('workspaceProjectSelect')?.addEventListener('change', loadWorkspaceFiles);
document.getElementById('refreshWorkspace')?.addEventListener('click', loadProjectWorkspace);
document.getElementById('saveWorkspaceFile')?.addEventListener('click', saveWorkspaceFile);
document.getElementById('newWorkspaceFile')?.addEventListener('click', () => {
    activeWorkspaceFileId = null;
    activeWorkspaceSha = null;
    document.getElementById('workspaceFilePath').value = '';
    document.getElementById('workspaceFileContent').value = '';
    document.getElementById('deleteWorkspaceFile').disabled = true;
    document.getElementById('previewWorkspaceHtml').disabled = true;
    document.getElementById('workspaceHtmlPreview').srcdoc = '';
    setWorkspaceFeedback('Nuevo archivo: indica la ruta y el contenido.');
});
document.getElementById('deleteWorkspaceFile')?.addEventListener('click', deleteWorkspaceFile);

document.getElementById('previewWorkspaceHtml')?.addEventListener('click', () => {
    const path = document.getElementById('workspaceFilePath')?.value.trim().toLowerCase() || '';
    const source = document.getElementById('workspaceFileContent')?.value || '';
    if (!path.endsWith('.html')) {
        setWorkspaceFeedback('La vista previa estática solo admite archivos HTML.', true);
        return;
    }
    const policy = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; base-uri 'none'; form-action 'none'";
    const wrapper = '<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="' +
        policy + '"><meta name="referrer" content="no-referrer"></head><body>' + source + '</body></html>';
    const preview = document.getElementById('workspaceHtmlPreview');
    preview.setAttribute('sandbox', '');
    preview.srcdoc = wrapper;
    setWorkspaceFeedback('Vista previa aislada: scripts, formularios y conexiones externas están desactivados.');
});

document.getElementById('importWorkspace')?.addEventListener('click', () => {
    document.getElementById('workspaceZipInput')?.click();
});
document.getElementById('workspaceZipInput')?.addEventListener('change', async event => {
    const file = event.target.files?.[0];
    const projectId = document.getElementById('workspaceProjectSelect')?.value;
    if (!file) return;
    if (!projectId) {
        setWorkspaceFeedback('Selecciona un proyecto antes de importar.', true);
        event.target.value = '';
        return;
    }
    const button = document.getElementById('importWorkspace');
    button.disabled = true;
    try {
        const formData = new FormData();
        formData.append('file', file);
        const response = await fetch('/api/v1/projects/' + encodeURIComponent(projectId) + '/workspace/import', {
            method: 'POST',
            credentials: 'include',
            headers: csrfToken ? { 'X-CSRF-Token': csrfToken } : {},
            body: formData
        });
        const result = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(result.detail?.message || result.detail || ('HTTP ' + response.status));
        await loadWorkspaceFiles();
        setWorkspaceFeedback('Importados ' + result.imported + ' archivos · ' + result.total_bytes + ' bytes. No se ha ejecutado ningún contenido.');
    } catch (error) {
        setWorkspaceFeedback('No se pudo importar el ZIP: ' + error.message, true);
    } finally {
        button.disabled = false;
        event.target.value = '';
    }
});

document.getElementById('exportWorkspace')?.addEventListener('click', async () => {
    const projectId = document.getElementById('workspaceProjectSelect')?.value;
    if (!projectId) return setWorkspaceFeedback('Selecciona un proyecto para exportar.', true);
    const button = document.getElementById('exportWorkspace');
    button.disabled = true;
    try {
        const response = await fetch('/api/v1/projects/' + encodeURIComponent(projectId) + '/workspace/export', {
            credentials: 'include',
            headers: csrfToken ? { 'X-CSRF-Token': csrfToken } : {}
        });
        if (!response.ok) throw new Error('HTTP ' + response.status);
        const blob = await response.blob();
        const objectUrl = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = objectUrl;
        link.download = 'clourithai-workspace.zip';
        document.body.appendChild(link);
        link.click();
        link.remove();
        URL.revokeObjectURL(objectUrl);
        setWorkspaceFeedback('Workspace exportado a ZIP.');
    } catch (error) {
        setWorkspaceFeedback('No se pudo exportar el workspace: ' + error.message, true);
    } finally {
        button.disabled = false;
    }
});


async function loadProjects() {
    try {
        const data = await apiRequest('/api/v1/projects');
        projectsList.replaceChildren();
        if (!data.projects.length) {
            addEmptyState(projectsList, 'Todavía no tienes proyectos. Crea el primero para empezar.');
            return;
        }
        data.projects.forEach(project => {
            const card = document.createElement('article');
            card.className = 'project-card';
            const open = document.createElement('button');
            open.type = 'button';
            open.className = 'card-open';
            const name = document.createElement('b');
            name.textContent = project.name;
            const description = document.createElement('p');
            description.textContent = project.description || 'Sin descripción';
            open.append(name, description);
            open.addEventListener('click', () => openProject(project));
            const state = document.createElement('span');
            state.className = 'project-status';
            state.textContent = project.status;
            card.append(open, state);
            projectsList.appendChild(card);
        });
    } catch (error) {
        addEmptyState(projectsList, 'No se pudieron cargar los proyectos: ' + error.message);
    }
}

async function loadProjectEvents() {
    if (!selectedProjectId) return;
    const container = document.getElementById('projectEvents');
    if (!container) return;
    try {
        const data = await apiRequest('/api/v1/projects/' + encodeURIComponent(selectedProjectId) + '/events?limit=50');
        container.replaceChildren();
        const labels = {
            'project.created': 'Proyecto creado',
            'project.updated': 'Proyecto actualizado',
            'project.archived': 'Proyecto archivado',
            'task.created': 'Tarea creada',
            'task.updated': 'Tarea actualizada',
            'task.cancelled': 'Tarea cancelada',
            'workspace.file.created': 'Archivo creado',
            'workspace.file.updated': 'Archivo editado',
            'workspace.file.deleted': 'Archivo eliminado',
            'workspace.archive.imported': 'ZIP importado'
        };
        if (!data.events?.length) {
            addEmptyState(container, 'Todavía no hay actividad registrada.');
            return;
        }
        data.events.forEach(item => {
            const row = document.createElement('article');
            row.className = 'project-event-row';
            const title = document.createElement('b');
            title.textContent = labels[item.event_type] || item.event_type;
            const meta = document.createElement('small');
            const detail = item.details?.path ? ' · ' + item.details.path :
                item.details?.file_count ? ' · ' + item.details.file_count + ' archivos' : '';
            meta.textContent = (item.created_at ? new Date(item.created_at).toLocaleString() : 'Fecha no disponible') + detail;
            row.append(title, meta);
            container.appendChild(row);
        });
    } catch (error) {
        addEmptyState(container, 'No se pudo cargar la actividad: ' + error.message);
    }
}

async function openProject(project) {
    selectedProjectId = project.id;
    document.getElementById('selectedProjectName').textContent = project.name;
    document.getElementById('selectedProjectDescription').textContent = project.description || '';
    projectsList.classList.add('hidden');
    createProjectForm.classList.add('hidden');
    projectDetail.classList.remove('hidden');
    await loadTasks();
    await loadProjectEvents();
}

async function createSubtask(projectId, parentId, parentTitle) {
    const title = window.prompt('Nombre de la subtarea de "' + parentTitle + '":');
    if (!title?.trim()) return;
    try {
        await apiRequest(`/api/v1/projects/${projectId}/tasks`, {
            method: 'POST',
            body: JSON.stringify({ title: title.trim(), parent_task_id: parentId })
        });
        await loadTasks();
    } catch (error) {
        window.alert('No se pudo crear la subtarea: ' + error.message);
    }
}

async function loadTasks() {
    if (!selectedProjectId) return;
    const columns = {
        backlog: document.getElementById('taskBacklog'),
        todo: document.getElementById('taskBacklog'),
        in_progress: document.getElementById('taskInProgress'),
        blocked: document.getElementById('taskBlocked'),
        done: document.getElementById('taskDone'),
        cancelled: document.getElementById('taskCancelled')
    };
    const visibleColumns = [...new Set(Object.values(columns))];
    visibleColumns.forEach(column => column?.replaceChildren());
    try {
        const data = await apiRequest(`/api/v1/projects/${selectedProjectId}/tasks`);
        const allTasks = data.tasks || [];
        const completedTasks = allTasks.filter(task => task.status === 'done').length;
        const cancelledTasks = allTasks.filter(task => task.status === 'cancelled').length;
        const trackedTasks = Math.max(0, allTasks.length - cancelledTasks);
        const completion = trackedTasks ? Math.round((completedTasks / trackedTasks) * 100) : 0;
        const progressLabel = document.getElementById('projectProgressLabel');
        const taskSummary = document.getElementById('projectTaskSummary');
        const progressTrack = document.getElementById('projectProgressTrack');
        const progressFill = document.getElementById('projectProgressFill');
        if (progressLabel) progressLabel.textContent = completion + ' % completado';
        if (taskSummary) taskSummary.textContent = allTasks.length + ' tareas · ' + completedTasks +
            ' terminadas · ' + cancelledTasks + ' canceladas';
        if (progressTrack) progressTrack.setAttribute('aria-valuenow', String(completion));
        if (progressFill) progressFill.style.width = completion + '%';
        if (!allTasks.length) {
            visibleColumns.forEach(column => addEmptyState(column, 'Sin tareas.'));
            return;
        }
        const tasksById = new Map(data.tasks.map(task => [task.id, task]));
        const counts = new Map(visibleColumns.map(column => [column, 0]));
        data.tasks.forEach(task => {
            const column = columns[task.status] || columns.todo;
            if (!column) return;
            counts.set(column, (counts.get(column) || 0) + 1);
            const card = document.createElement('article');
            card.className = 'task-card' + (task.status === 'done' ? ' done' : '');
            card.draggable = true;
            card.dataset.taskId = task.id;
            card.dataset.taskStatus = task.status;
            card.title = 'Arrastra para cambiar el estado de la tarea';
            const title = document.createElement('b');
            title.textContent = task.title;
            if (task.parent_task_id) {
                const parent = tasksById.get(task.parent_task_id);
                const parentLabel = document.createElement('small');
                parentLabel.textContent = 'Subtarea de: ' + (parent?.title || 'tarea principal');
                card.appendChild(parentLabel);
            }
            const description = document.createElement('p');
            description.textContent = task.description || '';
            const meta = document.createElement('small');
            meta.textContent = 'Prioridad ' + task.priority +
                (task.due_at ? ' · Vence ' + new Date(task.due_at).toLocaleDateString() : '');
            const controls = document.createElement('div');
            controls.className = 'task-card-actions';
            const status = document.createElement('select');
            status.setAttribute('aria-label', 'Estado de ' + task.title);
            [
                ['backlog', 'Pendiente'],
                ['todo', 'Por hacer'],
                ['in_progress', 'En curso'],
                ['blocked', 'Bloqueada'],
                ['done', 'Terminada'],
                ['cancelled', 'Cancelada']
            ].forEach(([value, label]) => {
                const option = document.createElement('option');
                option.value = value;
                option.textContent = label;
                status.appendChild(option);
            });
            status.value = task.status;
            status.addEventListener('change', async () => {
                status.disabled = true;
                try {
                    await apiRequest(`/api/v1/tasks/${task.id}`, {
                        method: 'PATCH',
                        body: JSON.stringify({ status: status.value })
                    });
                    await loadTasks();
                    await loadProjectEvents();
                } catch (error) {
                    status.value = task.status;
                    alert(error.message);
                } finally {
                    status.disabled = false;
                }
            });
            const subtaskButton = document.createElement('button');
            subtaskButton.type = 'button';
            subtaskButton.className = 'small-action';
            subtaskButton.textContent = 'Añadir subtarea';
            subtaskButton.addEventListener('click', () => createSubtask(selectedProjectId, task.id, task.title));
            const runButton = document.createElement('button');
            runButton.type = 'button';
            runButton.className = 'small-action';
            runButton.textContent = 'Automatizar';
            runButton.addEventListener('click', () => {
                selectedTaskForAutomation = task.id;
                showWorkspaceView('automations');
            });
            controls.append(status, subtaskButton, runButton);
            card.append(title, description, meta, controls);
            column.appendChild(card);
        });
        visibleColumns.forEach(column => {
            if (!counts.get(column)) addEmptyState(column, 'Sin tareas.');
        });
    } catch (error) {
        visibleColumns.forEach(column => addEmptyState(column, 'No se pudieron cargar las tareas: ' + error.message));
    }
}

const taskBoard = document.getElementById('taskBoard');
taskBoard?.addEventListener('dragstart', event => {
    const card = event.target.closest?.('.task-card');
    if (!card) return;
    draggedTask = { id: card.dataset.taskId, status: card.dataset.taskStatus };
    card.classList.add('is-dragging');
    if (event.dataTransfer) {
        event.dataTransfer.effectAllowed = 'move';
        event.dataTransfer.setData('text/plain', card.dataset.taskId || '');
    }
});
taskBoard?.addEventListener('dragend', event => {
    event.target.closest?.('.task-card')?.classList.remove('is-dragging');
    taskBoard.querySelectorAll('.task-column.is-drop-target').forEach(column => column.classList.remove('is-drop-target'));
    draggedTask = null;
});
taskBoard?.addEventListener('dragover', event => {
    const column = event.target.closest?.('.task-column[data-task-status]');
    if (!column || !draggedTask) return;
    event.preventDefault();
    if (event.dataTransfer) event.dataTransfer.dropEffect = 'move';
    taskBoard.querySelectorAll('.task-column.is-drop-target').forEach(item => item.classList.remove('is-drop-target'));
    column.classList.add('is-drop-target');
});
taskBoard?.addEventListener('dragleave', event => {
    const column = event.target.closest?.('.task-column.is-drop-target');
    if (column && !column.contains(event.relatedTarget)) column.classList.remove('is-drop-target');
});
taskBoard?.addEventListener('drop', async event => {
    const column = event.target.closest?.('.task-column[data-task-status]');
    if (!column || !draggedTask) return;
    event.preventDefault();
    const targetStatus = column.dataset.taskStatus;
    const task = draggedTask;
    draggedTask = null;
    taskBoard.querySelectorAll('.task-column.is-drop-target').forEach(item => item.classList.remove('is-drop-target'));
    if (!task.id || targetStatus === task.status || !selectedProjectId) return;
    try {
        await apiRequest('/api/v1/tasks/' + encodeURIComponent(task.id), {
            method: 'PATCH',
            body: JSON.stringify({ status: targetStatus })
        });
        await loadTasks();
        await loadProjectEvents();
    } catch (error) {
        window.alert('No se pudo mover la tarea: ' + error.message);
        await loadTasks();
    }
});

document.getElementById('showProjectForm').addEventListener('click', () => {
    createProjectForm.classList.toggle('hidden');
    if (!createProjectForm.classList.contains('hidden')) createProjectForm.querySelector('[name="name"]').focus();
});
document.getElementById('refreshProjectEvents')?.addEventListener('click', loadProjectEvents);
document.getElementById('backToProjects').addEventListener('click', () => {
    selectedProjectId = null;
    projectDetail.classList.add('hidden');
    projectsList.classList.remove('hidden');
    loadProjects();
});
document.getElementById('archiveProject').addEventListener('click', async () => {
    if (!selectedProjectId || !window.confirm('¿Archivar este proyecto?')) return;
    try {
        await apiRequest(`/api/v1/projects/${selectedProjectId}`, { method: 'DELETE' });
        selectedProjectId = null;
        projectDetail.classList.add('hidden');
        projectsList.classList.remove('hidden');
        loadProjects();
    } catch (error) { alert(error.message); }
});
createProjectForm.addEventListener('submit', async event => {
    event.preventDefault();
    const formData = new FormData(createProjectForm);
    try {
        await apiRequest('/api/v1/projects', {
            method: 'POST',
            body: JSON.stringify({ name: formData.get('name'), description: formData.get('description') || '' })
        });
        createProjectForm.reset();
        createProjectForm.classList.add('hidden');
        loadProjects();
    } catch (error) { alert(error.message); }
});
createTaskForm.addEventListener('submit', async event => {
    event.preventDefault();
    if (!selectedProjectId) return;
    const formData = new FormData(createTaskForm);
    try {
        const dueDate = String(formData.get('due_at') || '').trim();
        await apiRequest(`/api/v1/projects/${selectedProjectId}/tasks`, {
            method: 'POST',
            body: JSON.stringify({
                title: formData.get('title'),
                description: formData.get('description') || '',
                priority: formData.get('priority') || 'normal',
                due_at: dueDate ? new Date(dueDate + 'T12:00:00').toISOString() : null
            })
        });
        createTaskForm.reset();
        loadTasks();
    } catch (error) { alert(error.message); }
});

// ---------- Private task calendar ----------
function calendarLocalDate(date) {
    return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
}

function setCalendarMonth(monthDate) {
    calendarMonth = new Date(monthDate.getFullYear(), monthDate.getMonth(), 1);
    const start = new Date(calendarMonth.getFullYear(), calendarMonth.getMonth(), 1);
    const end = new Date(calendarMonth.getFullYear(), calendarMonth.getMonth() + 1, 0);
    document.getElementById('calendarStart').value = calendarLocalDate(start);
    document.getElementById('calendarEnd').value = calendarLocalDate(end);
    loadCalendar();
}

function openCalendarProject(event) {
    showWorkspaceView('projects');
    openProject({ id: event.project_id, name: event.project_name, description: '' });
}

function renderCalendarMonth(events, startValue) {
    const grid = document.getElementById('calendarMonthGrid');
    const label = document.getElementById('calendarMonthLabel');
    if (!grid || !label) return;
    const startDate = new Date(startValue + 'T12:00:00');
    calendarMonth = new Date(startDate.getFullYear(), startDate.getMonth(), 1);
    label.textContent = calendarMonth.toLocaleDateString('es-ES', { month: 'long', year: 'numeric' });
    grid.replaceChildren();
    ['Lun', 'Mar', 'Mié', 'Jue', 'Vie', 'Sáb', 'Dom'].forEach(day => {
        const heading = document.createElement('div');
        heading.className = 'calendar-weekday';
        heading.textContent = day;
        grid.appendChild(heading);
    });
    const firstDayOffset = (calendarMonth.getDay() + 6) % 7;
    const daysInMonth = new Date(calendarMonth.getFullYear(), calendarMonth.getMonth() + 1, 0).getDate();
    const eventsByDay = new Map();
    events.forEach(item => {
        const key = calendarLocalDate(new Date(item.due_at));
        if (!eventsByDay.has(key)) eventsByDay.set(key, []);
        eventsByDay.get(key).push(item);
    });
    for (let index = 0; index < firstDayOffset; index++) {
        const blank = document.createElement('div');
        blank.className = 'calendar-day is-outside';
        grid.appendChild(blank);
    }
    for (let day = 1; day <= daysInMonth; day++) {
        const date = new Date(calendarMonth.getFullYear(), calendarMonth.getMonth(), day);
        const key = calendarLocalDate(date);
        const cell = document.createElement('section');
        cell.className = 'calendar-day';
        const number = document.createElement('b');
        number.className = 'calendar-day-number';
        number.textContent = String(day);
        cell.appendChild(number);
        const dayEvents = eventsByDay.get(key) || [];
        dayEvents.slice(0, 3).forEach(item => {
            const eventButton = document.createElement('button');
            eventButton.type = 'button';
            eventButton.className = 'calendar-day-event priority-' + item.priority;
            eventButton.textContent = item.title;
            eventButton.title = item.project_name + ' · ' + item.title;
            eventButton.addEventListener('click', () => openCalendarProject(item));
            cell.appendChild(eventButton);
        });
        if (dayEvents.length > 3) {
            const more = document.createElement('small');
            more.textContent = '+' + (dayEvents.length - 3) + ' más';
            cell.appendChild(more);
        }
        grid.appendChild(cell);
    }
    const totalCells = firstDayOffset + daysInMonth;
    const trailing = (7 - (totalCells % 7)) % 7;
    for (let index = 0; index < trailing; index++) {
        const blank = document.createElement('div');
        blank.className = 'calendar-day is-outside';
        grid.appendChild(blank);
    }
}

async function loadCalendar() {
    const startInput = document.getElementById('calendarStart');
    const endInput = document.getElementById('calendarEnd');
    const container = document.getElementById('calendarEvents');
    if (!startInput || !endInput || !container) return;
    if (!startInput.value || !endInput.value) {
        const now = new Date();
        setCalendarMonth(now);
        return;
    }
    if (endInput.value < startInput.value) {
        addEmptyState(container, 'La fecha final debe ser posterior a la inicial.');
        return;
    }
    addEmptyState(container, 'Consultando vencimientos…');
    try {
        const query = '?start=' + encodeURIComponent(startInput.value + 'T00:00:00Z') +
            '&end=' + encodeURIComponent(endInput.value + 'T23:59:59Z');
        const data = await apiRequest('/api/v1/tasks/calendar' + query);
        renderCalendarMonth(data.events || [], startInput.value);
        container.replaceChildren();
        if (!data.events?.length) {
            addEmptyState(container, 'No hay tareas con vencimiento en este intervalo.');
            return;
        }
        data.events.forEach(event => {
            const row = document.createElement('article');
            row.className = 'calendar-event';
            const info = document.createElement('div');
            const title = document.createElement('b');
            title.textContent = event.title;
            const meta = document.createElement('small');
            meta.textContent = [
                event.project_name,
                new Date(event.due_at).toLocaleString(),
                'Prioridad ' + event.priority,
                event.status
            ].join(' · ');
            info.append(title, meta);
            const open = document.createElement('button');
            open.type = 'button';
            open.className = 'small-action';
            open.textContent = 'Abrir proyecto';
            open.addEventListener('click', () => openCalendarProject(event));
            row.append(info, open);
            container.appendChild(row);
        });
        if (data.truncated) {
            const note = document.createElement('p');
            note.className = 'module-note';
            note.textContent = 'Se muestran los primeros 500 vencimientos. Acota el intervalo para ver más detalle.';
            container.appendChild(note);
        }
    } catch (error) {
        addEmptyState(container, 'No se pudo cargar el calendario: ' + error.message);
    }
}

document.getElementById('refreshCalendar')?.addEventListener('click', loadCalendar);
document.getElementById('calendarStart')?.addEventListener('change', loadCalendar);
document.getElementById('calendarEnd')?.addEventListener('change', loadCalendar);
document.getElementById('calendarPrevMonth')?.addEventListener('click', () => {
    setCalendarMonth(new Date(calendarMonth.getFullYear(), calendarMonth.getMonth() - 1, 1));
});
document.getElementById('calendarNextMonth')?.addEventListener('click', () => {
    setCalendarMonth(new Date(calendarMonth.getFullYear(), calendarMonth.getMonth() + 1, 1));
});

// ---------- Automation Center ----------
async function loadAutomations() {
    if (automationRefreshTimer) clearTimeout(automationRefreshTimer);
    const templateList = document.getElementById('automationTemplates');
    const runList = document.getElementById('automationRuns');
    try {
        const [templatesData, runsData, scheduleData] = await Promise.all([
            apiRequest('/api/v1/automations/templates'),
            apiRequest('/api/v1/automations/runs'),
            apiRequest('/api/v1/automations/schedules')
        ]);
        templateList.replaceChildren();
        if (!templatesData.templates.length) addEmptyState(templateList, 'No tienes workflows autorizados. Pide al administrador que habilite alguno.');
        templatesData.templates.forEach(template => {
            const card = document.createElement('article');
            card.className = 'automation-card';
            const info = document.createElement('div');
            info.className = 'card-info';
            const title = document.createElement('b');
            title.textContent = template.name;
            const description = document.createElement('p');
            description.textContent = template.description || 'Workflow autorizado';
            info.append(title, description);
            const actions = document.createElement('div');
            actions.className = 'card-actions';
            const schedule = document.createElement('input');
            schedule.type = 'datetime-local';
            schedule.setAttribute('aria-label', 'Programar fecha y hora de ejecución');
            schedule.title = 'Opcional: programar la ejecución';
            const run = document.createElement('button');
            run.className = 'small-action';
            run.type = 'button';
            run.textContent = 'Solicitar ejecución';
            run.addEventListener('click', async () => {
                run.disabled = true;
                try {
                    const taskId = selectedTaskForAutomation;
                    const runPath = taskId
                        ? `/api/v1/tasks/${taskId}/runs`
                        : `/api/v1/automations/${encodeURIComponent(template.workflow_key)}/runs`;
                    const scheduledFor = schedule.value ? new Date(schedule.value).toISOString() : null;
                    const runBody = taskId
                        ? { workflow_key: template.workflow_key, input: {}, ...(scheduledFor ? { scheduled_for: scheduledFor } : {}) }
                        : { input: {}, ...(scheduledFor ? { scheduled_for: scheduledFor } : {}) };
                    const result = await apiRequest(runPath, {
                        method: 'POST',
                        headers: { 'Idempotency-Key': createSessionId() },
                        body: JSON.stringify(runBody)
                    });
                    selectedTaskForAutomation = null;
                    loadAutomations();
                } catch (error) { alert(error.message); run.disabled = false; }
            });
            actions.append(schedule, run);
            if (!template.requires_confirmation) {
                const recurring = document.createElement('button');
                recurring.className = 'small-action';
                recurring.type = 'button';
                recurring.textContent = 'Crear repetición';
                recurring.addEventListener('click', async () => {
                    const minutesText = window.prompt('Repetir cada cuántos minutos (mínimo 15, máximo 43200):', '1440');
                    if (!minutesText) return;
                    const minutes = Number(minutesText);
                    if (!Number.isInteger(minutes) || minutes < 15 || minutes > 43200) {
                        window.alert('Indica un intervalo entero entre 15 y 43200 minutos.');
                        return;
                    }
                    if (!window.confirm(
                        'Se creará una programación que ejecutará "' + template.name +
                        '" cada ' + minutes + ' minutos hasta que la pauses. ¿Confirmas?'
                    )) return;
                    recurring.disabled = true;
                    try {
                        await apiRequest('/api/v1/automations/' + encodeURIComponent(template.workflow_key) + '/schedules', {
                            method: 'POST',
                            body: JSON.stringify({ interval_seconds: minutes * 60, input: {}, confirm: true })
                        });
                        await loadAutomations();
                    } catch (error) {
                        window.alert('No se pudo crear la programación: ' + error.message);
                        recurring.disabled = false;
                    }
                });
                actions.appendChild(recurring);
            }
            card.append(info, actions);
            templateList.appendChild(card);
        });

        const scheduleList = document.getElementById('automationSchedules');
        if (scheduleList) {
            scheduleList.replaceChildren();
            if (!scheduleData.schedules?.length) addEmptyState(scheduleList, 'No hay programaciones recurrentes.');
            scheduleData.schedules.forEach(item => {
                const row = document.createElement('article');
                row.className = 'run-row';
                const info = document.createElement('div');
                const title = document.createElement('b');
                title.textContent = 'Cada ' + Math.round(item.interval_seconds / 60) + ' minutos';
                const meta = document.createElement('small');
                meta.textContent = 'Próxima: ' + new Date(item.next_run_at).toLocaleString() +
                    (item.last_run_at ? ' · Última: ' + new Date(item.last_run_at).toLocaleString() : '');
                info.append(title, meta);
                const state = document.createElement('span');
                state.className = 'status-text';
                state.textContent = item.active ? 'Activa' : 'Pausada';
                const toggle = document.createElement('button');
                toggle.className = 'small-action';
                toggle.type = 'button';
                toggle.textContent = item.active ? 'Pausar' : 'Reanudar';
                toggle.addEventListener('click', async () => {
                    toggle.disabled = true;
                    try {
                        await apiRequest('/api/v1/automations/schedules/' + encodeURIComponent(item.id), {
                            method: 'PATCH',
                            body: JSON.stringify({ active: !item.active })
                        });
                        await loadAutomations();
                    } catch (error) {
                        window.alert('No se pudo cambiar la programación: ' + error.message);
                        toggle.disabled = false;
                    }
                });
                row.append(info, state, toggle);
                scheduleList.appendChild(row);
            });
        }

        runList.replaceChildren();
        if (!runsData.runs.length) addEmptyState(runList, 'Todavía no has solicitado ninguna ejecución.');
        runsData.runs.forEach(run => {
            const row = document.createElement('article');
            row.className = 'run-row';
            const info = document.createElement('div');
            const title = document.createElement('b');
            title.textContent = run.status === 'pending_confirmation' ? 'Pendiente de confirmación' : 'Ejecución';
            const meta = document.createElement('small');
            const createdLabel = run.created_at ? new Date(run.created_at).toLocaleString() : run.id;
            const elapsedStart = run.started_at ? new Date(run.started_at).getTime() : null;
            const elapsedEnd = run.finished_at ? new Date(run.finished_at).getTime() : Date.now();
            const elapsedSeconds = Number.isFinite(elapsedStart) && elapsedStart > 0
                ? Math.max(0, Math.floor((elapsedEnd - elapsedStart) / 1000))
                : null;
            const elapsedLabel = elapsedSeconds === null ? '' :
                ' · Duración: ' + (elapsedSeconds >= 3600
                    ? Math.floor(elapsedSeconds / 3600) + ' h ' + Math.floor((elapsedSeconds % 3600) / 60) + ' min'
                    : elapsedSeconds >= 60
                        ? Math.floor(elapsedSeconds / 60) + ' min ' + (elapsedSeconds % 60) + ' s'
                        : elapsedSeconds + ' s');
            meta.textContent = (run.scheduled_for ? 'Programada: ' + new Date(run.scheduled_for).toLocaleString() + ' · ' : '') + createdLabel + elapsedLabel;
            info.append(title, meta);
            const state = document.createElement('span');
            state.className = 'status-text';
            const statusLabels = {
                pending_confirmation: 'Necesita confirmación',
                queued: 'En cola',
                dispatching: 'Enviando a n8n',
                running: 'Ejecutándose · esperando resultado',
                succeeded: 'Completada',
                failed: 'Fallida',
                cancelled: 'Cancelada'
            };
            state.textContent = statusLabels[run.status] || run.status;
            state.title = 'Estado interno: ' + run.status;
            row.append(info, state);
            const detailText = run.status === 'running'
                ? (run.progress_stage
                    ? ('Etapa: ' + run.progress_stage + (run.progress_percent !== null && run.progress_percent !== undefined ? ' · ' + run.progress_percent + '%' : ''))
                    : (run.response_summary || 'n8n está procesando el workflow; la finalización se confirmará mediante callback firmado.'))
                : run.status === 'queued'
                    ? 'La ejecución espera a que el worker la recoja.'
                    : run.status === 'dispatching'
                        ? 'El worker está enviando la solicitud al webhook.'
                        : run.status === 'failed'
                            ? (run.error_code || run.response_summary || 'La ejecución ha fallado.')
                            : run.response_summary;
            if (detailText) {
                const detail = document.createElement('small');
                detail.className = 'run-progress-detail';
                detail.textContent = detailText;
                info.appendChild(detail);
            }
            if (run.status === 'running' && Number.isInteger(run.progress_percent)) {
                const progress = document.createElement('div');
                progress.className = 'job-progress run-progress-bar';
                progress.setAttribute('role', 'progressbar');
                progress.setAttribute('aria-label', 'Progreso comunicado por n8n');
                progress.setAttribute('aria-valuemin', '0');
                progress.setAttribute('aria-valuemax', '100');
                progress.setAttribute('aria-valuenow', String(run.progress_percent));
                const fill = document.createElement('span');
                fill.style.width = Math.max(0, Math.min(99, run.progress_percent)) + '%';
                progress.appendChild(fill);
                info.appendChild(progress);
            }
            if (run.status === 'pending_confirmation') {
                const confirm = document.createElement('button');
                confirm.className = 'small-action';
                confirm.type = 'button';
                confirm.textContent = 'Confirmar';
                confirm.addEventListener('click', async () => {
                    confirm.disabled = true;
                    try {
                        await apiRequest(`/api/v1/automations/runs/${run.id}/confirm`, { method: 'POST' });
                        loadAutomations();
                    } catch (error) { alert(error.message); confirm.disabled = false; }
                });
                row.appendChild(confirm);
            }
            if (['pending_confirmation', 'queued'].includes(run.status)) {
                const cancel = document.createElement('button');
                cancel.className = 'small-action';
                cancel.type = 'button';
                cancel.textContent = 'Cancelar';
                cancel.addEventListener('click', async () => {
                    try {
                        await apiRequest(`/api/v1/automations/runs/${run.id}/cancel`, { method: 'POST' });
                        loadAutomations();
                    } catch (error) { alert(error.message); }
                });
                row.appendChild(cancel);
            }
            runList.appendChild(row);
        });
    } catch (error) {
        addEmptyState(templateList, 'No se pudo cargar Automation Center: ' + error.message);
    } finally {
        // Refresh active runs while this view is open so signed n8n callbacks
        // become visible without requiring the user to press Refresh.
        if (currentUser && !document.getElementById('automationsView')?.classList.contains('hidden')) {
            automationRefreshTimer = setTimeout(loadAutomations, 5000);
        }
    }
}
document.getElementById('refreshAutomations').addEventListener('click', loadAutomations);

async function loadNotifications() {
    const list = document.getElementById('notificationList');
    const count = document.getElementById('notificationCount');
    if (!list || !currentUser) return;
    try {
        const data = await apiRequest('/api/v1/notifications');
        const unread = Number(data.unread_count || 0);
        count.textContent = unread > 99 ? '99+' : String(unread);
        count.classList.toggle('hidden', unread === 0);
        list.replaceChildren();
        if (!data.notifications?.length) {
            addEmptyState(list, 'Todavía no tienes notificaciones.');
            return;
        }
        data.notifications.forEach(notification => {
            const item = document.createElement('article');
            item.className = 'notification-item' + (notification.read ? ' read' : '');
            const title = document.createElement('b');
            title.textContent = notification.title;
            const body = document.createElement('p');
            body.textContent = notification.body || '';
            const meta = document.createElement('small');
            meta.textContent = notification.created_at ? new Date(notification.created_at).toLocaleString() : '';
            item.append(title, body, meta);
            if (!notification.read) {
                const mark = document.createElement('button');
                mark.type = 'button';
                mark.className = 'text-action';
                mark.textContent = 'Marcar como leída';
                mark.addEventListener('click', async () => {
                    try {
                        await apiRequest('/api/v1/notifications/' + encodeURIComponent(notification.id) + '/read', { method: 'POST' });
                        loadNotifications();
                    } catch (error) { alert(error.message); }
                });
                item.appendChild(mark);
            }
            list.appendChild(item);
        });
    } catch (error) {
        addEmptyState(list, 'No se pudieron cargar las notificaciones: ' + error.message);
    }
}

const notificationButton = document.getElementById('notificationButton');
const notificationPanel = document.getElementById('notificationPanel');
notificationButton?.addEventListener('click', () => {
    const opening = notificationPanel.classList.contains('hidden');
    notificationPanel.classList.toggle('hidden', !opening);
    notificationButton.setAttribute('aria-expanded', opening ? 'true' : 'false');
    if (opening) loadNotifications();
});
document.getElementById('markAllNotificationsRead')?.addEventListener('click', async () => {
    try {
        await apiRequest('/api/v1/notifications/read-all', { method: 'POST' });
        loadNotifications();
    } catch (error) { alert(error.message); }
});

// ---------- Admin: accounts, workflow registry and user grants ----------
async function loadAdminWorkspace() {
    if (currentUser?.role !== 'admin') return;
    try {
        const [usersData, templatesData, auditData, learningRuns] = await Promise.all([
            apiRequest('/api/v1/admin/users'),
            apiRequest('/api/v1/admin/automation-templates'),
            apiRequest('/api/v1/admin/audit-events'),
            apiRequest('/api/v1/learning/runs?limit=20')
        ]);
        await loadAdminActionProposals();
        const usersList = document.getElementById('adminUsers');
        const userSelect = document.getElementById('grantUserSelect');
        const modelUserSelect = document.getElementById('modelGrantUserSelect');
        const templateSelect = document.getElementById('grantTemplateSelect');
        usersList.replaceChildren();
        userSelect.replaceChildren();
        modelUserSelect.replaceChildren();
        templateSelect.replaceChildren();

        usersData.users.forEach(user => {
            const row = document.createElement('article');
            row.className = 'user-admin-row';
            const info = document.createElement('div');
            const name = document.createElement('b');
            name.textContent = user.username;
            const meta = document.createElement('small');
            meta.textContent = user.role;
            info.append(name, meta);
            const controls = document.createElement('div');
            const state = document.createElement('span');
            state.className = 'account-state' + (user.is_active ? '' : ' disabled');
            state.textContent = user.is_active ? 'Activa' : 'Desactivada';
            controls.appendChild(state);
            if (user.id !== currentUser.id) {
                const toggle = document.createElement('button');
                toggle.className = 'small-action';
                toggle.type = 'button';
                toggle.textContent = user.is_active ? 'Desactivar' : 'Reactivar';
                toggle.addEventListener('click', async () => {
                    if (user.is_active && !window.confirm(`¿Desactivar la cuenta de ${user.username}? Se revocarán sus sesiones.`)) return;
                    try {
                        await apiRequest(`/api/v1/admin/users/${user.id}/status`, {
                            method: 'PATCH', body: JSON.stringify({ is_active: !user.is_active })
                        });
                        loadAdminWorkspace();
                    } catch (error) { alert(error.message); }
                });
                controls.appendChild(toggle);
            }
            row.append(info, controls);
            usersList.appendChild(row);

            const option = document.createElement('option');
            option.value = user.id;
            option.textContent = user.username;
            userSelect.appendChild(option);

            const modelOption = document.createElement('option');
            modelOption.value = user.id;
            modelOption.textContent = user.username;
            modelUserSelect.appendChild(modelOption);
        });

        templatesData.templates.forEach(template => {
            const option = document.createElement('option');
            option.value = template.id;
            option.textContent = template.name;
            templateSelect.appendChild(option);
        });
        const adminTemplates = document.getElementById('adminTemplates');
        adminTemplates.replaceChildren();
        if (!templatesData.templates.length) addEmptyState(adminTemplates, 'Todavía no hay workflows registrados.');
        if (modelUserSelect.value) loadModelGrants(modelUserSelect.value);

        const auditList = document.getElementById('adminAuditEvents');
        auditList.replaceChildren();
        if (!auditData.events.length) addEmptyState(auditList, 'Todavía no hay eventos administrativos.');
        auditData.events.forEach(event => {
            const row = document.createElement('article');
            row.className = 'template-admin-row';
            const info = document.createElement('div');
            const title = document.createElement('b');
            title.textContent = event.action;
            const meta = document.createElement('small');
            const actor = event.actor_user_id ? 'Administrador: ' + event.actor_user_id : 'Actor no disponible';
            const details = event.details && typeof event.details === 'object'
                ? Object.entries(event.details)
                    .filter(([key]) => ['status', 'action_name', 'risk_level', 'execution_enabled', 'trigger'].includes(key))
                    .map(([key, value]) => key + ': ' + String(value))
                    .join(' · ')
                : '';
            meta.textContent = [actor, event.resource_type, event.resource_id, details,
                event.created_at ? new Date(event.created_at).toLocaleString() : ''].filter(Boolean).join(' · ');
            info.append(title, meta);
            row.appendChild(info);
            auditList.appendChild(row);
        });

        const learningList = document.getElementById('adminLearningRuns');
        if (learningList) {
            learningList.replaceChildren();
            if (!learningRuns.length) addEmptyState(learningList, 'Todavía no hay ejecuciones de aprendizaje.');
            learningRuns.forEach(run => {
                const row = document.createElement('article');
                row.className = 'template-admin-row';
                const info = document.createElement('div');
                const title = document.createElement('b');
                title.textContent = run.objective || 'Ejecución de aprendizaje';
                const meta = document.createElement('small');
                meta.textContent = [run.status, run.observation_count + ' observaciones',
                    run.distinct_sources + ' fuentes'].join(' · ');
                info.append(title, meta);
                const quality = document.createElement('button');
                quality.className = 'small-action';
                quality.type = 'button';
                quality.textContent = 'Analizar calidad';
                quality.addEventListener('click', async () => {
                    quality.disabled = true;
                    try {
                        const report = await apiRequest('/api/v1/learning/runs/' + encodeURIComponent(run.id) + '/quality');
                        const warnings = report.warnings?.length ? report.warnings.join(', ') : 'Sin avisos automáticos';
                        window.alert(
                            'Calidad de aprendizaje\\n' +
                            'Observaciones: ' + report.observation_count + '\\n' +
                            'Revisadas: ' + report.reviewed_count + '\\n' +
                            'Pendientes: ' + report.pending_count + '\\n' +
                            'Rechazadas: ' + report.rejected_count + '\\n' +
                            'Duplicados exactos: ' + report.duplicate_groups.length + '\\n' +
                            'Avisos: ' + warnings + '\\n\\n' + report.disclaimer
                        );
                    } catch (error) {
                        window.alert('No se pudo analizar la ejecución: ' + error.message);
                    } finally {
                        quality.disabled = false;
                    }
                });
                row.append(info, quality);
                learningList.appendChild(row);
            });
        }

        templatesData.templates.forEach(template => {
            const row = document.createElement('article');
            row.className = 'template-admin-row';
            const info = document.createElement('div');
            const name = document.createElement('b');
            name.textContent = template.name;
            const meta = document.createElement('small');
            meta.textContent = `${template.workflow_key} · ${template.webhook_path} · ${template.enabled ? 'Publicado' : 'Desactivado'}`;
            info.append(name, meta);
            const toggle = document.createElement('button');
            toggle.className = 'small-action';
            toggle.type = 'button';
            toggle.textContent = template.enabled ? 'Despublicar' : 'Publicar';
            toggle.addEventListener('click', async () => {
                try {
                    await apiRequest(`/api/v1/admin/automation-templates/${template.id}`, {
                        method: 'PATCH', body: JSON.stringify({ enabled: !template.enabled })
                    });
                    loadAdminWorkspace();
                } catch (error) { alert(error.message); }
            });
            row.append(info, toggle);
            adminTemplates.appendChild(row);
        });
    } catch (error) {
        addEmptyState(document.getElementById('adminUsers'), 'No se pudo cargar administración: ' + error.message);
    }
}

document.getElementById('createUserForm').addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const feedback = document.getElementById('createUserFeedback');
    try {
        const user = await apiRequest('/api/v1/admin/users', {
            method: 'POST',
            body: JSON.stringify({ username: data.get('username'), password: data.get('password') })
        });
        feedback.textContent = `Cuenta ${user.username} creada.`;
        form.reset();
        loadAdminWorkspace();
    } catch (error) { feedback.textContent = error.message; }
});

document.getElementById('createTemplateForm').addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const feedback = document.getElementById('createTemplateFeedback');
    try {
        const template = await apiRequest('/api/v1/admin/automation-templates', {
            method: 'POST',
            body: JSON.stringify({
                workflow_key: data.get('workflow_key'),
                name: data.get('name'),
                webhook_path: data.get('webhook_path'),
                description: data.get('description') || '',
                enabled: data.has('enabled'),
                requires_confirmation: data.has('requires_confirmation')
            })
        });
        feedback.textContent = `Workflow ${template.name} registrado.`;
        form.reset();
        form.elements.requires_confirmation.checked = true;
        loadAdminWorkspace();
    } catch (error) { feedback.textContent = error.message; }
});

document.getElementById('automationGrantForm').addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const feedback = document.getElementById('grantFeedback');
    try {
        await apiRequest(`/api/v1/admin/users/${data.get('user_id')}/automation-grants/${data.get('template_id')}`, {
            method: 'PUT',
            body: JSON.stringify({ allowed: data.has('allowed') })
        });
        feedback.textContent = 'Permiso actualizado.';
    } catch (error) { feedback.textContent = error.message; }
});



async function loadModelGrants(userId) {
    const list = document.getElementById('modelGrants');
    if (!userId) {
        addEmptyState(list, 'Selecciona un usuario para ver sus permisos.');
        return;
    }
    try {
        const data = await apiRequest(`/api/v1/admin/users/${userId}/model-grants`);
        list.replaceChildren();
        if (!data.grants.length) {
            addEmptyState(list, 'Este usuario todavía no tiene permisos de modelos configurados.');
            return;
        }
        data.grants.forEach(grant => {
            const row = document.createElement('article');
            row.className = 'template-admin-row';
            const info = document.createElement('div');
            const title = document.createElement('b');
            title.textContent = `${grant.resource_type}: ${grant.resource_id}`;
            const meta = document.createElement('small');
            meta.textContent = `${grant.allowed ? 'Permitido' : 'Denegado'} · Concurrentes: ${grant.max_concurrent ?? 'sin límite'} · Presupuesto: ${grant.budget_limit_micros ?? 'sin límite'}`;
            info.append(title, meta);
            row.appendChild(info);
            list.appendChild(row);
        });
    } catch (error) {
        addEmptyState(list, 'No se pudieron cargar los permisos: ' + error.message);
    }
}
document.getElementById('modelGrantUserSelect').addEventListener('change', event => loadModelGrants(event.target.value));

document.getElementById('modelGrantForm').addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const feedback = document.getElementById('modelGrantFeedback');
    const concurrent = data.get('max_concurrent');
    const budget = data.get('budget_limit_micros');
    try {
        await apiRequest(`/api/v1/admin/users/${data.get('user_id')}/model-grants`, {
            method: 'PUT',
            body: JSON.stringify({
                resource_type: data.get('resource_type'),
                resource_id: data.get('resource_id').trim(),
                allowed: data.has('allowed'),
                max_concurrent: concurrent ? Number(concurrent) : null,
                budget_limit_micros: budget ? Number(budget) : null
            })
        });
        feedback.textContent = 'Permiso de modelo actualizado.';
        loadModelGrants(data.get('user_id'));
    } catch (error) { feedback.textContent = error.message; }
});


async function loadCoolifyAdminWorkspace() {
    if (currentUser?.role !== 'admin') return;
    const statusList = document.getElementById('coolifyConnectionStatus');
    const targets = {
        applications: document.getElementById('coolifyApplications'),
        services: document.getElementById('coolifyServices'),
        deployments: document.getElementById('coolifyDeployments')
    };
    Object.values(targets).forEach(list => addEmptyState(list, 'Esperando conexión con Coolify…'));
    addEmptyState(statusList, 'Comprobando conexión con Coolify…');

    try {
        // Check readiness first. Avoid three guaranteed 503 requests when no token exists.
        const status = await apiRequest('/api/v1/admin/coolify/status');
        const statusRow = document.createElement('article');
        statusRow.className = 'template-admin-row';
        const statusInfo = document.createElement('div');
        const statusTitle = document.createElement('b');
        statusTitle.textContent = status.connected ? 'Coolify conectado' : 'Coolify pendiente de conexión';
        const statusMeta = document.createElement('small');
        const reasons = {
            api_token_not_configured: 'Falta guardar COOLIFY_API_TOKEN como secreto en el servicio core de staging.',
            coolify_api_rejected_or_unavailable: 'Coolify ha rechazado el token o la API no está disponible. Comprueba permisos read y conectividad.',
            coolify_endpoint_misconfigured: 'El endpoint privado de Coolify no coincide con la configuración esperada.',
            coolify_api_timeout: 'Coolify no ha respondido dentro del tiempo permitido.',
            coolify_connection_failed: 'No se pudo completar la comprobación de conexión.'
        };
        statusMeta.textContent = status.connected
            ? 'Modo: solo lectura · Aplicaciones visibles: ' + (status.applications_visible ?? 0)
            : (reasons[status.reason] || 'La conexión todavía no está disponible.') + ' · No se ha modificado ningún recurso.';
        statusInfo.append(statusTitle, statusMeta);
        statusRow.appendChild(statusInfo);
        statusList.replaceChildren(statusRow);

        if (!status.connected) {
            Object.values(targets).forEach(list => addEmptyState(list, 'Los recursos aparecerán aquí cuando se configure y valide la conexión de solo lectura.'));
            return;
        }

        const [applications, services, deployments] = await Promise.all([
            apiRequest('/api/v1/admin/coolify/applications'),
            apiRequest('/api/v1/admin/coolify/services'),
            apiRequest('/api/v1/admin/coolify/deployments')
        ]);
        const definitions = [
            ['applications', applications.items || [], item => item.name || item.uuid || 'Aplicación',
                item => [item.application_status || item.status, item.git_branch, item.fqdn].filter(Boolean).join(' · ')],
            ['services', services.items || [], item => item.name || item.uuid || 'Servicio',
                item => [item.service_status || item.status, item.environment_name].filter(Boolean).join(' · ')],
            ['deployments', deployments.items || [], item => item.application_name || item.service_name || item.deployment_uuid || 'Despliegue',
                item => [item.status, item.commit_message || item.commit, item.created_at ? new Date(item.created_at).toLocaleString() : ''].filter(Boolean).join(' · ')]
        ];
        definitions.forEach(([key, items, getTitle, getMeta]) => {
            const list = targets[key];
            list.replaceChildren();
            if (!items.length) {
                addEmptyState(list, 'No hay elementos para mostrar.');
                return;
            }
            items.slice(0, 100).forEach(item => {
                const row = document.createElement('article');
                row.className = 'template-admin-row';
                const info = document.createElement('div');
                const title = document.createElement('b');
                title.textContent = getTitle(item);
                const meta = document.createElement('small');
                meta.textContent = getMeta(item) || 'Estado no informado';
                info.append(title, meta);
                row.appendChild(info);
                list.appendChild(row);
            });
        });
    } catch (error) {
        addEmptyState(statusList, 'No se pudo consultar Coolify: ' + error.message);
        Object.values(targets).forEach(list => addEmptyState(list, 'No se han podido cargar los datos.'));
    }
}

document.getElementById('refreshCoolifyAdmin')?.addEventListener('click', loadCoolifyAdminWorkspace);

document.getElementById('refreshAdmin').addEventListener('click', loadAdminWorkspace);
document.getElementById('refreshAdmin').addEventListener('click', loadCoolifyAdminWorkspace);


async function loadAdminActionProposals() {
    const list = document.getElementById('adminActionProposals');
    if (!list || currentUser?.role !== 'admin') return;
    try {
        const data = await apiRequest('/api/v1/admin/action-proposals?limit=100');
        list.replaceChildren();
        const proposals = data.proposals || [];
        if (!proposals.length) {
            addEmptyState(list, 'Todavía no hay propuestas administrativas.');
            return;
        }
        const statusLabels = {
            pending: 'Pendiente', approved: 'Aprobada · no ejecutada',
            rejected: 'Rechazada', expired: 'Caducada', cancelled: 'Cancelada'
        };
        const riskLabels = { low: 'Bajo', medium: 'Medio', high: 'Alto', critical: 'Crítico' };
        proposals.forEach(proposal => {
            const row = document.createElement('article');
            row.className = 'template-admin-row proposal-row';
            const info = document.createElement('div');
            info.className = 'proposal-info';
            const title = document.createElement('b');
            title.textContent = proposal.summary || proposal.action_name;
            const meta = document.createElement('small');
            meta.textContent = [
                proposal.action_name,
                proposal.resource_type + (proposal.resource_id ? ': ' + proposal.resource_id : ''),
                'Riesgo ' + (riskLabels[proposal.risk_level] || 'No indicado'),
                statusLabels[proposal.status] || proposal.status,
                proposal.created_at ? new Date(proposal.created_at).toLocaleString() : ''
            ].filter(Boolean).join(' · ');
            const safety = document.createElement('small');
            safety.className = 'proposal-safety';
            safety.textContent = proposal.execution_enabled ? 'Ejecución habilitada (estado inesperado)' : 'Sin ejecución · ' + (proposal.expires_at ? 'Caduca ' + new Date(proposal.expires_at).toLocaleString() : 'caducidad no disponible');
            info.append(title, meta, safety);
            row.appendChild(info);
            if (proposal.status === 'pending') {
                const controls = document.createElement('div');
                controls.className = 'proposal-actions';
                [
                    ['approved', 'Aprobar', 'secondary-action'],
                    ['rejected', 'Rechazar', 'danger-action'],
                    ['cancelled', 'Cancelar', 'secondary-action']
                ].forEach(([decision, label, style]) => {
                    const button = document.createElement('button');
                    button.type = 'button';
                    button.className = 'small-action ' + style;
                    button.textContent = label;
                    button.addEventListener('click', async () => {
                        const prompt = decision === 'approved'
                            ? '¿Aprobar esta propuesta? Esto NO ejecutará ninguna operación en Coolify.'
                            : '¿' + label + ' esta propuesta?';
                        if (!window.confirm(prompt)) return;
                        button.disabled = true;
                        try {
                            await apiRequest('/api/v1/admin/action-proposals/' + encodeURIComponent(proposal.id) + '/review', {
                                method: 'PATCH',
                                body: JSON.stringify({ decision })
                            });
                            await loadAdminActionProposals();
                        } catch (error) {
                            window.alert('No se pudo revisar la propuesta: ' + error.message);
                            button.disabled = false;
                        }
                    });
                    controls.appendChild(button);
                });
                row.appendChild(controls);
            }
            list.appendChild(row);
        });
    } catch (error) {
        addEmptyState(list, 'No se pudieron cargar las propuestas: ' + error.message);
    }
}

document.getElementById('createAdminProposalForm')?.addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const feedback = document.getElementById('adminProposalFeedback');
    const submit = form.querySelector('button[type="submit"]');
    submit.disabled = true;
    feedback.textContent = 'Guardando propuesta…';
    try {
        const idempotencyKey = window.crypto?.randomUUID
            ? window.crypto.randomUUID()
            : 'proposal-' + Date.now() + '-' + Math.random().toString(36).slice(2);
        await apiRequest('/api/v1/admin/action-proposals', {
            method: 'POST',
            body: JSON.stringify({
                action_name: data.get('action_name'),
                resource_type: data.get('resource_type'),
                resource_id: String(data.get('resource_id') || '').trim(),
                summary: String(data.get('summary') || '').trim(),
                parameters: {},
                idempotency_key: idempotencyKey
            })
        });
        feedback.textContent = 'Propuesta guardada. No se ha ejecutado ninguna operación.';
        form.reset();
        await loadAdminActionProposals();
    } catch (error) {
        feedback.textContent = 'No se pudo guardar la propuesta: ' + error.message;
    } finally {
        submit.disabled = false;
    }
});

document.getElementById('refreshAdminProposals')?.addEventListener('click', loadAdminActionProposals);

// ---------- Model Hub: administrator-only local model management ----------
function formatBytes(bytes) {
    if (bytes === null || bytes === undefined || !Number.isFinite(Number(bytes))) return 'No disponible';
    const value = Number(bytes);
    if (value >= 1024 ** 3) return (value / (1024 ** 3)).toFixed(1) + ' GiB';
    if (value >= 1024 ** 2) return (value / (1024 ** 2)).toFixed(0) + ' MiB';
    return value.toLocaleString() + ' bytes';
}

async function loadModelHub() {
    if (currentUser?.role !== 'admin') return;
    const installedList = document.getElementById('installedModels');
    const jobsList = document.getElementById('modelJobs');
    try {
        const [inventory, jobs, hardware, advice, serviceHealth] = await Promise.all([
            apiRequest('/api/v1/model-hub/installed'),
            apiRequest('/api/v1/model-hub/jobs'),
            apiRequest('/api/v1/system/hardware'),
            apiRequest('/api/v1/models/advisor'),
            apiRequest('/api/v1/system/services')
        ]);

        const hardwareSummary = document.getElementById('hardwareSummary');
        hardwareSummary.replaceChildren();
        const stats = [
            ['CPU disponible', `${hardware.cpu_cores} núcleos`],
            ['Carga media (1/5/15 min)', hardware.load_average_1_5_15 ? hardware.load_average_1_5_15.map(value => Number(value).toFixed(2)).join(' / ') : 'No disponible'],
            ['RAM total efectiva', formatBytes(hardware.ram_total_bytes)],
            ['RAM disponible efectiva', formatBytes(hardware.ram_available_bytes)],
            ['Límite RAM del contenedor', formatBytes(hardware.cgroup_memory_limit_bytes)],
            ['RAM usada por contenedor', formatBytes(hardware.cgroup_memory_current_bytes)],
            ['CPU quota del contenedor', hardware.cgroup_cpu_quota_cores ? hardware.cgroup_cpu_quota_cores + ' núcleos' : 'Sin límite detectado'],
            ['Disco libre', formatBytes(hardware.disk_free_bytes)],
            ['Tiempo activo', hardware.uptime_seconds === null ? 'No disponible' : Math.floor(hardware.uptime_seconds / 86400) + ' d ' + Math.floor((hardware.uptime_seconds % 86400) / 3600) + ' h'],
            ['GPU detectada', hardware.gpu_device_detected ? 'Sí · VRAM sin medir' : 'No detectada'],
            ['Temperatura', hardware.thermal_sensors?.length ? hardware.thermal_sensors.map(sensor => sensor.sensor + ': ' + sensor.celsius + ' °C').join(' · ') : 'Sensores no expuestos']
        ];
        stats.forEach(([label, value]) => {
            const row = document.createElement('div');
            row.className = 'hardware-stat';
            const name = document.createElement('span');
            name.textContent = label;
            const val = document.createElement('b');
            val.textContent = value;
            row.append(name, val);
            hardwareSummary.appendChild(row);
        });

        const serviceList = document.getElementById('systemServices');
        serviceList.replaceChildren();
        const serviceLabels = {
            database: 'Base de datos',
            ollama: 'Ollama',
            n8n: 'n8n',
            voice_worker: 'Transcripción local',
            searxng: 'Búsqueda web'
        };
        const statusLabels = {
            healthy: 'Disponible',
            unavailable: 'No disponible',
            unhealthy: 'Respuesta con error',
            not_configured: 'No configurado'
        };
        serviceHealth.services.forEach(service => {
            const row = document.createElement('article');
            row.className = 'hardware-stat';
            const name = document.createElement('span');
            name.textContent = serviceLabels[service.name] || service.name;
            const state = document.createElement('b');
            state.textContent = statusLabels[service.status] || service.status;
            state.className = 'service-status ' + service.status;
            row.append(name, state);
            serviceList.appendChild(row);
        });

        const adviceList = document.getElementById('modelAdvice');
        adviceList.replaceChildren();
        if (!advice.models.length) addEmptyState(adviceList, 'No hay modelos locales para evaluar.');
        advice.models.forEach(model => {
            const row = document.createElement('article');
            row.className = 'model-advice-row';
            const info = document.createElement('div');
            const title = document.createElement('b');
            title.textContent = model.name;
            const reason = document.createElement('small');
            reason.textContent = model.reason;
            info.append(title, reason);
            const state = document.createElement('span');
            state.className = 'advice-status ' + model.status;
            const labels = { recommended: 'Recomendado', limited: 'Con límites', not_recommended: 'No recomendado', incompatible: 'No compatible', unknown: 'Desconocido' };
            state.textContent = labels[model.status] || model.status;
            row.append(info, state);
            adviceList.appendChild(row);
        });

        installedList.replaceChildren();
        if (!inventory.models.length) addEmptyState(installedList, 'No hay modelos instalados.');
        inventory.models.forEach(model => {
            const nameValue = model.name || model.model || 'Modelo desconocido';
            const row = document.createElement('article');
            row.className = 'model-inventory-row';
            const info = document.createElement('div');
            const title = document.createElement('b');
            title.textContent = nameValue;
            const meta = document.createElement('small');
            meta.textContent = `${formatBytes(model.size)} · ${model.details?.format || 'Ollama local'}`;
            info.append(title, meta);
            row.appendChild(info);
            if (nameValue !== inventory.backup_model) {
                const remove = document.createElement('button');
                remove.className = 'small-action';
                remove.type = 'button';
                remove.textContent = 'Eliminar';
                remove.addEventListener('click', async () => {
                    if (!window.confirm(`¿Eliminar ${nameValue}? Esta acción borra el modelo local.`)) return;
                    try {
                        await apiRequest(`/api/v1/model-hub/installed/${encodeURIComponent(nameValue)}`, {
                            method: 'DELETE', body: JSON.stringify({ confirm: true })
                        });
                        loadModelHub();
                    } catch (error) { alert(error.message); }
                });
                row.appendChild(remove);
            } else {
                const protectedLabel = document.createElement('span');
                protectedLabel.className = 'advice-status recommended';
                protectedLabel.textContent = 'Respaldo protegido';
                row.appendChild(protectedLabel);
            }
            installedList.appendChild(row);
        });

        jobsList.replaceChildren();
        if (!jobs.jobs.length) addEmptyState(jobsList, 'No hay descargas registradas.');
        jobs.jobs.forEach(job => {
            const row = document.createElement('article');
            row.className = 'model-job-row';
            const info = document.createElement('div');
            const title = document.createElement('b');
            title.textContent = job.name;
            const meta = document.createElement('small');
            meta.textContent = `${job.status} · ${job.phase || ''} · ${job.progress_percent == null ? 'progreso sin porcentaje' : job.progress_percent + '%'}`;
            info.append(title, meta);
            row.appendChild(info);
            if (['queued', 'running', 'cancelling'].includes(job.status)) {
                const cancel = document.createElement('button');
                cancel.className = 'small-action';
                cancel.type = 'button';
                cancel.textContent = 'Cancelar';
                cancel.addEventListener('click', async () => {
                    try {
                        await apiRequest(`/api/v1/model-hub/jobs/${job.job_id}/cancel`, { method: 'POST' });
                        loadModelHub();
                    } catch (error) { alert(error.message); }
                });
                row.appendChild(cancel);
            }
            if (job.progress_percent != null) {
                const progress = document.createElement('div');
                progress.className = 'job-progress';
                const bar = document.createElement('span');
                bar.style.width = Math.max(0, Math.min(100, job.progress_percent)) + '%';
                progress.appendChild(bar);
                row.appendChild(progress);
            }
            jobsList.appendChild(row);
        });
    } catch (error) {
        addEmptyState(installedList, 'No se pudo cargar Model Hub: ' + error.message);
    }
}

document.getElementById('refreshModelHub').addEventListener('click', loadModelHub);
document.getElementById('pullModelForm').addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const feedback = document.getElementById('pullModelFeedback');
    const payload = {
        name: data.get('name').trim(),
        estimated_size_bytes: Math.round(Number(data.get('estimated_size_gib')) * (1024 ** 3)),
        context_length: Number(data.get('context_length')),
        quantization: data.get('quantization') || null,
        reserve_ram_gib: 4.0,
        confirm_limited: false
    };
    const startPull = (confirmLimited, confirmSizeEstimate) => apiRequest('/api/v1/model-hub/pull', {
        method: 'POST',
        body: JSON.stringify({ ...payload, confirm_limited: confirmLimited, confirm_size_estimate: confirmSizeEstimate })
    });
    try {
        let result = null;
        let confirmLimited = false;
        let confirmSizeEstimate = false;
        for (let attempt = 0; attempt < 3 && !result; attempt += 1) {
            try {
                result = await startPull(confirmLimited, confirmSizeEstimate);
            } catch (error) {
                if (error.status === 409 && error.detail?.requires_size_confirmation && !confirmSizeEstimate) {
                    const question = error.message + '\nEstimación introducida: ' + formatBytes(payload.estimated_size_bytes) +
                        '\nNo se pudo verificar el tamaño en el registro oficial. ¿Confirmas que la estimación es correcta?';
                    if (!window.confirm(question)) {
                        feedback.textContent = 'Descarga no iniciada. Comprueba el tamaño y vuelve a intentarlo.';
                        return;
                    }
                    confirmSizeEstimate = true;
                    continue;
                }
                if (error.status === 409 && error.detail?.requires_confirmation && !confirmLimited) {
                    const assessment = error.detail.assessment || {};
                    const question = error.message + '\nRAM estimada: ' + formatBytes(assessment.estimated_runtime_ram_bytes) +
                        '\nEspacio estimado: ' + formatBytes(assessment.estimated_disk_bytes) +
                        '\n\n¿Confirmas la descarga con estos límites?';
                    if (!window.confirm(question)) {
                        feedback.textContent = 'Descarga no iniciada. Puedes elegir un modelo más pequeño.';
                        return;
                    }
                    confirmLimited = true;
                    continue;
                }
                throw error;
            }
        }
        if (!result) throw new Error('No se pudo confirmar la descarga.');
        feedback.textContent = result.duplicate
            ? 'La descarga ya estaba en curso.'
            : 'Descarga en cola. Evaluación: ' + (result.assessment?.status || 'correcta') +
              ' · Tamaño: ' + (result.size_source || 'estimación') + '.';
        loadModelHub();
    } catch (error) {
        feedback.textContent = error.message;
    }
});

document.getElementById('modelSearchForm').addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const query = new FormData(form).get('q').trim();
    const list = document.getElementById('modelCatalog');
    addEmptyState(list, 'Buscando en Hugging Face…');
    try {
        const data = await apiRequest(`/api/v1/model-hub/catalog/search?q=${encodeURIComponent(query)}&limit=20`);
        list.replaceChildren();
        if (!data.results.length) addEmptyState(list, 'No se encontraron modelos.');
        data.results.forEach(model => {
            const row = document.createElement('article');
            row.className = 'catalog-result';
            const info = document.createElement('div');
            info.className = 'catalog-meta';
            const title = document.createElement('b');
            title.textContent = model.id || 'Modelo sin identificador';
            const meta = document.createElement('small');
            meta.textContent = `Licencia: ${model.license || 'no declarada'} · Descargas: ${model.downloads ?? 'N/D'} · Likes: ${model.likes ?? 'N/D'} · Compatibilidad Ollama: no verificada`;
            const activity = document.createElement('small');
            activity.textContent = model.last_modified ? 'Última modificación: ' + new Date(model.last_modified).toLocaleDateString() : 'Actividad no disponible';
            info.append(title, meta, activity);
            if (model.url) {
                const link = document.createElement('a');
                link.href = model.url;
                link.target = '_blank';
                link.rel = 'noopener noreferrer';
                link.textContent = 'Ver repositorio';
                info.appendChild(link);
            }
            row.appendChild(info);
            list.appendChild(row);
        });
    } catch (error) { addEmptyState(list, 'Error al buscar modelos: ' + error.message); }
});


// Keep admin controls invisible for non-admin accounts.
const originalShowApp = showApp;
showApp = function(user, token) {
    originalShowApp(user, token);
    document.getElementById('adminNav').classList.toggle('hidden', user.role !== 'admin');
    document.getElementById('modelsNav').classList.toggle('hidden', user.role !== 'admin');
    showWorkspaceView('home');
};
