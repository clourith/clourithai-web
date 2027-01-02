# Telegram integration through n8n

Telegram is an optional messaging channel. The ClourithAI web interface remains
the primary control surface. The initial integration uses the existing n8n
instance and the local Ollama model; it does not expose Ollama to the internet.
Before enabling the workflow, verify that the n8n container can reach Ollama
through a private Docker network. Network membership and service DNS must be
checked on the actual VPS; this repository does not assume they are already set up.

## Import the prepared workflow

An importable, inactive workflow is provided at
[`n8n/workflows/clourithai-telegram-local-ollama.json`](../../n8n/workflows/clourithai-telegram-local-ollama.json).

1. In n8n, open **Overview** and use the workflow menu to choose **Import from File**.
2. Select the JSON workflow file above after downloading it from this repository.
3. Open the **Telegram Trigger** node and choose the Telegram API credential you
   already created. Do the same in **Reply in Telegram**.
4. Open **Validate private owner** and replace
   `REPLACE_WITH_YOUR_NUMERIC_TELEGRAM_USER_ID` with your own numeric Telegram
   user ID. Until this is replaced, the workflow rejects every message.
5. The **Ask local Ollama** node currently uses
   `http://ollama:11434/api/chat` and model `qwen2.5:3b`. Verify that the n8n
   container can resolve and reach the Ollama service by that hostname on a
   private Docker network. If the actual internal hostname differs, change the
   URL to the verified private hostname. Never publish port 11434 to the internet.
6. Save and test with your own private Telegram chat. Keep the workflow inactive
   until the owner allowlist, Telegram credentials, and private Ollama network
   have all been verified.

The exported workflow contains no Telegram token or credential secret. n8n
stores the credential separately; imported nodes may require you to select it.

## Current scope and security

- Receives Telegram message updates, accepts only a private chat from the
  configured owner ID, rejects groups/channels, empty messages and text over
  4,000 characters, then calls the local Ollama chat API and replies.
- The owner check is fail-closed: a missing or unedited placeholder rejects
  every incoming message.
- Keep workflow execution data retention minimal. Do not save bot tokens or
  full private messages in logs unnecessarily.
- This first phase is a text-only messaging bridge. It does not yet reuse
  ClourithAI's authenticated conversation history, files, per-user model grants,
  or Coolify tools. Do not pass the ClourithAI service token to n8n or make
  `/api/v1/chat` public. A dedicated, user-bound Telegram gateway is required
  before Telegram can invoke authenticated ClourithAI actions.
- Store the Telegram token as an n8n credential, never in the workflow export,
  Git repository, frontend, or chat.
- Test with the owner's account only. Confirm that a second Telegram account,
  a group message, and a channel message are rejected before enabling the
  workflow.
