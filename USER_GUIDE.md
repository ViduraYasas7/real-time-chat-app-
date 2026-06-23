# Vortex Chat -- User Guide

## Table of Contents
1. [Starting the App](#1-starting-the-app)
2. [Creating an Account / Signing In](#2-creating-an-account--signing-in)
3. [Understanding the Layout](#3-understanding-the-layout)
4. [Joining a Channel](#4-joining-a-channel)
5. [Creating a New Channel](#5-creating-a-new-channel)
6. [Sending Messages](#6-sending-messages)
7. [Editing & Deleting Messages](#7-editing--deleting-messages)
8. [Emoji Reactions](#8-emoji-reactions)
9. [Direct Messages (DMs)](#9-direct-messages-dms)
10. [Members Panel](#10-members-panel)
11. [Search Messages](#11-search-messages)
12. [Unread Badges & Notifications](#12-unread-badges--notifications)
13. [User Roles](#13-user-roles)
14. [Keyboard Shortcuts](#14-keyboard-shortcuts)

---

## 1. Starting the App

You need **two terminals open at the same time**.

**Terminal 1 -- Start the server first:**
```
python run_server.py
```

**Terminal 2 -- Launch the chat window:**
```
python run_client.py
```

> Always start the server BEFORE the client.

---

## 2. Creating an Account / Signing In

### Register (first time):
1. Click the **"Register"** tab
2. Fill in: **Username** (3-32 chars) + **Display Name** + **Password** (6+ chars)
3. Click **"Create Account"**

> The FIRST user to register automatically becomes **Admin**.

### Sign In (returning):
1. Stay on **"Sign In"** tab
2. Enter **Username** and **Password**
3. Press **Enter** or click **"Sign In"**

---

## 3. Understanding the Layout

```
+------------------+------------------------------------+----------+
|  Vortex     [.]  |  # channel-name    [Search] [Members]         |
+------------------+------------------------------------+----------+
|  CHANNELS   [+]  |                                    | Members  |
|  # general       |  Messages appear here              | User1 .  |
|  # random        |                                    | User2 .  |
|  # engineering   |  [hover: + reaction button]        | [DM btn] |
|  ----------------+------------------------------------+----------+
|  DIRECT MESSAGES |  [typing indicator]                           |
|  @ John Doe  .   |  [Type a message...]         [Send]          |
|  ----------------+----------------------------------------------+
|  YourName        |
|  online | ADMIN  |
+------------------+
```

| Area | What it does |
|------|-------------|
| **Left sidebar - CHANNELS** | All public + your private channels |
| **Left sidebar - DIRECT MESSAGES** | Your 1-on-1 private conversations |
| **[+] button** | Creates a new channel (public or private) |
| **Top header** | Channel name, search bar, members toggle |
| **Message area** | Scrollable chat with reactions |
| **Right sidebar** | Members panel with online status |
| **Bottom input** | Type and send messages |

---

## 4. Browsing and Joining Channels

You can browse all available channels and join them dynamically.

### Channel Browser:
1. Click the **[+]** button next to **CHANNELS** in the sidebar.
2. Select **"Browse Channels"** from the modal (or search channels by name).
3. The channel browser lists all public and restricted channels with descriptions and member counts.

### Channel Types & Visibility:
- **Public**: Anyone can view and join. Click **"Join Channel"** in the browser to start chatting immediately.
- **Restricted**: Anyone can view the channel's messages, but sending messages requires membership. Clicking **"Request Access"** submits a join request to the channel admins.
- **Private**: Hidden from the channel browser. Users must be manually added by an admin.

### View-Only Channel Mode:
If you click a Restricted channel in your sidebar that you haven't been approved for, it will open in **"👁 View Only"** mode:
- A grey banner or eye icon indicates you are in view-only mode.
- The message input field at the bottom is disabled and displays: `"View Only - Click here to request access"`.
- Clicking this input box will automatically submit a join request to the channel admins.

---

## 5. Creating a New Channel

> [!NOTE]
> Creating new channels is restricted to **Global Super Admins** to prevent clutter.

1. If you are a Super Admin, click the **Gear icon (Admin Panel)** next to the channel title or in your profile footer.
2. Select the **"Create Channel"** tab.
3. Fill in:

| Field | Description |
|-------|-------------|
| **Channel name** | Required -- lowercase, hyphens for spaces |
| **Description** | Optional |
| **Visibility** | Select **Public** (anyone can join) or **Restricted** (requires approval to message) |
| **Channel Admin** | Choose who will be the initial admin for the channel |

4. Click **"Create Channel"**.

---

## 6. Sending Messages

- Type in the bottom text box
- **Enter** = send message
- **Shift+Enter** = new line
- Click **Send** button
- Max 4,000 characters per message
- Subject to **Rate Limiting** (see [Rate Limiting](#15-rate-limiting))

---

## 7. Editing & Deleting Messages

**Right-click any message** to see the context menu:

| Option | Who can use it |
|--------|---------------|
| **Copy Text** | Everyone |
| **Edit Message** | Only the message author |
| **Delete Message** | Author, or Channel/Global Admin (any message) |

### Editing:
1. Right-click your message -> "Edit Message"
2. A dialog opens with the current text
3. Modify the text and click "Save Changes"
4. The message updates for everyone with an "(edited)" tag

### Deleting:
1. Right-click -> "Delete Message"
2. Confirm in the dialog
3. The message shows "[Message deleted]" for everyone

---

## 8. Emoji Reactions

### Adding a reaction:
1. **Hover over any message** -- a "+" button appears on the right
2. Click it to open the **emoji picker**
3. Choose from: thumbs up, heart, laughing, surprised, sad, fire
4. The reaction appears below the message with a count

### Toggling reactions:
- Click an **existing reaction pill** to add/remove your reaction
- Your reactions are highlighted
- Counts update in real-time for all users

---

## 9. Direct Messages (DMs)

### Starting a DM:
1. Open the **Members panel** (click "Members" in the header)
2. Hover over a user -> click the **"DM"** button
3. A private 1-on-1 conversation opens
4. The DM appears in the **DIRECT MESSAGES** section of the sidebar

### DM features:
- Same as regular channels (messages, reactions, edit, delete)
- Header shows `@ Username` instead of `# channel-name`
- Only visible to the two participants
- Unread badges appear on DMs too
- DMs do not require approval and default to approved membership status immediately

---

## 10. Members Panel

Click **"Members"** in the channel header to show/hide the right sidebar.

Each member entry shows:
- **Colored avatar** with initials
- **Username** and **role badge** (ADMIN if applicable)
- **Green dot** = online, **grey dot** = offline
- **"DM" button** on hover to start a private chat

Members are sorted: online users first, then by role.

---

## 11. Search Messages

1. Click the **search bar** in the header (or press **Ctrl+F**)
2. Type your search query (minimum 2 characters)
3. Press **Enter** to search
4. Results appear in the message area
5. Press **Escape** to close search and return to the channel

Search looks through all messages in the current channel.

---

## 12. Unread Badges & Notifications

### Unread badges:
- When a new message arrives in a channel you're NOT viewing, a **red badge** appears on that channel
- The badge shows the unread count (max 99)
- Badge disappears when you join that channel and mark it read

### Desktop notifications:
- A Windows toast notification pops up when someone messages a channel you're in but not viewing
- Rate-limited to 1 notification every 5 seconds
- Requires the `plyer` package (installed automatically)

---

## 13. User Roles and Channel Permissions

Vortex Chat utilizes two tiers of permissions: **Global Roles** and **Channel-Level Memberships**.

### Global Roles:
- **Super Admin**: The first user to register on the server automatically receives this role. Super Admins bypass all channel access restrictions, can create/delete channels, approve/reject requests globally, and manage member roles.
- **User**: Standard users who can join public channels, request access to restricted channels, and chat.

### Channel-Level Roles (for Restricted/Private channels):
- **Channel Admin**: Assigned during channel creation or promoted by other admins. Can review join requests and manage channel memberships.
- **Member**: Approved participant who can send and edit/delete their own messages.
- **Viewer**: Read-only participant who can view history but cannot post messages until approved.

---

## 14. Admin Panel & Moderation

Channel Admins and Super Admins can manage their channels using the **Admin Panel** (accessed via the **Gear icon** at the top right of the channel header).

The Admin Panel has three tabs:
1. **Pending Requests**: Lists all users who requested access to restricted channels. Admins can click **"Approve"** (instantly granting chat permissions and posting a join message) or **"Reject"**.
2. **Channel Members**: Displays all members of the currently selected channel. Admins can:
   - Change a member's channel role (e.g., promote to **Admin** or demote to **Member**).
   - Change a member's status (**Approved**, **Pending**, or **Rejected**).
   - Click **"Remove User"** to kick them from the channel.
3. **Create Channel**: (Super Admins only) Used to create new channels.

---

## 15. Rate Limiting

To prevent spam, Vortex Chat implements a server-side sliding-window rate limiter:
- A user is allowed a maximum of **10 messages within any 10-second window**.
- If this threshold is exceeded, sending messages is temporarily blocked, and a warning is returned.
- Blocked attempts are recorded in the security audit logs (`security_logs` table).

---

## 16. Keyboard Shortcuts

| Shortcut | Action |
|----------|--------|
| **Enter** | Send message |
| **Shift+Enter** | New line in message |
| **Ctrl+F** | Focus search bar |
| **Escape** | Close search / dialogs |
| **Right-click message** | Context menu (Edit/Delete/Copy) |

---

## Quick Start Reference

```
Action                      How to do it
----------------------------------------------
Start server              python run_server.py
Open chat                 python run_client.py
Register                  Register tab in login dialog
Sign in                   Username + Password + Enter
Join channel              Click channel in sidebar, or Browse Channels
Create channel            Admin Panel -> Create Channel (Super Admin)
Send message              Type + Enter
Edit message              Right-click -> Edit Message
Delete message            Right-click -> Delete Message
Copy message              Right-click -> Copy Text
React to message          Hover message -> click +
Start DM                  Members panel -> hover -> DM
Search                    Ctrl+F -> type -> Enter
Toggle members panel      Click "Members" in header
Open Admin Panel          Click Gear icon in header (Admins only)
```

