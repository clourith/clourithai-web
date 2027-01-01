# Telegram integration through n8n

Telegram is an optional messaging channel. The ClourithAI web interface remains
the primary control surface. The initial integration uses the existing n8n
instance and the local Ollama model; it does not expose Ollama to the internet.
Before enabling the workflow, verify that the n8n container can reach Ollama
through a private Docker network. Network membership and service DNS must be
checked on the actual VPS; this repository does not assume they are already set up.

## Current scope

- Telegram messages are received by an n8n Telegram Trigger.
- n8n uses a Telegram credential stored in n8n's credential store.
- Restrict the workflow to the owner's numeric Telegram user ID and private
  chats. Reject groups, channels, unknown users, empty messages and oversized
  input before invoking the model.
- Use the local Ollama chat model available on the private Docker network.
- Send the model response back with a Telegram Send Message node.
- Keep the workflow disabled until the allowlist and credentials are configured.

This first phase is a messaging bridge to the local model. It does not yet
reuse ClourithAI's authenticated conversation history, files, per-user model
grants, or Coolify tools. Do not pass the ClourithAI service token to n8n or
make /api/v1/chat public. A dedicated, user-bound Telegram gateway is required
before Telegram can invoke authenticated ClourithAI actions.

## Setup

1. Open [BotFather](https://t.me/BotFather) in Telegram and create a bot with
   /newbot. Copy the token directly into an n8n Telegram credential. Never
   paste it into a chat, workflow export, Git repository, or frontend field.
2. Open the existing [n8n panel](https://n8n.clourithai.es) and create a
   Telegram API credential using that bot token.
3. Create a workflow with these nodes:
   - **Telegram Trigger**: receive message updates.
   - **IF / Code validation**: accept only private chats, require the
     sender's numeric Telegram user ID to equal the owner's allowed ID, require
     the chat ID to equal the owner's private chat ID, and reject messages
     longer than 4,000 characters.
   - **Ollama Chat Model / AI Agent**: use the existing private Ollama service
     and an administrator-selected installed model. Do not add tools that can
     control infrastructure in this initial bridge.
   - **Telegram Send Message**: reply to the originating private chat. Split
     long replies to Telegram's message-size limit rather than silently
     truncating them.
4. Keep workflow execution data retention minimal. Do not save bot tokens or
   full private messages in logs unnecessarily.
5. Test with the owner's account only. Confirm that a second Telegram account,
   a group message, and a channel message are rejected.
6. Enable the workflow only after all checks pass.

## Network and security

- Telegram webhooks require the public HTTPS n8n URL. Do not expose Ollama's
  port 11434 publicly.
- n8n must reach Ollama only over a private Docker network. Confirm the n8n
  container is attached to that network and can resolve the Ollama service name;
  do not solve connectivity by publishing port 11434 publicly.
- Store the Telegram token as an n8n credential, not an environment variable
  printed in logs or a workflow field committed to Git.
- Do not use the broad ClourithAI API_TOKEN as a workaround for user
  authentication. Service tokens are deliberately blocked from user-scoped
  chat endpoints.
- The initial bridge is text-only. File, voice, admin, automation and Coolify
  operations remain in the ClourithAI web interface until a dedicated
  authenticated Telegram gateway with per-user authorization and audit events
  is implemented.

## Status

Provider discovery reports Telegram as available through n8n with manual
configuration required. No bot token, webhook, workflow, or production
configuration is created by this code change.