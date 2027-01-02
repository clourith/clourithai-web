# Forward a web-chat answer to Telegram

The web chat can forward an assistant response to the administrator's private Telegram chat.
Forwarding is explicit: the administrator presses **Enviar a Telegram** on an assistant
response. Messages are not sent automatically.

## Staging configuration

Set these environment variables on the isolated ClourithAI v4 `core` service in Coolify:

- `TELEGRAM_BOT_TOKEN`: the bot token from BotFather. Store it as a secret.
- `TELEGRAM_OWNER_CHAT_ID`: the numeric ID of the administrator's private Telegram chat.

Do not put either value in Git, the frontend, workflow JSON, or chat messages. The backend
never returns either value from its status endpoint. The delivery API is administrator-only,
requires the authenticated session's CSRF token, and accepts plain text only (up to 4,000
characters). It sends to the configured owner chat only; callers cannot choose a destination.

After changing the staging environment, redeploy only the v4 staging `core` service. Do not
change the existing production Open WebUI or n8n services.

## Use

1. Open the ClourithAI v4 web chat and sign in as the administrator.
2. Ask ClourithAI a question.
3. On the assistant's response, press **Enviar a Telegram**.
4. Confirm the delivery status in the web chat and the private Telegram conversation.

The existing n8n Telegram-to-Ollama workflow remains a separate inbound channel. This
feature sends a selected web-chat response directly through the Telegram Bot API; it does
not expose Ollama or the bot token to the browser.
