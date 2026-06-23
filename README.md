# Vortex Chat — Real-Time Chat Application
# ================================================

A fully-featured, Slack-inspired real-time chat desktop application built with Python.

## Project Structure

```
real-time-chat-app/
├── server/
│   ├── __init__.py
│   ├── main.py          ← WebSocket server (ws://localhost:8765)
│   ├── database.py      ← SQLAlchemy models (User, Channel, Message)
│   ├── auth.py          ← Password hashing & token utilities
│   └── config.py        ← Centralised configuration
├── client/
│   ├── __init__.py
│   └── app.py           ← Vortex GUI (CustomTkinter, dark theme)
├── database/
│   └── chat.db          ← SQLite database (auto-created on first run)
├── assets/              ← Static assets (icons, images)
├── run_server.py        ← Server launcher
├── run_client.py        ← Client launcher
├── migrate.py           ← DB initialisation script
├── requirements.txt     ← All dependencies
└── .env.example         ← Environment config template
```

## Quick Start

### 1. Install dependencies

```powershell
pip install -r requirements.txt
```

### 2. Initialise the database (optional — auto-done on server start)

```powershell
python migrate.py
```

### 3. Start the WebSocket server

```powershell
python run_server.py
```

### 4. Launch the chat client (in a new terminal)

```powershell
python run_client.py
```

### 5. Open more clients!

Open as many client windows as you want — all messages are broadcast in real-time.

## Features

- **Real-time messaging** via WebSockets
- **User registration & login** with bcrypt password hashing
- **Persistent message history** stored in SQLite
- **Multiple channels** (general, random, engineering, design, marketing)
- **Create new channels** from the sidebar
- **Typing indicators** — see when others are typing
- **Dark Slack-like UI** with smooth animations
- **User presence** (online/offline status)
- **Message grouping** — consecutive messages from same user are grouped
- **System messages** — join/leave notifications

## WebSocket Protocol

All messages are JSON with an `action` field:

| Action | Direction | Description |
|--------|-----------|-------------|
| `register` | Client→Server | Create a new account |
| `login` | Client→Server | Authenticate |
| `get_channels` | Client→Server | List all channels |
| `join_channel` | Client→Server | Subscribe to a channel |
| `send_message` | Client→Server | Post a message |
| `create_channel` | Client→Server | Create a new channel |
| `typing` | Client→Server | Broadcast typing indicator |
| `delete_message` | Client→Server | Soft-delete a message |

## Database Models

- **User** — username, display_name, email, password_hash, avatar_color, status
- **Channel** — name, description, is_private, is_dm, created_by
- **Message** — channel_id, author_id, content, message_type, is_edited, is_deleted, reply_to_id
- **ChannelMember** — channel_id, user_id, role, joined_at, last_read_at

## Configuration

Copy `.env.example` to `.env` and adjust values:

```powershell
copy .env.example .env
```

Key settings: `CHAT_HOST`, `CHAT_PORT`, `SECRET_KEY`
