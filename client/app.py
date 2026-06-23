"""
app.py - Vortex GUI Client for the Real-Time Chat Application.

A dark-themed, Slack-inspired desktop chat client built with CustomTkinter.

Features:
  - Multi-tenant company-scoped workspace
  - Admin signup (creates company + generates 4-digit code)
  - Member signup (joins via company code)
  - Role system: Lead Admin (OWNER), Channel Admin (ADMIN), Member
  - Right-click context menu (Edit / Delete / Copy)
  - Members panel (right sidebar with online status)
  - Direct Messages section in sidebar
  - Public/Private channel creation
  - Emoji reactions on messages
  - Unread message badges
  - Message search (Ctrl+F)
  - Desktop notifications
  - Organization management panel (lead_admin only)
"""

import json
import os
import queue
import sys
import threading
import time
import tkinter as tk
from datetime import datetime, timezone
from typing import Dict, List, Optional

import customtkinter as ctk
import websocket  # websocket-client library

# Try to import plyer for desktop notifications
try:
    from plyer import notification as desktop_notify
    HAS_NOTIFICATIONS = True
except ImportError:
    HAS_NOTIFICATIONS = False

# ---------------------------------------------------------------------------
# Theme / Palette
# ---------------------------------------------------------------------------
COLORS = {
    # Sidebar
    "sidebar_bg":      "#1A1D21",
    "sidebar_hover":   "#27292D",
    "sidebar_active":  "#3D3F44",
    "sidebar_text":    "#C9D1D9",
    "sidebar_muted":   "#8B949E",
    # Main area
    "main_bg":         "#212529",
    "header_bg":       "#1C1F23",
    "input_bg":        "#2A2D31",
    "input_border":    "#3A3D42",
    # Message bubbles
    "msg_bg_self":     "#1B3A5C",
    "msg_bg_other":    "#282C34",
    "msg_text":        "#E6EDF3",
    "msg_muted":       "#8B949E",
    "msg_timestamp":   "#636E7B",
    # Accent / brand
    "accent":          "#7C5CBF",
    "accent_hover":    "#9370DB",
    "accent_light":    "#B088F9",
    "online_green":    "#23D160",
    "away_yellow":     "#FFDD57",
    "dnd_red":         "#FF3860",
    "offline_grey":    "#555555",
    # Status bar
    "status_bg":       "#161819",
    # Dividers
    "divider":         "#2D3035",
    # Unread badge
    "badge_bg":        "#E01E5A",
    "badge_text":      "#FFFFFF",
    # Reaction
    "reaction_bg":     "#2D3139",
    "reaction_active": "#3D4250",
    "reaction_border": "#4A4F5A",
    # Members panel
    "members_bg":      "#1E2126",
    # Search
    "search_bg":       "#2A2D31",
    # Role badge colours
    "owner_badge":     "#D4A017",   # gold for lead_admin
    "admin_badge":     "#7C5CBF",   # purple for channel_admin
}

FONTS = {
    "title":      ("Segoe UI", 16, "bold"),
    "sidebar_hd": ("Segoe UI", 11, "bold"),
    "sidebar":    ("Segoe UI", 12),
    "channel_hd": ("Segoe UI", 15, "bold"),
    "msg_author": ("Segoe UI", 12, "bold"),
    "msg_body":   ("Segoe UI", 12),
    "msg_time":   ("Segoe UI", 9),
    "input":      ("Segoe UI", 13),
    "button":     ("Segoe UI", 12, "bold"),
    "small":      ("Segoe UI", 10),
    "badge":      ("Segoe UI", 9, "bold"),
    "emoji":      ("Segoe UI Emoji", 16),
    "emoji_sm":   ("Segoe UI Emoji", 12),
    "role_badge": ("Segoe UI", 8, "bold"),
}

WS_URL = "ws://localhost:8765"

EMOJI_LIST = ["\U0001f44d", "\u2764\ufe0f", "\U0001f602", "\U0001f62e", "\U0001f622", "\U0001f525"]

AVATAR_COLORS = [
    "#7C5CBF", "#E01E5A", "#0077B5", "#00A896",
    "#F4A261", "#E76F51", "#264653", "#2A9D8F",
]


def avatar_color_for(username: str) -> str:
    idx = sum(ord(c) for c in username) % len(AVATAR_COLORS)
    return AVATAR_COLORS[idx]


def format_timestamp(iso_str: Optional[str]) -> str:
    if not iso_str:
        return ""
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        now = datetime.now(timezone.utc)
        if dt.date() == now.date():
            return dt.strftime("%I:%M %p").lstrip("0")
        return dt.strftime("%b %d, %I:%M %p").lstrip("0")
    except ValueError:
        return ""


def _role_badge_info(role: str) -> Optional[tuple]:
    """Return (badge_text, badge_color) or None if no badge needed."""
    if role == "lead_admin":
        return ("OWNER", COLORS["owner_badge"])
    if role in ("channel_admin", "admin", "super_admin"):
        return ("ADMIN", COLORS["admin_badge"])
    return None


def _check_password_strength(password: str) -> str:
    """Return a strength label: 'weak', 'fair', 'strong'."""
    if len(password) < 8:
        return "weak"
    has_upper = any(c.isupper() for c in password)
    has_digit = any(c.isdigit() for c in password)
    if has_upper and has_digit and len(password) >= 10:
        return "strong"
    if has_upper or has_digit:
        return "fair"
    return "weak"


# ---------------------------------------------------------------------------
# WebSocket thread
# ---------------------------------------------------------------------------

class WSThread(threading.Thread):
    """Background thread managing the WebSocket connection."""

    def __init__(self, url: str, in_queue: queue.Queue, out_queue: queue.Queue):
        super().__init__(daemon=True)
        self.url = url
        self.in_q = in_queue
        self.out_q = out_queue
        self._ws: Optional[websocket.WebSocketApp] = None
        self._stop_event = threading.Event()
        self._connected = threading.Event()

    def run(self):
        while not self._stop_event.is_set():
            self._ws = websocket.WebSocketApp(
                self.url,
                on_open=self._on_open,
                on_message=self._on_message,
                on_error=self._on_error,
                on_close=self._on_close,
            )
            self._ws.run_forever(reconnect=5)
            if not self._stop_event.is_set():
                time.sleep(3)

    def _on_open(self, ws):
        self._connected.set()
        self.in_q.put({"status": "connected"})
        threading.Thread(target=self._sender_loop, daemon=True).start()

    def _sender_loop(self):
        while self._connected.is_set():
            try:
                payload = self.out_q.get(timeout=0.5)
                if payload is None:
                    break
                if self._ws:
                    self._ws.send(json.dumps(payload))
            except queue.Empty:
                pass

    def _on_message(self, ws, raw):
        try:
            data = json.loads(raw)
            self.in_q.put(data)
        except json.JSONDecodeError:
            pass

    def _on_error(self, ws, error):
        self.in_q.put({"status": "error", "message": str(error)})

    def _on_close(self, ws, code, msg):
        self._connected.clear()
        self.in_q.put({"status": "disconnected"})

    def send(self, payload: dict):
        self.out_q.put(payload)

    def stop(self):
        self._stop_event.set()
        self.out_q.put(None)
        if self._ws:
            self._ws.close()


# ---------------------------------------------------------------------------
# Helper widgets
# ---------------------------------------------------------------------------

class ScrollableMessageFrame(ctk.CTkScrollableFrame):
    """A scrollable container for chat messages."""

    def __init__(self, master, app_ref=None, **kwargs):
        super().__init__(
            master,
            fg_color=COLORS["main_bg"],
            scrollbar_button_color=COLORS["sidebar_active"],
            scrollbar_button_hover_color=COLORS["accent"],
            **kwargs,
        )
        self.grid_columnconfigure(0, weight=1)
        self._row = 0
        self._app = app_ref
        self._message_widgets: Dict[int, dict] = {}

    def clear(self):
        for widget in self.winfo_children():
            widget.destroy()
        self._row = 0
        self._message_widgets.clear()

    def add_message(self, msg: dict, is_own: bool = False, show_header: bool = True):
        """Render a single message bubble with context menu and reactions."""
        msg_id = msg.get("id")
        author = msg.get("author_display_name") or msg.get("author_username") or "Unknown"
        username = msg.get("author_username", "?")
        content = msg.get("content", "")
        timestamp = format_timestamp(msg.get("created_at"))
        color = msg.get("author_avatar_color") or avatar_color_for(username)
        is_edited = msg.get("is_edited", False)
        author_role = msg.get("author_role", "member")
        reactions = msg.get("reactions", [])
        reply_data = msg.get("reply_to_message")
        attachments = msg.get("attachments") or []
        message_type = msg.get("message_type", "text")

        row = self._row

        msg_frame = ctk.CTkFrame(self, fg_color="transparent", corner_radius=0)
        msg_frame.grid(row=row, column=0, sticky="ew", padx=8, pady=(2, 0))
        msg_frame.grid_columnconfigure(1, weight=1)

        if show_header:
            avatar_frame = ctk.CTkFrame(msg_frame, width=36, height=36, corner_radius=18, fg_color=color)
            avatar_frame.grid(row=0, column=0, rowspan=6, padx=(4, 8), pady=(6, 2), sticky="n")
            avatar_frame.grid_propagate(False)
            initials = (author[:2]).upper()
            ctk.CTkLabel(avatar_frame, text=initials, font=("Segoe UI", 12, "bold"),
                         text_color="#FFFFFF").place(relx=0.5, rely=0.5, anchor="center")
        else:
            ctk.CTkLabel(msg_frame, text="", width=44).grid(row=0, column=0, padx=0)

        c1_row = 0

        if show_header:
            header_frame = ctk.CTkFrame(msg_frame, fg_color="transparent")
            header_frame.grid(row=c1_row, column=1, sticky="w", padx=0, pady=(6, 0))
            ctk.CTkLabel(
                header_frame, text=author, font=FONTS["msg_author"],
                text_color="#FFFFFF" if is_own else COLORS["accent_light"],
            ).pack(side="left", padx=(0, 4))

            badge_info = _role_badge_info(author_role)
            if badge_info:
                badge_text, badge_color = badge_info
                badge = ctk.CTkLabel(
                    header_frame, text=badge_text, font=FONTS["role_badge"],
                    text_color="#FFFFFF", fg_color=badge_color, corner_radius=4,
                    width=44, height=16,
                )
                badge.pack(side="left", padx=(0, 6))

            ts_text = f"(edited) {timestamp}" if is_edited else timestamp
            ctk.CTkLabel(
                header_frame, text=ts_text, font=FONTS["msg_time"],
                text_color=COLORS["msg_timestamp"],
            ).pack(side="left")
            c1_row += 1

        if reply_data:
            reply_frame = ctk.CTkFrame(msg_frame, fg_color=COLORS["msg_bg_other"], corner_radius=6)
            reply_frame.grid(row=c1_row, column=1, sticky="w", padx=0, pady=(2, 4))
            
            accent_bar = ctk.CTkFrame(reply_frame, width=3, fg_color=COLORS["accent"], corner_radius=0)
            accent_bar.pack(side="left", fill="y", padx=(0, 6))
            
            info_frame = ctk.CTkFrame(reply_frame, fg_color="transparent")
            info_frame.pack(side="left", fill="both", expand=True, padx=(0, 8), pady=2)
            
            rep_author = reply_data.get("author_display_name") or reply_data.get("author_username") or "Unknown"
            rep_content = reply_data.get("content") or ""
            if reply_data.get("message_type") == "voice":
                rep_content = "🎤 Voice message"
            elif not rep_content and reply_data.get("attachments"):
                rep_content = "📎 Attached file"
            if len(rep_content) > 60:
                rep_content = rep_content[:60] + "..."
                
            ctk.CTkLabel(info_frame, text=rep_author, font=FONTS["role_badge"], text_color=COLORS["accent_light"]).pack(anchor="w")
            ctk.CTkLabel(info_frame, text=rep_content, font=FONTS["small"], text_color=COLORS["msg_muted"]).pack(anchor="w")
            c1_row += 1

        content_label = None
        if content:
            content_label = ctk.CTkLabel(
                msg_frame, text=content, font=FONTS["msg_body"],
                text_color=COLORS["msg_text"], wraplength=520,
                justify="left", anchor="w",
            )
            content_label.grid(row=c1_row, column=1, sticky="w", padx=0, pady=(0, 2))
            c1_row += 1

        if message_type == "voice" and attachments:
            att = attachments[0]
            voice_frame = ctk.CTkFrame(msg_frame, fg_color=COLORS["msg_bg_other"], corner_radius=10)
            voice_frame.grid(row=c1_row, column=1, sticky="w", padx=0, pady=4)
            
            play_btn = ctk.CTkButton(voice_frame, text="▶", width=30, height=30, corner_radius=15,
                                      fg_color=COLORS["accent"], hover_color=COLORS["accent_hover"], font=("Segoe UI", 12, "bold"))
            play_btn.pack(side="left", padx=8, pady=6)
            
            waveform_canvas = tk.Canvas(voice_frame, width=150, height=26, bg=COLORS["msg_bg_other"], highlightthickness=0)
            waveform_canvas.pack(side="left", padx=4, pady=6)
            
            time_label = ctk.CTkLabel(voice_frame, text="0:00", font=FONTS["small"], text_color=COLORS["msg_muted"])
            time_label.pack(side="left", padx=(4, 10), pady=6)

            def draw_canvas(canvas, heights, progress=0.0):
                canvas.delete("all")
                w = 150
                h = 26
                num_bars = len(heights)
                bar_w = 3
                gap = 1
                start_x = (w - (num_bars * (bar_w + gap) - gap)) // 2
                limit_idx = int(num_bars * progress)
                
                for idx, height in enumerate(heights):
                    x0 = start_x + idx * (bar_w + gap)
                    x1 = x0 + bar_w
                    y0 = (h - height) // 2
                    y1 = y0 + height
                    color = COLORS["accent"] if idx < limit_idx else "#555555"
                    canvas.create_rectangle(x0, y0, x1, y1, fill=color, outline="")

            def on_wav_ready(local_path, canvas=waveform_canvas, t_lbl=time_label, btn=play_btn):
                try:
                    with wave.open(local_path, 'rb') as wf:
                        frames = wf.getnframes()
                        rate = wf.getframerate()
                        duration = frames / float(rate)
                    
                    heights = extract_waveform_heights(local_path, 35)
                    self.after(0, lambda: draw_canvas(canvas, heights, 0.0))
                    self.after(0, lambda: t_lbl.configure(text=f"{int(duration // 60)}:{int(duration % 60):02d}"))
                    
                    btn_state = {"playing": False, "duration": duration, "heights": heights, "local_path": local_path}
                    
                    def update_play_progress(p):
                        draw_canvas(canvas, heights, p)
                        elapsed = duration * p
                        t_lbl.configure(text=f"{int(elapsed // 60)}:{int(elapsed % 60):02d}")
                        
                    def playback_finished():
                        btn.configure(text="▶")
                        draw_canvas(canvas, heights, 0.0)
                        t_lbl.configure(text=f"{int(duration // 60)}:{int(duration % 60):02d}")
                        btn_state["playing"] = False
                        if self._app:
                            self._app._active_audio_player = None
                            
                    def toggle_play():
                        if btn_state["playing"]:
                            if self._app and self._app._active_audio_player:
                                self._app._active_audio_player.stop()
                        else:
                            if self._app:
                                if self._app._active_audio_player:
                                    self._app._active_audio_player.stop()
                                player = AudioPlayer(local_path, update_play_progress, playback_finished)
                                self._app._active_audio_player = player
                                btn.configure(text="⏸")
                                btn_state["playing"] = True
                                player.start()
                                
                    btn.configure(command=toggle_play)
                except Exception as e:
                    print(f"Error initializing wav UI: {e}")

            if self._app and self._app._user:
                local_wav = get_cached_file(att["file_path"], self._app._user["id"], on_wav_ready)
                if local_wav:
                    on_wav_ready(local_wav)
            c1_row += 1

        elif attachments:
            attachment_frame = ctk.CTkFrame(msg_frame, fg_color="transparent")
            attachment_frame.grid(row=c1_row, column=1, sticky="w", padx=0, pady=4)
            
            for att in attachments:
                file_type = att.get("file_type", "")
                file_name = att.get("file_name", "file")
                file_size = att.get("file_size", 0)
                file_path = att.get("file_path", "")
                
                size_str = f"{file_size / (1024*1024):.2f} MB" if file_size > 1024*1024 else f"{file_size/1024:.1f} KB"
                
                if file_type.startswith("image/"):
                    img_label = ctk.CTkLabel(attachment_frame, text="⌛ Loading image...", font=FONTS["small"], text_color=COLORS["msg_muted"])
                    img_label.pack(anchor="w", pady=2)
                    
                    def on_img_ready(local_path, label=img_label):
                        try:
                            pil_img = Image.open(local_path)
                            pil_img.thumbnail((150, 150))
                            img = ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=pil_img.size)
                            self.after(0, lambda: label.configure(image=img, text=""))
                            label.image = img
                        except Exception as e:
                            print(f"Error loading thumbnail: {e}")
                            self.after(0, lambda: label.configure(text="⚠️ Failed to load image"))

                    def on_img_click(event, path=file_path):
                        local_p = os.path.join("client", "cache", path.replace("/", os.sep))
                        if os.path.exists(local_p) and self._app:
                            LightboxWindow(self._app, local_p)

                    img_label.bind("<Button-1>", on_img_click)
                    
                    if self._app and self._app._user:
                        local_img = get_cached_file(file_path, self._app._user["id"], on_img_ready)
                        if local_img:
                            on_img_ready(local_img)
                else:
                    card = ctk.CTkFrame(attachment_frame, fg_color=COLORS["msg_bg_other"], corner_radius=8, border_width=1, border_color=COLORS["input_border"])
                    card.pack(anchor="w", pady=4, ipadx=8, ipady=4)
                    
                    icon_lbl = ctk.CTkLabel(card, text="📄", font=("Segoe UI Emoji", 20))
                    icon_lbl.pack(side="left", padx=(10, 8))
                    
                    info_col = ctk.CTkFrame(card, fg_color="transparent")
                    info_col.pack(side="left", padx=(0, 12))
                    
                    ctk.CTkLabel(info_col, text=file_name, font=FONTS["msg_author"], text_color=COLORS["msg_text"]).pack(anchor="w")
                    ctk.CTkLabel(info_col, text=size_str, font=FONTS["small"], text_color=COLORS["msg_muted"]).pack(anchor="w")
                    
                    def download_action(p=file_path, fn=file_name):
                        from tkinter import filedialog
                        save_path = filedialog.asksaveasfilename(
                            initialfile=fn,
                            title="Save Attachment As...",
                            parent=self
                        )
                        if not save_path:
                            return
                        def download():
                            try:
                                data = download_file_http(p, self._app._user["id"])
                                with open(save_path, "wb") as f:
                                    f.write(data)
                                self.after(0, lambda: tk.messagebox.showinfo("Success", f"File saved successfully to:\n{save_path}", parent=self))
                            except Exception as e:
                                self.after(0, lambda err=e: tk.messagebox.showerror("Error", f"Failed to save file: {err}", parent=self))
                        threading.Thread(target=download, daemon=True).start()

                    dl_btn = ctk.CTkButton(card, text="Download", width=80, height=28, corner_radius=6, font=FONTS["small"],
                                           fg_color=COLORS["sidebar_active"], hover_color=COLORS["accent"], command=download_action)
                    dl_btn.pack(side="right", padx=(8, 10))
            c1_row += 1

        # Render location sharing embedded preview
        location_share = msg.get("location_share")
        if (message_type == "location" or location_share) and location_share:
            lat = location_share.get("latitude")
            lon = location_share.get("longitude")
            expires_at_str = location_share.get("expires_at")
            is_active = location_share.get("is_active", True)
            
            from datetime import datetime, timezone
            is_expired = False
            expires_time = None
            if expires_at_str:
                try:
                    expires_time = datetime.fromisoformat(expires_at_str.replace("Z", "+00:00"))
                    now = datetime.now(timezone.utc) if expires_time.tzinfo else datetime.utcnow()
                    is_expired = expires_time < now
                except Exception:
                    pass
            
            if is_expired:
                is_active = False
                
            time_display = ""
            if expires_time:
                try:
                    local_expires = expires_time.astimezone()
                    time_display = local_expires.strftime("%I:%M %p")
                except Exception:
                    time_display = expires_time.strftime("%I:%M %p")

            if is_active:
                consent_text = f"📍 {author} is sharing live location until {time_display}"
                label_color = COLORS["accent_light"]
            else:
                consent_text = f"📍 {author} shared live location (ended)"
                label_color = COLORS["msg_muted"]
                
            loc_container = ctk.CTkFrame(msg_frame, fg_color=COLORS["msg_bg_other"], corner_radius=10)
            loc_container.grid(row=c1_row, column=1, sticky="w", padx=0, pady=4)
            
            status_lbl = ctk.CTkLabel(loc_container, text=consent_text, font=FONTS["small"], text_color=label_color)
            status_lbl.pack(anchor="w", padx=10, pady=(8, 4))
            
            map_lbl = ctk.CTkLabel(loc_container, text="⌛ Loading map...", font=FONTS["small"], text_color=COLORS["msg_muted"])
            map_lbl.pack(anchor="w", padx=10, pady=(0, 8))
            
            stop_btn = None
            if is_active and is_own and self._app:
                stop_btn = ctk.CTkButton(
                    loc_container, text="Stop sharing", font=FONTS["small"],
                    width=100, height=24, corner_radius=5,
                    fg_color=COLORS["sidebar_active"], hover_color=COLORS["dnd_red"],
                    command=lambda: self._app._stop_location_sharing()
                )
                stop_btn.pack(anchor="e", padx=10, pady=(0, 8))

            def load_map_image(m_id=msg_id, latitude=lat, longitude=lon, label=map_lbl):
                try:
                    map_file = get_static_map(m_id, latitude, longitude)
                    if os.path.exists(map_file):
                        pil_img = Image.open(map_file)
                        img = ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=(300, 200))
                        self.after(0, lambda: label.configure(image=img, text=""))
                        label.image = img
                    else:
                        self.after(0, lambda: label.configure(text="⚠️ Map load failed"))
                except Exception as ex:
                    print(f"Error loading map image: {ex}")
                    self.after(0, lambda: label.configure(text="⚠️ Map load failed"))

            threading.Thread(target=load_map_image, daemon=True).start()
            
            if msg_id:
                if msg_id not in self._message_widgets:
                    self._message_widgets[msg_id] = {}
                self._message_widgets[msg_id].update({
                    "map_label": map_lbl,
                    "status_label": status_lbl,
                    "stop_button": stop_btn,
                    "location_container": loc_container,
                    "location_share": location_share,
                    "author": author,
                    "is_own": is_own
                })
                
            c1_row += 1

        if reactions:
            self._render_reactions(msg_frame, msg_id, reactions, show_header)

        if msg_id:
            self._message_widgets[msg_id] = {
                "frame": msg_frame,
                "content_label": content_label,
                "msg": msg,
                "row": row,
                "show_header": show_header,
            }

        for widget in [msg_frame, content_label]:
            if widget:
                widget.bind("<Button-3>", lambda e, m=msg, own=is_own: self._show_context_menu(e, m, own))

        self._add_reaction_hover(msg_frame, msg_id)

        self._row += 1
        self._parent_canvas.yview_moveto(1.0)

    def update_location_message(self, msg_id, lat, lon, expires_at_str, is_active):
        """Dynamically update coordinates, static map, and consent label for a location message."""
        w_data = self._message_widgets.get(msg_id)
        if not w_data:
            return
            
        map_lbl = w_data.get("map_label")
        status_lbl = w_data.get("status_label")
        stop_btn = w_data.get("stop_button")
        author = w_data.get("author", "User")
        
        from datetime import datetime, timezone
        expires_time = None
        is_expired = False
        if expires_at_str:
            try:
                expires_time = datetime.fromisoformat(expires_at_str.replace("Z", "+00:00"))
                now = datetime.now(timezone.utc) if expires_time.tzinfo else datetime.utcnow()
                is_expired = expires_time < now
            except Exception:
                pass
                
        if is_expired:
            is_active = False
            
        time_display = ""
        if expires_time:
            try:
                local_expires = expires_time.astimezone()
                time_display = local_expires.strftime("%I:%M %p")
            except Exception:
                time_display = expires_time.strftime("%I:%M %p")
                
        if is_active:
            consent_text = f"📍 {author} is sharing live location until {time_display}"
            label_color = COLORS["accent_light"]
        else:
            consent_text = f"📍 {author} shared live location (ended)"
            label_color = COLORS["msg_muted"]
            if stop_btn:
                try:
                    stop_btn.pack_forget()
                except Exception:
                    pass
                
        if status_lbl:
            status_lbl.configure(text=consent_text, text_color=label_color)
            
        if map_lbl and lat is not None and lon is not None:
            def load_map_image(m_id=msg_id, latitude=lat, longitude=lon, label=map_lbl):
                try:
                    map_file = get_static_map(m_id, latitude, longitude)
                    if os.path.exists(map_file):
                        pil_img = Image.open(map_file)
                        img = ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=(300, 200))
                        self.after(0, lambda: label.configure(image=img, text=""))
                        label.image = img
                except Exception as ex:
                    print(f"Error updating map: {ex}")
            threading.Thread(target=load_map_image, daemon=True).start()

    def _render_reactions(self, parent_frame, msg_id, reactions, show_header):
        r_row = 2 if show_header else 1
        reaction_frame = ctk.CTkFrame(parent_frame, fg_color="transparent")
        reaction_frame.grid(row=r_row, column=1, sticky="w", padx=0, pady=(0, 4))

        for r in reactions:
            emoji = r["emoji"]
            count = r["count"]
            user_ids = r.get("user_ids", [])
            is_mine = self._app and self._app._user and self._app._user["id"] in user_ids

            pill = ctk.CTkButton(
                reaction_frame,
                text=f"{emoji} {count}",
                font=FONTS["emoji_sm"],
                width=50, height=24,
                corner_radius=12,
                fg_color=COLORS["reaction_active"] if is_mine else COLORS["reaction_bg"],
                hover_color=COLORS["reaction_active"],
                border_width=1,
                border_color=COLORS["reaction_border"],
                text_color=COLORS["msg_text"],
                command=lambda e=emoji, mid=msg_id: self._toggle_reaction(mid, e),
            )
            pill.pack(side="left", padx=(0, 4))

    def _add_reaction_hover(self, msg_frame, msg_id):
        react_btn = ctk.CTkButton(
            msg_frame, text="+", width=24, height=24,
            corner_radius=12, font=("Segoe UI Emoji", 12),
            fg_color=COLORS["reaction_bg"],
            hover_color=COLORS["reaction_active"],
            text_color=COLORS["msg_muted"],
            command=lambda: self._show_emoji_picker(msg_frame, msg_id),
        )

        def on_enter(e):
            react_btn.place(relx=0.98, y=4, anchor="ne")
        def on_leave(e):
            react_btn.place_forget()

        msg_frame.bind("<Enter>", on_enter)
        msg_frame.bind("<Leave>", on_leave)

    def _show_emoji_picker(self, anchor_widget, msg_id):
        picker = tk.Toplevel(self)
        picker.overrideredirect(True)
        picker.configure(bg=COLORS["sidebar_bg"])

        x = anchor_widget.winfo_rootx() + anchor_widget.winfo_width() - 200
        y = anchor_widget.winfo_rooty() - 40
        picker.geometry(f"200x40+{x}+{y}")

        frame = tk.Frame(picker, bg=COLORS["sidebar_bg"])
        frame.pack(fill="both", expand=True, padx=4, pady=4)

        for emoji in EMOJI_LIST:
            btn = tk.Button(
                frame, text=emoji, font=("Segoe UI Emoji", 14),
                bg=COLORS["sidebar_bg"], fg="#FFFFFF",
                relief="flat", bd=0, padx=4,
                activebackground=COLORS["sidebar_hover"],
                command=lambda e=emoji: (self._toggle_reaction(msg_id, e), picker.destroy()),
            )
            btn.pack(side="left", padx=1)

        picker.focus_set()
        picker.bind("<FocusOut>", lambda e: picker.destroy())
        picker.bind("<Escape>", lambda e: picker.destroy())

    def _toggle_reaction(self, msg_id, emoji):
        if self._app:
            self._app._toggle_reaction(msg_id, emoji)

    def _show_context_menu(self, event, msg: dict, is_own: bool):
        menu = tk.Menu(self, tearoff=0, bg=COLORS["sidebar_bg"], fg=COLORS["msg_text"],
                       activebackground=COLORS["accent"], activeforeground="#FFFFFF",
                       font=FONTS["sidebar"], relief="flat")

        menu.add_command(label="  Reply", command=lambda: self._reply_message(msg))
        menu.add_separator()
        menu.add_command(label="  Copy Text", command=lambda: self._copy_text(msg.get("content", "")))

        if is_own:
            menu.add_separator()
            menu.add_command(label="  Edit Message", command=lambda: self._edit_message(msg))
            menu.add_command(label="  Delete Message", command=lambda: self._delete_message(msg))
        elif self._app and self._app._user:
            role = self._app._user.get("role", "member")
            channel_role = getattr(self._app, "_current_channel_role", "member")
            if role in ("lead_admin", "channel_admin") or channel_role == "admin":
                menu.add_separator()
                menu.add_command(label="  Delete Message (Admin)", command=lambda: self._delete_message(msg))

        menu.tk_popup(event.x_root, event.y_root)

    def _reply_message(self, msg: dict):
        if self._app:
            self._app._set_reply(msg)

    def _copy_text(self, text: str):
        self.clipboard_clear()
        self.clipboard_append(text)

    def _edit_message(self, msg: dict):
        if self._app:
            self._app._open_edit_dialog(msg)

    def _delete_message(self, msg: dict):
        if self._app:
            self._app._open_delete_dialog(msg)

    def update_message(self, msg_id: int, new_msg: dict):
        if msg_id in self._message_widgets:
            widget_info = self._message_widgets[msg_id]
            content_label = widget_info.get("content_label")
            if content_label:
                content_label.configure(text=new_msg.get("content", ""))
            widget_info["msg"] = new_msg

    def remove_message(self, msg_id: int):
        if msg_id in self._message_widgets:
            widget_info = self._message_widgets[msg_id]
            content_label = widget_info.get("content_label")
            if content_label:
                content_label.configure(text="[Message deleted]", text_color=COLORS["msg_muted"])

    def update_reactions(self, msg_id: int, reactions: list):
        if msg_id not in self._message_widgets:
            return
        info = self._message_widgets[msg_id]
        frame = info["frame"]
        show_header = info.get("show_header", True)

        r_row = 2 if show_header else 1
        for child in frame.winfo_children():
            gi = child.grid_info()
            if gi and gi.get("row") == r_row and gi.get("column") == 1:
                child.destroy()
                break

        if reactions:
            self._render_reactions(frame, msg_id, reactions, show_header)

    def add_system_message(self, text: str):
        label = ctk.CTkLabel(self, text=text, font=FONTS["small"], text_color=COLORS["msg_muted"])
        label.grid(row=self._row, column=0, pady=4)
        self._row += 1
        self._parent_canvas.yview_moveto(1.0)


class ChannelButton(ctk.CTkFrame):
    """Sidebar channel button with active state, unread badge, and View Only labels."""

    def __init__(self, master, channel: dict, command, **kwargs):
        super().__init__(master, fg_color="transparent", corner_radius=6, height=32, **kwargs)
        self.grid_propagate(False)
        self.grid_columnconfigure(0, weight=1)

        self.channel = channel
        self._active = False
        self._unread = 0
        self._command = command

        is_private = channel.get("is_private", False)
        prefix = "  \U0001f512 " if is_private else "  # "

        is_joined = channel.get("user_status") == "approved"
        text = f"{prefix}{channel['name']}"
        if not is_joined:
            text += " (👁 View Only)"
            text_color = COLORS["offline_grey"]
        else:
            text_color = COLORS["sidebar_muted"]

        self._label = ctk.CTkLabel(
            self, text=text, font=FONTS["sidebar"],
            anchor="w", text_color=text_color,
        )
        self._label.grid(row=0, column=0, sticky="ew", padx=4)

        self._badge_label = ctk.CTkLabel(
            self, text="", font=FONTS["badge"],
            text_color=COLORS["badge_text"], fg_color=COLORS["badge_bg"],
            corner_radius=8, width=22, height=18,
        )

        self.bind("<Button-1>", lambda e: self._command(self.channel))
        self._label.bind("<Button-1>", lambda e: self._command(self.channel))
        self.bind("<Enter>", lambda e: self._on_enter())
        self.bind("<Leave>", lambda e: self._on_leave())

    def _on_enter(self):
        if not self._active:
            self.configure(fg_color=COLORS["sidebar_hover"])

    def _on_leave(self):
        if not self._active:
            self.configure(fg_color="transparent")

    def set_active(self, active: bool):
        self._active = active
        if active:
            self.configure(fg_color=COLORS["sidebar_active"])
            self._label.configure(text_color="#FFFFFF")
            self.set_unread(0)
        else:
            self.configure(fg_color="transparent")
            is_joined = self.channel.get("user_status") == "approved"
            text_color = COLORS["sidebar_muted"] if is_joined else COLORS["offline_grey"]
            self._label.configure(text_color=text_color)

    def set_unread(self, count: int):
        self._unread = count
        if count > 0:
            self._badge_label.configure(text=str(min(count, 99)))
            self._badge_label.grid(row=0, column=1, padx=(0, 6))
            self._label.configure(font=("Segoe UI", 12, "bold"))
        else:
            self._badge_label.grid_forget()
            self._label.configure(font=FONTS["sidebar"])


class DMButton(ctk.CTkFrame):
    """Sidebar DM entry with avatar and online dot."""

    def __init__(self, master, dm_data: dict, command, **kwargs):
        super().__init__(master, fg_color="transparent", corner_radius=6, height=36, **kwargs)
        self.grid_propagate(False)
        self.grid_columnconfigure(1, weight=1)

        self.dm_data = dm_data
        self._active = False
        self._command = command
        dm_user = dm_data.get("dm_user", {})
        name = dm_user.get("display_name") or dm_user.get("username", "?")
        color = dm_user.get("avatar_color", "#7C5CBF")
        is_online = dm_user.get("status", "offline") == "online"

        av = ctk.CTkFrame(self, width=24, height=24, corner_radius=12, fg_color=color)
        av.grid(row=0, column=0, padx=(8, 6), pady=6)
        av.grid_propagate(False)
        ctk.CTkLabel(av, text=name[0].upper(), font=("Segoe UI", 9, "bold"),
                     text_color="#FFFFFF").place(relx=0.5, rely=0.5, anchor="center")

        self._label = ctk.CTkLabel(self, text=name, font=FONTS["sidebar"],
                                    text_color=COLORS["sidebar_text"], anchor="w")
        self._label.grid(row=0, column=1, sticky="ew")

        dot_color = COLORS["online_green"] if is_online else COLORS["offline_grey"]
        self._dot = ctk.CTkFrame(self, width=8, height=8, corner_radius=4, fg_color=dot_color)
        self._dot.grid(row=0, column=2, padx=(0, 8))

        self._badge = ctk.CTkLabel(
            self, text="", font=FONTS["badge"],
            text_color=COLORS["badge_text"], fg_color=COLORS["badge_bg"],
            corner_radius=8, width=22, height=18,
        )
        self._unread = 0

        self.bind("<Button-1>", lambda e: self._command(self.dm_data))
        self._label.bind("<Button-1>", lambda e: self._command(self.dm_data))
        self.bind("<Enter>", lambda e: self.configure(fg_color=COLORS["sidebar_hover"]) if not self._active else None)
        self.bind("<Leave>", lambda e: self.configure(fg_color="transparent") if not self._active else None)

    def set_active(self, active: bool):
        self._active = active
        self.configure(fg_color=COLORS["sidebar_active"] if active else "transparent")

    def set_unread(self, count: int):
        self._unread = count
        if count > 0:
            self._badge.configure(text=str(min(count, 99)))
            self._badge.grid(row=0, column=3, padx=(0, 6))
        else:
            self._badge.grid_forget()


# ---------------------------------------------------------------------------
# Company Code Dialog (shown after admin signup)
# ---------------------------------------------------------------------------

class CompanyCodeDialog(ctk.CTkToplevel):
    """Displays the newly generated company code after admin registration."""

    def __init__(self, master, company_name: str, company_code: str, on_close):
        super().__init__(master)
        self.title("Your Company Code — Vortex")
        self.geometry("460x380")
        self.resizable(False, False)
        self.configure(fg_color=COLORS["main_bg"])
        self.grab_set()
        self._on_close_cb = on_close
        self._code = company_code
        self.protocol("WM_DELETE_WINDOW", self._done)
        self.after(100, self._center)
        self._build(company_name, company_code)

    def _center(self):
        self.update_idletasks()
        w, h = self.winfo_width(), self.winfo_height()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")

    def _build(self, company_name: str, code: str):
        # Header
        ctk.CTkLabel(
            self, text="🏢  Company Created!", font=("Segoe UI", 20, "bold"),
            text_color=COLORS["online_green"]
        ).pack(pady=(30, 6))
        ctk.CTkLabel(
            self, text=f"Welcome to {company_name}", font=FONTS["channel_hd"],
            text_color="#FFFFFF"
        ).pack(pady=(0, 20))

        # Code display box
        code_frame = ctk.CTkFrame(self, fg_color=COLORS["sidebar_bg"], corner_radius=12)
        code_frame.pack(padx=50, fill="x")

        ctk.CTkLabel(
            code_frame, text="Company Code", font=FONTS["small"],
            text_color=COLORS["sidebar_muted"]
        ).pack(pady=(14, 4))

        self._code_lbl = ctk.CTkLabel(
            code_frame, text=code, font=("Segoe UI", 48, "bold"),
            text_color=COLORS["owner_badge"]
        )
        self._code_lbl.pack(pady=(0, 8))

        self._copy_var = tk.StringVar(value="📋  Copy Code")
        copy_btn = ctk.CTkButton(
            code_frame, textvariable=self._copy_var, width=160, height=36,
            fg_color=COLORS["accent"], hover_color=COLORS["accent_hover"],
            corner_radius=8, command=self._copy_code
        )
        copy_btn.pack(pady=(4, 14))

        # Warning
        warning = ctk.CTkFrame(self, fg_color="#2D1A00", corner_radius=8)
        warning.pack(padx=30, fill="x", pady=(16, 0))
        ctk.CTkLabel(
            warning,
            text="⚠️  Share this code with team members so they can join your workspace.\n"
                 "You can find and regenerate it later in the Organization tab.",
            font=FONTS["small"], text_color="#FFBB44", wraplength=360, justify="center"
        ).pack(padx=16, pady=12)

        ctk.CTkButton(
            self, text="Got it — Start Chatting!", font=FONTS["button"],
            fg_color=COLORS["online_green"], hover_color="#1ABF50",
            height=44, corner_radius=10, command=self._done
        ).pack(padx=40, fill="x", pady=(18, 0))

    def _copy_code(self):
        self.clipboard_clear()
        self.clipboard_append(self._code)
        self._copy_var.set("✅  Copied!")
        self.after(2000, lambda: self._copy_var.set("📋  Copy Code"))

    def _done(self):
        if self._on_close_cb:
            self._on_close_cb()
        self.destroy()


# ---------------------------------------------------------------------------
# User Settings Window (Profile & Security / 2FA)
# ---------------------------------------------------------------------------

class UserSettingsWindow(ctk.CTkToplevel):
    """Window showing user profile and Security / 2FA settings."""
    def __init__(self, master):
        super().__init__(master)
        self.title("User Settings — Vortex Chat")
        self.geometry("640x500")
        self.resizable(False, False)
        self.configure(fg_color=COLORS["main_bg"])
        self.grab_set()
        self._app = master
        self._totp_secret = None
        self.after(100, self._center)
        self._build_ui()

    def _center(self):
        self.update_idletasks()
        w, h = self.winfo_width(), self.winfo_height()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")

    def _build_ui(self):
        # Header
        title_frame = ctk.CTkFrame(self, fg_color=COLORS["header_bg"], height=50, corner_radius=0)
        title_frame.pack(fill="x")
        title_frame.pack_propagate(False)
        ctk.CTkLabel(title_frame, text="User Settings", font=FONTS["channel_hd"], text_color="#FFFFFF").pack(side="left", padx=20)

        # Tabs
        self._tabs = ctk.CTkTabview(
            self, fg_color="transparent", segmented_button_selected_color=COLORS["accent"],
            segmented_button_selected_hover_color=COLORS["accent_hover"],
            segmented_button_unselected_color=COLORS["sidebar_bg"],
            text_color="#FFFFFF"
        )
        self._tabs.pack(fill="both", expand=True, padx=15, pady=10)

        self._tab_profile = self._tabs.add("Profile")
        self._tab_security = self._tabs.add("Security & 2FA")

        self._build_profile_tab()
        self._build_security_tab()

    def _build_profile_tab(self):
        user = self._app._user or {}
        company = self._app._company or {}

        # Outer container
        container = ctk.CTkFrame(self._tab_profile, fg_color="transparent")
        container.pack(padx=40, pady=20, fill="both", expand=True)

        # Avatar Preview
        color = user.get("avatar_color", "#7C5CBF")
        name = user.get("display_name", "User")
        av = ctk.CTkFrame(container, width=80, height=80, corner_radius=40, fg_color=color)
        av.pack(pady=(0, 20))
        av.pack_propagate(False)
        ctk.CTkLabel(av, text=name[:2].upper(), font=("Segoe UI", 28, "bold"), text_color="#FFFFFF").place(relx=0.5, rely=0.5, anchor="center")

        # Info rows
        fields = [
            ("Display Name", user.get("display_name", "")),
            ("Username", f"@{user.get('username', '')}"),
            ("Email", user.get("email", "Not configured")),
            ("Workspace", company.get("company_name", "Vortex")),
            ("System Role", user.get("role", "member").upper())
        ]

        for label, val in fields:
            row = ctk.CTkFrame(container, fg_color="transparent")
            row.pack(fill="x", pady=6)
            ctk.CTkLabel(row, text=label, font=FONTS["sidebar_hd"], text_color=COLORS["sidebar_muted"], width=150, anchor="w").pack(side="left")
            ctk.CTkLabel(row, text=val, font=FONTS["sidebar"], text_color="#FFFFFF", anchor="w").pack(side="left", padx=10)

    def _build_security_tab(self):
        user = self._app._user or {}
        current_method = user.get("two_factor_method", "none")

        self._sec_frame = ctk.CTkFrame(self._tab_security, fg_color="transparent")
        self._sec_frame.pack(padx=30, pady=15, fill="both", expand=True)

        ctk.CTkLabel(
            self._sec_frame,
            text="Two-Factor Authentication (2FA)",
            font=FONTS["sidebar_hd"],
            text_color="#FFFFFF"
        ).pack(anchor="w", pady=(0, 5))

        ctk.CTkLabel(
            self._sec_frame,
            text="Enhance your account security by requiring a verification code on login.",
            font=FONTS["small"],
            text_color=COLORS["sidebar_muted"]
        ).pack(anchor="w", pady=(0, 15))

        # Radio option selector
        self._method_var = tk.StringVar(value=current_method)

        methods = [
            ("none", "Disabled", "No extra code required on login."),
            ("email", "Email OTP (Default)", "Generates and sends a 6-digit code to your email address."),
            ("totp", "Authenticator App (TOTP)", "Uses Google Authenticator, Duo, or similar to scan a QR code and generate local verification keys.")
        ]

        for m_key, title, desc in methods:
            m_frame = ctk.CTkFrame(self._sec_frame, fg_color=COLORS["sidebar_bg"], corner_radius=8)
            m_frame.pack(fill="x", pady=5, ipady=6)

            radio_row = ctk.CTkFrame(m_frame, fg_color="transparent")
            radio_row.pack(fill="x", padx=12, pady=(4, 0))

            rb = ctk.CTkRadioButton(
                radio_row, text=title, variable=self._method_var, value=m_key,
                font=FONTS["sidebar"], text_color="#FFFFFF",
                fg_color=COLORS["accent"], hover_color=COLORS["accent_hover"],
                command=self._on_method_changed
            )
            rb.pack(side="left")

            # Setup Button for TOTP
            if m_key == "totp":
                self._setup_btn = ctk.CTkButton(
                    radio_row, text="Setup App", font=FONTS["small"],
                    width=90, height=24, fg_color=COLORS["accent"],
                    hover_color=COLORS["accent_hover"], command=self._start_totp_setup
                )
                self._setup_btn.pack(side="right")
                if current_method == "totp":
                    self._setup_btn.configure(text="Re-configure")

            ctk.CTkLabel(
                m_frame, text=desc, font=("Segoe UI", 10),
                text_color=COLORS["sidebar_muted"], wraplength=520, justify="left"
            ).pack(anchor="w", padx=32, pady=(2, 4))

        self._status_var = tk.StringVar()
        self._status_lbl = ctk.CTkLabel(self._sec_frame, textvariable=self._status_var, font=FONTS["small"], text_color=COLORS["online_green"])
        self._status_lbl.pack(pady=10)

    def _on_method_changed(self):
        method = self._method_var.get()
        user = self._app._user or {}

        # If switching to TOTP but secret hasn't been set up yet, rollback and show alert
        if method == "totp" and not user.get("two_factor_secret"):
            self._method_var.set(user.get("two_factor_method", "none"))
            tk.messagebox.showwarning("TOTP Setup Required", "Please click the 'Setup App' button to configure your Authenticator app first.", parent=self)
            return

        self._status_var.set("Saving setting...")
        self._status_lbl.configure(text_color=COLORS["sidebar_muted"])
        self._app._ws_thread.send({"action": "update_2fa_method", "method": method})

    def on_method_update_result(self, success: bool, message: str, user_dict: dict = None):
        if success:
            self._status_var.set("2FA method updated successfully!")
            self._status_lbl.configure(text_color=COLORS["online_green"])
            if user_dict:
                self._app._user = user_dict
                self._method_var.set(user_dict.get("two_factor_method", "none"))
        else:
            self._status_var.set(f"Error: {message}")
            self._status_lbl.configure(text_color="#FF6B6B")

    def _start_totp_setup(self):
        # Open setup fields
        for w in self._sec_frame.winfo_children():
            w.pack_forget()

        ctk.CTkLabel(
            self._sec_frame,
            text="Configure Authenticator App",
            font=FONTS["channel_hd"],
            text_color="#FFFFFF"
        ).pack(anchor="w", pady=(0, 8))

        ctk.CTkLabel(
            self._sec_frame,
            text="1. Scan this QR code using Google Authenticator, Authy, or Duo:",
            font=FONTS["small"],
            text_color=COLORS["sidebar_muted"]
        ).pack(anchor="w", pady=(0, 10))

        # Request setup data from server
        self._app._ws_thread.send({"action": "request_totp_setup"})

        # Canvas for QR image
        self._qr_canvas = tk.Canvas(self._sec_frame, width=150, height=150, bg="#FFFFFF", highlightthickness=0)
        self._qr_canvas.pack(pady=5)

        self._secret_var = tk.StringVar(value="Generating secret...")
        self._secret_lbl = ctk.CTkLabel(
            self._sec_frame, textvariable=self._secret_var,
            font=("Consolas", 12, "bold"), text_color=COLORS["owner_badge"]
        )
        self._secret_lbl.pack(pady=2)

        ctk.CTkLabel(
            self._sec_frame,
            text="2. Enter the 6-digit verification code from your app to confirm:",
            font=FONTS["small"],
            text_color=COLORS["sidebar_muted"]
        ).pack(anchor="w", pady=(8, 4))

        input_row = ctk.CTkFrame(self._sec_frame, fg_color="transparent")
        input_row.pack(fill="x", pady=2)

        self._confirm_code_var = tk.StringVar()
        self._confirm_entry = ctk.CTkEntry(
            input_row, textvariable=self._confirm_code_var, width=120, height=36,
            placeholder_text="e.g. 123456", font=("Segoe UI", 16, "bold"), justify="center"
        )
        self._confirm_entry.pack(side="left", padx=(0, 10))

        self._enable_btn = ctk.CTkButton(
            input_row, text="Verify & Enable", font=FONTS["button"],
            width=120, height=36, fg_color=COLORS["online_green"],
            hover_color="#1ABF50", command=self._confirm_totp_setup
        )
        self._enable_btn.pack(side="left")

        # Cancel Setup Button
        ctk.CTkButton(
            self._sec_frame, text="Cancel Setup", font=FONTS["small"],
            fg_color="transparent", text_color=COLORS["sidebar_muted"],
            hover_color=COLORS["sidebar_hover"], width=100, height=28,
            command=self._cancel_totp_setup
        ).pack(pady=(12, 0))

    def on_totp_setup_data(self, secret: str, provisioning_url: str):
        self._totp_secret = secret
        self._secret_var.set(f"Manual Key: {secret}")
        
        try:
            import qrcode
            from PIL import ImageTk
            
            qr = qrcode.QRCode(version=1, box_size=3, border=2)
            qr.add_data(provisioning_url)
            qr.make(fit=True)
            qr_img = qr.make_image(fill_color="black", back_color="white")
            
            qr_img = qr_img.resize((150, 150))
            self._qr_photo = ImageTk.PhotoImage(qr_img)
            self._qr_canvas.create_image(0, 0, anchor="nw", image=self._qr_photo)
        except Exception as e:
            print(f"Failed to render QR Code: {e}")
            self._secret_var.set(f"Manual key: {secret}\n(Could not render QR code: {e})")

    def _confirm_totp_setup(self):
        code = self._confirm_code_var.get().strip()
        if not code or len(code) != 6 or not code.isdigit():
            tk.messagebox.showerror("Invalid Code", "Please enter a valid 6-digit verification code.", parent=self)
            return

        self._enable_btn.configure(state="disabled")
        self._app._ws_thread.send({
            "action": "confirm_totp_setup",
            "secret": self._totp_secret,
            "code": code
        })

    def on_totp_setup_confirmed(self, success: bool, message: str, user_dict: dict = None):
        if success:
            tk.messagebox.showinfo("Success", "Authenticator App (TOTP) enabled successfully!", parent=self)
            if user_dict:
                self._app._user = user_dict
            self._cancel_totp_setup()
        else:
            self._enable_btn.configure(state="normal")
            tk.messagebox.showerror("Verification Failed", f"Setup failed: {message}", parent=self)

    def _cancel_totp_setup(self):
        self._totp_secret = None
        for w in self._sec_frame.winfo_children():
            w.destroy()
        self._build_security_tab()


# ---------------------------------------------------------------------------
# Authentication Dialog — 3 tabs: Sign In, Admin Signup, Member Signup
# ---------------------------------------------------------------------------

class AuthDialog(ctk.CTkToplevel):
    """Modal login / register dialog with three tabs."""

    def __init__(self, master, on_auth_success):
        super().__init__(master)
        self.title("Sign In — Vortex Chat")
        self.geometry("460x620")
        self.resizable(False, False)
        self.configure(fg_color=COLORS["main_bg"])
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._on_auth_success = on_auth_success
        self._mode = "login"
        self._build_ui()
        self.after(100, self._center)

    def _center(self):
        self.update_idletasks()
        w, h = self.winfo_width(), self.winfo_height()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")

    def _build_ui(self):
        # Logo
        ctk.CTkLabel(self, text="Vortex", font=("Segoe UI", 30, "bold"),
                     text_color=COLORS["accent_light"]).pack(pady=(30, 2))
        ctk.CTkLabel(self, text="Real-Time Team Chat", font=FONTS["small"],
                     text_color=COLORS["sidebar_muted"]).pack(pady=(0, 20))

        # Tab switcher
        tab_frame = ctk.CTkFrame(self, fg_color=COLORS["sidebar_bg"], corner_radius=10)
        tab_frame.pack(padx=30, fill="x")

        self._tab_btns: Dict[str, ctk.CTkButton] = {}
        for mode, label in [("login", "Sign In"), ("admin_signup", "New Workspace"), ("member_signup", "Join Workspace")]:
            btn = ctk.CTkButton(
                tab_frame, text=label, font=("Segoe UI", 10, "bold"),
                fg_color=COLORS["accent"] if mode == "login" else "transparent",
                hover_color=COLORS["sidebar_hover"],
                corner_radius=8,
                command=lambda m=mode: self._switch_mode(m)
            )
            btn.pack(side="left", expand=True, fill="x", padx=3, pady=4)
            self._tab_btns[mode] = btn

        # Dynamic form area
        self._form_frame = ctk.CTkFrame(self, fg_color="transparent")
        self._form_frame.pack(padx=30, fill="x", pady=(16, 0))

        self._error_var = tk.StringVar()
        self._error_lbl = ctk.CTkLabel(self, textvariable=self._error_var, font=FONTS["small"],
                                        text_color="#FF6B6B", wraplength=380)
        self._error_lbl.pack(padx=30, fill="x")

        self._submit_btn = ctk.CTkButton(
            self, text="Sign In", font=FONTS["button"],
            fg_color=COLORS["accent"], hover_color=COLORS["accent_hover"],
            corner_radius=10, height=46, command=self._submit
        )
        self._submit_btn.pack(padx=30, fill="x", pady=(10, 0))

        self._build_login_form()

    def _clear_form(self):
        for w in self._form_frame.winfo_children():
            w.destroy()
        self._error_var.set("")

    def _make_field(self, label: str, placeholder: str = "", show: str = "", var: Optional[tk.StringVar] = None) -> tuple:
        """Helper to create a label+entry pair. Returns (var, entry)."""
        if var is None:
            var = tk.StringVar()
        ctk.CTkLabel(self._form_frame, text=label, font=FONTS["small"],
                     text_color=COLORS["sidebar_muted"], anchor="w").pack(fill="x")
        entry = ctk.CTkEntry(
            self._form_frame, textvariable=var,
            fg_color=COLORS["input_bg"], border_color=COLORS["input_border"],
            text_color=COLORS["msg_text"], font=FONTS["input"],
            corner_radius=8, height=38, placeholder_text=placeholder, show=show
        )
        entry.pack(fill="x", pady=(3, 10))
        return var, entry

    def _build_login_form(self):
        self._clear_form()
        self._username_var, _ = self._make_field("Username", "your_username")
        self._password_var, pw_entry = self._make_field("Password", "••••••••", show="*")
        pw_entry.bind("<Return>", lambda e: self._submit())
        self._submit_btn.configure(text="Sign In")

    def _build_admin_signup_form(self):
        self._clear_form()
        self._adm_name_var, _ = self._make_field("Your Full Name", "e.g. Jane Smith")
        self._adm_username_var, _ = self._make_field("Username", "e.g. janesmith")
        self._adm_email_var, _ = self._make_field("Email Address", "jane@company.com")
        self._adm_company_var, _ = self._make_field("Company / Workspace Name", "e.g. Acme Corp")

        # Password with strength indicator
        ctk.CTkLabel(self._form_frame, text="Password", font=FONTS["small"],
                     text_color=COLORS["sidebar_muted"], anchor="w").pack(fill="x")
        self._adm_password_var = tk.StringVar()
        pw_entry = ctk.CTkEntry(
            self._form_frame, textvariable=self._adm_password_var,
            fg_color=COLORS["input_bg"], border_color=COLORS["input_border"],
            text_color=COLORS["msg_text"], font=FONTS["input"],
            corner_radius=8, height=38, placeholder_text="Min 8 chars, 1 uppercase, 1 number", show="*"
        )
        pw_entry.pack(fill="x", pady=(3, 4))

        self._strength_var = tk.StringVar(value="")
        self._strength_lbl = ctk.CTkLabel(
            self._form_frame, textvariable=self._strength_var,
            font=FONTS["small"], text_color=COLORS["sidebar_muted"], anchor="w"
        )
        self._strength_lbl.pack(fill="x", pady=(0, 8))
        self._adm_password_var.trace_add("write", self._update_strength)

        self._submit_btn.configure(text="Create Workspace")

    def _build_member_signup_form(self):
        self._clear_form()
        self._mem_name_var, _ = self._make_field("Your Full Name", "e.g. John Doe")
        self._mem_username_var, _ = self._make_field("Username", "e.g. johndoe")
        self._mem_email_var, _ = self._make_field("Email Address", "john@company.com")

        # Company code input
        ctk.CTkLabel(self._form_frame, text="Company Code", font=FONTS["small"],
                     text_color=COLORS["sidebar_muted"], anchor="w").pack(fill="x")
        self._mem_code_var = tk.StringVar()
        code_entry = ctk.CTkEntry(
            self._form_frame, textvariable=self._mem_code_var,
            fg_color=COLORS["sidebar_bg"], border_color=COLORS["owner_badge"],
            text_color=COLORS["owner_badge"], font=("Segoe UI", 24, "bold"),
            corner_radius=8, height=52, placeholder_text="4-digit code",
            justify="center"
        )
        code_entry.pack(fill="x", pady=(3, 10))

        # Password
        ctk.CTkLabel(self._form_frame, text="Password", font=FONTS["small"],
                     text_color=COLORS["sidebar_muted"], anchor="w").pack(fill="x")
        self._mem_password_var = tk.StringVar()
        pw_entry = ctk.CTkEntry(
            self._form_frame, textvariable=self._mem_password_var,
            fg_color=COLORS["input_bg"], border_color=COLORS["input_border"],
            text_color=COLORS["msg_text"], font=FONTS["input"],
            corner_radius=8, height=38, placeholder_text="Min 8 characters", show="*"
        )
        pw_entry.pack(fill="x", pady=(3, 10))

        self._submit_btn.configure(text="Join Workspace")

    def _update_strength(self, *_):
        pw = self._adm_password_var.get()
        if not pw:
            self._strength_var.set("")
            self._strength_lbl.configure(text_color=COLORS["sidebar_muted"])
            return
        strength = _check_password_strength(pw)
        labels = {"weak": ("Weak", "#FF3860"), "fair": ("Fair", "#FFDD57"), "strong": ("Strong ✓", "#23D160")}
        text, color = labels[strength]
        self._strength_var.set(f"Password strength: {text}")
        self._strength_lbl.configure(text_color=color)

    def _switch_mode(self, mode: str):
        self._mode = mode
        self._error_var.set("")
        for m, btn in self._tab_btns.items():
            btn.configure(fg_color=COLORS["accent"] if m == mode else "transparent")

        if mode == "login":
            self._build_login_form()
        elif mode == "admin_signup":
            self._build_admin_signup_form()
        else:
            self._build_member_signup_form()

    def _submit(self):
        self._error_var.set("")
        self._submit_btn.configure(state="disabled")

        if self._mode == "login":
            username = self._username_var.get().strip()
            password = self._password_var.get()
            if not username or not password:
                self._error_var.set("Please fill in all required fields.")
                self._submit_btn.configure(state="normal")
                return
            payload = {"action": "login", "username": username, "password": password}
            self._on_auth_success(payload, self._on_auth_result)

        elif self._mode == "admin_signup":
            name = self._adm_name_var.get().strip()
            username = self._adm_username_var.get().strip()
            email = self._adm_email_var.get().strip()
            company = self._adm_company_var.get().strip()
            password = self._adm_password_var.get()
            if not name or not username or not company or not password or not email:
                self._error_var.set("All fields including email address are required.")
                self._submit_btn.configure(state="normal")
                return
            if "@" not in email or len(email) < 5:
                self._error_var.set("Please enter a valid email address.")
                self._submit_btn.configure(state="normal")
                return
            if len(password) < 8:
                self._error_var.set("Password must be at least 8 characters.")
                self._submit_btn.configure(state="normal")
                return
            payload = {
                "action": "register_admin",
                "display_name": name,
                "username": username,
                "email": email,
                "company_name": company,
                "password": password,
                "avatar_color": avatar_color_for(username),
            }
            self._on_auth_success(payload, self._on_auth_result)

        else:  # member_signup
            name = self._mem_name_var.get().strip()
            username = self._mem_username_var.get().strip()
            email = self._mem_email_var.get().strip()
            code = self._mem_code_var.get().strip()
            password = self._mem_password_var.get()
            if not name or not username or not code or not password or not email:
                self._error_var.set("All fields including email address are required.")
                self._submit_btn.configure(state="normal")
                return
            if "@" not in email or len(email) < 5:
                self._error_var.set("Please enter a valid email address.")
                self._submit_btn.configure(state="normal")
                return
            if len(code) != 4 or not code.isdigit():
                self._error_var.set("Company code must be exactly 4 digits.")
                self._submit_btn.configure(state="normal")
                return
            if len(password) < 8:
                self._error_var.set("Password must be at least 8 characters.")
                self._submit_btn.configure(state="normal")
                return
            payload = {
                "action": "register_member",
                "display_name": name,
                "username": username,
                "email": email,
                "company_code": code,
                "password": password,
                "avatar_color": avatar_color_for(username),
            }
            self._on_auth_success(payload, self._on_auth_result)

    def _on_auth_result(self, success: bool, message: str, extra: dict = None):
        self._submit_btn.configure(state="normal")
        if success:
            self.destroy()
        else:
            self._error_var.set(message)

    def show_verification_screen(self, username: str, email_addr: str, step: str):
        """Transitions the dialog to the verification screen."""
        self._error_var.set("")
        self._submit_btn.configure(state="normal")
        self._verify_username = username
        self._verify_email_addr = email_addr
        self._verify_step = step # 'email_verify', '2fa_email', '2fa_totp'

        # Disable tabs during verification
        for btn in self._tab_btns.values():
            btn.configure(state="disabled")

        self._clear_form()

        if step == "email_verify":
            ctk.CTkLabel(
                self._form_frame,
                text="Verify Your Email",
                font=FONTS["channel_hd"],
                text_color="#FFFFFF"
            ).pack(pady=(10, 6))

            ctk.CTkLabel(
                self._form_frame,
                text=f"Please enter the 6-digit code sent to\n{email_addr}" if email_addr else "Please enter the 6-digit registration code.",
                font=FONTS["small"],
                text_color=COLORS["sidebar_muted"],
                justify="center"
            ).pack(pady=(0, 15))

            self._code_var = tk.StringVar()
            self._make_field_in_form("Verification Code", "6-digit code", var=self._code_var)

            self._submit_btn.configure(text="Verify & Register", command=self._submit_verification)

            self._resend_btn = ctk.CTkButton(
                self._form_frame,
                text="Resend Code",
                font=FONTS["small"],
                fg_color="transparent",
                hover_color=COLORS["sidebar_hover"],
                text_color=COLORS["accent_light"],
                command=self._resend_verification_code
            )
            self._resend_btn.pack(pady=(5, 5))

        elif step in ("2fa_email", "2fa_totp"):
            is_email = step == "2fa_email"
            title = "Two-Factor Verification"
            desc = "Enter the 6-digit OTP code sent to your email." if is_email else "Enter the 6-digit code from your Authenticator app."

            ctk.CTkLabel(
                self._form_frame,
                text=title,
                font=FONTS["channel_hd"],
                text_color="#FFFFFF"
            ).pack(pady=(10, 6))

            ctk.CTkLabel(
                self._form_frame,
                text=desc,
                font=FONTS["small"],
                text_color=COLORS["sidebar_muted"],
                justify="center"
            ).pack(pady=(0, 15))

            self._code_var = tk.StringVar()
            self._make_field_in_form("2FA Code", "6-digit code", var=self._code_var)

            self._submit_btn.configure(text="Verify & Login", command=self._submit_2fa)

            if is_email:
                self._resend_btn = ctk.CTkButton(
                    self._form_frame,
                    text="Resend Code",
                    font=FONTS["small"],
                    fg_color="transparent",
                    hover_color=COLORS["sidebar_hover"],
                    text_color=COLORS["accent_light"],
                    command=self._resend_2fa_code
                )
                self._resend_btn.pack(pady=(5, 5))

        # Back button
        ctk.CTkButton(
            self._form_frame,
            text="Back to Sign In",
            font=FONTS["small"],
            fg_color="transparent",
            hover_color=COLORS["sidebar_hover"],
            text_color=COLORS["sidebar_muted"],
            command=self._cancel_verification
        ).pack(pady=(5, 5))

    def _make_field_in_form(self, label: str, placeholder: str, var: tk.StringVar):
        ctk.CTkLabel(self._form_frame, text=label, font=FONTS["small"],
                     text_color=COLORS["sidebar_muted"], anchor="w").pack(fill="x")
        entry = ctk.CTkEntry(
            self._form_frame, textvariable=var,
            fg_color=COLORS["input_bg"], border_color=COLORS["input_border"],
            text_color=COLORS["msg_text"], font=("Segoe UI", 20, "bold"),
            corner_radius=8, height=44, placeholder_text=placeholder,
            justify="center"
        )
        entry.pack(fill="x", pady=(3, 10))
        entry.bind("<Return>", lambda e: self._submit_verification() if self._verify_step == "email_verify" else self._submit_2fa())
        entry.focus_set()

    def _submit_verification(self):
        code = self._code_var.get().strip()
        if not code or len(code) != 6 or not code.isdigit():
            self._error_var.set("Please enter a valid 6-digit code.")
            return
        self._submit_btn.configure(state="disabled")
        payload = {"action": "verify_email", "username": self._verify_username, "code": code}
        self._on_auth_success(payload, self._on_auth_result)

    def _submit_2fa(self):
        code = self._code_var.get().strip()
        if not code or len(code) != 6 or not code.isdigit():
            self._error_var.set("Please enter a valid 6-digit code.")
            return
        self._submit_btn.configure(state="disabled")
        payload = {"action": "verify_2fa", "username": self._verify_username, "code": code}
        self._on_auth_success(payload, self._on_auth_result)

    def _cancel_verification(self):
        for btn in self._tab_btns.values():
            btn.configure(state="normal")
        self._switch_mode("login")

    def _resend_verification_code(self):
        self._start_cooldown()
        payload = {"action": "resend_verification_code", "username": self._verify_username}
        self._on_auth_success(payload, lambda success, msg: self._error_var.set(msg) if not success else None)

    def _resend_2fa_code(self):
        self._start_cooldown()
        payload = {"action": "resend_login_otp", "username": self._verify_username}
        self._on_auth_success(payload, lambda success, msg: self._error_var.set(msg) if not success else None)

    def _start_cooldown(self):
        self._resend_btn.configure(state="disabled")
        self._cooldown_timer(60)

    def _cooldown_timer(self, seconds: int):
        if not hasattr(self, "_resend_btn") or not self._resend_btn.winfo_exists():
            return
        if seconds > 0:
            self._resend_btn.configure(text=f"Resend Code ({seconds}s)")
            self.after(1000, lambda: self._cooldown_timer(seconds - 1))
        else:
            self._resend_btn.configure(text="Resend Code", state="normal")

    def _on_close(self):
        sys.exit(0)


# ---------------------------------------------------------------------------
# Create Channel Dialog
# ---------------------------------------------------------------------------

class CreateChannelDialog(ctk.CTkToplevel):
    def __init__(self, master, on_create):
        super().__init__(master)
        self.title("New Channel")
        self.geometry("400x340")
        self.resizable(False, False)
        self.configure(fg_color=COLORS["main_bg"])
        self.grab_set()
        self._on_create = on_create
        self.after(100, self._center)
        self._build()

    def _center(self):
        self.update_idletasks()
        w, h = self.winfo_width(), self.winfo_height()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")

    def _build(self):
        ctk.CTkLabel(self, text="Create a Channel", font=FONTS["channel_hd"],
                     text_color="#FFFFFF").pack(pady=(24, 16))

        form = ctk.CTkFrame(self, fg_color="transparent")
        form.pack(padx=24, fill="x")

        ctk.CTkLabel(form, text="Channel name", font=FONTS["small"],
                     text_color=COLORS["sidebar_muted"], anchor="w").pack(fill="x")
        self._name_var = tk.StringVar()
        ctk.CTkEntry(form, textvariable=self._name_var, fg_color=COLORS["input_bg"],
                     border_color=COLORS["input_border"], text_color=COLORS["msg_text"],
                     font=FONTS["input"], corner_radius=8, height=38,
                     placeholder_text="e.g. project-alpha").pack(fill="x", pady=(4, 12))

        ctk.CTkLabel(form, text="Description (optional)", font=FONTS["small"],
                     text_color=COLORS["sidebar_muted"], anchor="w").pack(fill="x")
        self._desc_var = tk.StringVar()
        ctk.CTkEntry(form, textvariable=self._desc_var, fg_color=COLORS["input_bg"],
                     border_color=COLORS["input_border"], text_color=COLORS["msg_text"],
                     font=FONTS["input"], corner_radius=8, height=38,
                     placeholder_text="What's this channel about?").pack(fill="x", pady=(4, 12))

        toggle_frame = ctk.CTkFrame(form, fg_color="transparent")
        toggle_frame.pack(fill="x", pady=(0, 8))
        self._private_var = tk.BooleanVar(value=False)
        ctk.CTkSwitch(
            toggle_frame, text="Private Channel", variable=self._private_var,
            font=FONTS["small"], text_color=COLORS["sidebar_text"],
            fg_color=COLORS["sidebar_active"], progress_color=COLORS["accent"],
        ).pack(side="left")

        self._err_var = tk.StringVar()
        ctk.CTkLabel(form, textvariable=self._err_var, font=FONTS["small"],
                     text_color="#FF6B6B").pack(fill="x", pady=(4, 0))

        ctk.CTkButton(self, text="Create Channel", font=FONTS["button"],
                      fg_color=COLORS["accent"], hover_color=COLORS["accent_hover"],
                      corner_radius=10, height=42, command=self._submit).pack(padx=24, fill="x", pady=(12, 0))

    def _submit(self):
        name = self._name_var.get().strip()
        if not name:
            self._err_var.set("Channel name is required")
            return
        self._on_create(name, self._desc_var.get().strip(), self._private_var.get())
        self.destroy()


# ---------------------------------------------------------------------------
# Start DM Dialog
# ---------------------------------------------------------------------------

class StartDMDialog(ctk.CTkToplevel):
    def __init__(self, master):
        super().__init__(master)
        self.title("New Direct Message")
        self.geometry("400x260")
        self.resizable(False, False)
        self.configure(fg_color=COLORS["main_bg"])
        self.grab_set()
        self._app = master
        self.after(100, self._center)
        self._users_data = []
        self._user_map = {}
        self._build()
        self.refresh_list()

    def _center(self):
        self.update_idletasks()
        w, h = self.winfo_width(), self.winfo_height()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")

    def _build(self):
        ctk.CTkLabel(self, text="New Direct Message", font=FONTS["channel_hd"],
                     text_color="#FFFFFF").pack(pady=(24, 16))

        form = ctk.CTkFrame(self, fg_color="transparent")
        form.pack(padx=24, fill="x")

        ctk.CTkLabel(form, text="Select User", font=FONTS["small"],
                     text_color=COLORS["sidebar_muted"], anchor="w").pack(fill="x")

        self._user_menu = ctk.CTkOptionMenu(
            form, values=["Loading..."], fg_color=COLORS["input_bg"],
            button_color=COLORS["sidebar_active"], dropdown_fg_color=COLORS["sidebar_bg"],
            text_color="#FFFFFF", dropdown_text_color="#FFFFFF",
            font=FONTS["input"], dropdown_font=FONTS["input"],
            corner_radius=8, height=38
        )
        self._user_menu.pack(fill="x", pady=(4, 12))
        self._user_menu.set("Loading...")
        self._user_menu.configure(state="disabled")

        self._err_var = tk.StringVar()
        ctk.CTkLabel(form, textvariable=self._err_var, font=FONTS["small"],
                     text_color="#FF6B6B", wraplength=350).pack(fill="x", pady=(4, 0))

        self._submit_btn = ctk.CTkButton(
            self, text="Start DM", font=FONTS["button"],
            fg_color=COLORS["accent"], hover_color=COLORS["accent_hover"],
            corner_radius=10, height=42, command=self._submit
        )
        self._submit_btn.pack(padx=24, fill="x", pady=(12, 0))
        self._submit_btn.configure(state="disabled")

    def refresh_list(self):
        self._app._ws_thread.send({"action": "get_dm_eligible_users"})

    def update_list(self, users: List[dict]):
        self._users_data = users
        self._user_map = {}
        options = []
        for u in users:
            name = u.get("display_name") or u.get("username")
            role_suffix = f" ({u.get('role')})" if u.get("role") in ("lead_admin", "channel_admin") else ""
            label = f"{name}{role_suffix} @{u.get('username')}"
            self._user_map[label] = u["id"]
            options.append(label)

        if options:
            self._user_menu.configure(values=options)
            self._user_menu.set(options[0])
            self._user_menu.configure(state="normal")
            self._submit_btn.configure(state="normal")
            self._err_var.set("")
        else:
            self._user_menu.configure(values=["No eligible users found"])
            self._user_menu.set("No eligible users found")
            self._user_menu.configure(state="disabled")
            self._submit_btn.configure(state="disabled")
            self._err_var.set("No other active users in your company share channels with you.")

    def _submit(self):
        selected_label = self._user_menu.get()
        target_user_id = self._user_map.get(selected_label)
        if target_user_id:
            self._app._start_dm(target_user_id)
            self.destroy()


# ---------------------------------------------------------------------------
# Edit Message Dialog
# ---------------------------------------------------------------------------

class EditMessageDialog(ctk.CTkToplevel):
    def __init__(self, master, msg: dict, on_save):
        super().__init__(master)
        self.title("Edit Message")
        self.geometry("480x220")
        self.resizable(False, False)
        self.configure(fg_color=COLORS["main_bg"])
        self.grab_set()
        self._msg = msg
        self._on_save = on_save
        self.after(100, self._center)
        self._build()

    def _center(self):
        self.update_idletasks()
        w, h = self.winfo_width(), self.winfo_height()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")

    def _build(self):
        ctk.CTkLabel(self, text="Edit Message", font=FONTS["channel_hd"],
                     text_color="#FFFFFF").pack(pady=(16, 12))
        self._text = ctk.CTkTextbox(self, height=80, fg_color=COLORS["input_bg"],
                                     border_color=COLORS["input_border"], border_width=1,
                                     text_color=COLORS["msg_text"], font=FONTS["input"],
                                     corner_radius=8, wrap="word")
        self._text.pack(padx=24, fill="x")
        self._text.insert("1.0", self._msg.get("content", ""))

        btn_frame = ctk.CTkFrame(self, fg_color="transparent")
        btn_frame.pack(padx=24, fill="x", pady=(12, 0))
        ctk.CTkButton(btn_frame, text="Cancel", font=FONTS["button"], width=100,
                      fg_color=COLORS["sidebar_active"], hover_color=COLORS["sidebar_hover"],
                      corner_radius=8, command=self.destroy).pack(side="left", padx=(0, 8))
        ctk.CTkButton(btn_frame, text="Save Changes", font=FONTS["button"],
                      fg_color=COLORS["accent"], hover_color=COLORS["accent_hover"],
                      corner_radius=8, command=self._save).pack(side="right")

    def _save(self):
        new_content = self._text.get("1.0", "end").strip()
        if new_content:
            self._on_save(self._msg["id"], new_content)
        self.destroy()


# ---------------------------------------------------------------------------
# Delete Confirmation Dialog
# ---------------------------------------------------------------------------

class DeleteConfirmDialog(ctk.CTkToplevel):
    def __init__(self, master, msg: dict, on_delete):
        super().__init__(master)
        self.title("Delete Message")
        self.geometry("380x180")
        self.resizable(False, False)
        self.configure(fg_color=COLORS["main_bg"])
        self.grab_set()
        self._msg = msg
        self._on_delete = on_delete
        self.after(100, self._center)
        self._build()

    def _center(self):
        self.update_idletasks()
        w, h = self.winfo_width(), self.winfo_height()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")

    def _build(self):
        ctk.CTkLabel(self, text="Delete this message?", font=FONTS["channel_hd"],
                     text_color="#FFFFFF").pack(pady=(20, 8))
        preview = (self._msg.get("content", ""))[:60]
        ctk.CTkLabel(self, text=f'"{preview}..."' if len(self._msg.get("content", "")) > 60 else f'"{preview}"',
                     font=FONTS["small"], text_color=COLORS["msg_muted"], wraplength=340).pack(pady=(0, 16))

        btn_frame = ctk.CTkFrame(self, fg_color="transparent")
        btn_frame.pack(padx=24, fill="x")
        ctk.CTkButton(btn_frame, text="Cancel", font=FONTS["button"], width=100,
                      fg_color=COLORS["sidebar_active"], hover_color=COLORS["sidebar_hover"],
                      corner_radius=8, command=self.destroy).pack(side="left", padx=(0, 8))
        ctk.CTkButton(btn_frame, text="Delete", font=FONTS["button"], width=100,
                      fg_color="#E01E5A", hover_color="#C41A50",
                      corner_radius=8, command=self._delete).pack(side="right")

    def _delete(self):
        self._on_delete(self._msg["id"])
        self.destroy()


# ---------------------------------------------------------------------------
# Promote to Channel Admin Dialog
# ---------------------------------------------------------------------------

class PromoteDialog(ctk.CTkToplevel):
    """Multi-select dialog for assigning channels to a channel_admin."""

    def __init__(self, master, user_info: dict, channels: List[dict], on_promote):
        super().__init__(master)
        self.title("Promote to Channel Admin")
        self.geometry("460x440")
        self.resizable(False, False)
        self.configure(fg_color=COLORS["main_bg"])
        self.grab_set()
        self._on_promote = on_promote
        self._user_info = user_info
        self._channels = channels
        self._checks: Dict[int, tk.BooleanVar] = {}
        self.after(100, self._center)
        self._build()

    def _center(self):
        self.update_idletasks()
        w, h = self.winfo_width(), self.winfo_height()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")

    def _build(self):
        name = self._user_info.get("display_name") or self._user_info.get("username", "User")
        ctk.CTkLabel(self, text="Promote to Channel Admin", font=FONTS["channel_hd"],
                     text_color="#FFFFFF").pack(pady=(20, 4))
        ctk.CTkLabel(
            self, text=f"Select the channels {name} will manage:",
            font=FONTS["small"], text_color=COLORS["sidebar_muted"]
        ).pack(pady=(0, 12))

        # Pre-check channels already assigned (if re-promoting)
        existing_ids = self._user_info.get("admin_channel_ids", [])

        scroll = ctk.CTkScrollableFrame(self, fg_color=COLORS["sidebar_bg"], height=240)
        scroll.pack(padx=24, fill="x")

        for ch in self._channels:
            var = tk.BooleanVar(value=(ch["id"] in existing_ids))
            self._checks[ch["id"]] = var
            ch_frame = ctk.CTkFrame(scroll, fg_color="transparent")
            ch_frame.pack(fill="x", pady=2)
            ctk.CTkCheckBox(
                ch_frame, text=f"# {ch['name']}", variable=var,
                font=FONTS["sidebar"], text_color=COLORS["sidebar_text"],
                fg_color=COLORS["accent"], hover_color=COLORS["accent_hover"],
                checkmark_color="#FFFFFF",
            ).pack(side="left", padx=8, pady=4)

        self._err_var = tk.StringVar()
        ctk.CTkLabel(self, textvariable=self._err_var, font=FONTS["small"],
                     text_color="#FF6B6B").pack(pady=(8, 0))

        btn_frame = ctk.CTkFrame(self, fg_color="transparent")
        btn_frame.pack(padx=24, fill="x", pady=(8, 0))
        ctk.CTkButton(btn_frame, text="Cancel", font=FONTS["button"], width=100,
                      fg_color=COLORS["sidebar_active"], hover_color=COLORS["sidebar_hover"],
                      corner_radius=8, command=self.destroy).pack(side="left")
        ctk.CTkButton(btn_frame, text="Promote ⬆", font=FONTS["button"],
                      fg_color=COLORS["admin_badge"], hover_color=COLORS["accent_hover"],
                      corner_radius=8, command=self._submit).pack(side="right")

    def _submit(self):
        selected_ids = [cid for cid, var in self._checks.items() if var.get()]
        if not selected_ids:
            self._err_var.set("Select at least one channel.")
            return
        self._on_promote(self._user_info["id"], selected_ids)
        self.destroy()


# ---------------------------------------------------------------------------
# Members Panel
# ---------------------------------------------------------------------------

class MembersPanel(ctk.CTkFrame):
    """Right sidebar showing channel members."""

    def __init__(self, master, app_ref, **kwargs):
        super().__init__(master, width=220, fg_color=COLORS["members_bg"], corner_radius=0, **kwargs)
        self.grid_propagate(False)
        self._app = app_ref

        header = ctk.CTkFrame(self, fg_color=COLORS["header_bg"], corner_radius=0, height=40)
        header.pack(fill="x")
        header.pack_propagate(False)
        ctk.CTkLabel(header, text="  Members", font=FONTS["sidebar_hd"],
                     text_color=COLORS["sidebar_muted"]).pack(side="left", padx=8, pady=8)

        self._scroll = ctk.CTkScrollableFrame(self, fg_color="transparent",
                                               scrollbar_button_color=COLORS["sidebar_active"])
        self._scroll.pack(fill="both", expand=True, padx=4, pady=4)

    def update_members(self, members: List[dict]):
        for w in self._scroll.winfo_children():
            w.destroy()

        role_order = {"lead_admin": 0, "channel_admin": 1, "admin": 1, "member": 2}
        members.sort(key=lambda m: (0 if m.get("is_online") else 1, role_order.get(m.get("role", "member"), 2)))

        for mem in members:
            self._add_member_entry(mem)

    def _add_member_entry(self, mem: dict):
        frame = ctk.CTkFrame(self._scroll, fg_color="transparent", corner_radius=6, height=44)
        frame.pack(fill="x", pady=1)
        frame.pack_propagate(False)
        frame.grid_columnconfigure(1, weight=1)

        color = mem.get("avatar_color", "#7C5CBF")
        av = ctk.CTkFrame(frame, width=30, height=30, corner_radius=15, fg_color=color)
        av.grid(row=0, column=0, padx=(6, 6), pady=7)
        av.grid_propagate(False)
        name = mem.get("display_name") or mem.get("username", "?")
        ctk.CTkLabel(av, text=name[0].upper(), font=("Segoe UI", 10, "bold"),
                     text_color="#FFFFFF").place(relx=0.5, rely=0.5, anchor="center")

        info_frame = ctk.CTkFrame(frame, fg_color="transparent")
        info_frame.grid(row=0, column=1, sticky="w")

        name_frame = ctk.CTkFrame(info_frame, fg_color="transparent")
        name_frame.pack(anchor="w")
        ctk.CTkLabel(name_frame, text=name, font=("Segoe UI", 11),
                     text_color=COLORS["sidebar_text"]).pack(side="left")

        role = mem.get("role") or mem.get("channel_role", "member")
        badge_info = _role_badge_info(role)
        if badge_info:
            badge_text, badge_color = badge_info
            ctk.CTkLabel(name_frame, text=badge_text, font=FONTS["role_badge"],
                         text_color="#FFF", fg_color=badge_color, corner_radius=3,
                         width=40, height=14).pack(side="left", padx=(4, 0))

        is_online = mem.get("is_online", False)
        dot_color = COLORS["online_green"] if is_online else COLORS["offline_grey"]
        ctk.CTkFrame(frame, width=8, height=8, corner_radius=4, fg_color=dot_color).grid(
            row=0, column=2, padx=(0, 6))

        dm_btn = ctk.CTkButton(frame, text="DM", width=32, height=22, corner_radius=6,
                                font=("Segoe UI", 9), fg_color=COLORS["accent"],
                                hover_color=COLORS["accent_hover"], text_color="#FFF",
                                command=lambda uid=mem["id"]: self._start_dm(uid))

        def show_dm(e, b=dm_btn):
            b.grid(row=0, column=3, padx=(0, 4))
        def hide_dm(e, b=dm_btn):
            b.grid_forget()

        frame.bind("<Enter>", show_dm)
        frame.bind("<Leave>", hide_dm)

    def _start_dm(self, user_id: int):
        if self._app:
            self._app._start_dm(user_id)


# ---------------------------------------------------------------------------
# Main Application Window
# ---------------------------------------------------------------------------

class ChatApp(ctk.CTk):
    """Main Vortex Chat application window."""

    def __init__(self):
        super().__init__()

        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")

        self.title("Vortex Chat")
        self.geometry("1380x800")
        self.minsize(1000, 600)
        self.configure(fg_color=COLORS["main_bg"])

        # State
        self._user: Optional[dict] = None
        self._company: Optional[dict] = None
        self._channels: List[dict] = []
        self._dm_channels: List[dict] = []
        self._current_channel: Optional[dict] = None
        self._channel_buttons: Dict[int, ChannelButton] = {}
        self._dm_buttons: Dict[int, DMButton] = {}
        self._last_msg_author: Optional[str] = None
        self._typing_timer = None
        self._typing_cooldown = 0
        self._unread_counts: Dict[int, int] = {}
        self._members_visible = True
        self._last_notif_time = 0
        self._current_channel_role = "member"

        # WebSocket
        self._in_q: queue.Queue = queue.Queue()
        self._out_q: queue.Queue = queue.Queue()
        self._ws_thread: Optional[WSThread] = None
        self._auth_callback = None

        # Rich messaging state
        self._replying_to: Optional[dict] = None
        self._selected_attachments: List[str] = []
        self._is_recording: bool = False
        self._recorder = None
        self._voice_record_start_time = 0.0
        self._active_audio_player = None
        
        # Location sharing state
        self._location_sharing_active: bool = False
        self._location_sharing_expires: Optional[datetime] = None
        self._location_current_lat: float = 0.0
        self._location_current_lon: float = 0.0

        self._build_ui()
        self._connect()
        self.after(50, self._poll_queue)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<Control-f>", lambda e: self._focus_search())

    def _connect(self):
        self._ws_thread = WSThread(WS_URL, self._in_q, self._out_q)
        self._ws_thread.start()

    # --- UI Construction ----------------------------------------------------

    def _build_ui(self):
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(1, weight=1)

        self._build_sidebar()
        self._build_main_panel()

    def _build_sidebar(self):
        sidebar = ctk.CTkFrame(self, width=240, corner_radius=0, fg_color=COLORS["sidebar_bg"])
        sidebar.grid(row=0, column=0, sticky="nsew")
        sidebar.grid_propagate(False)
        sidebar.grid_rowconfigure(2, weight=1)
        sidebar.grid_rowconfigure(5, weight=1)
        sidebar.grid_columnconfigure(0, weight=1)

        # Workspace header
        ws_header = ctk.CTkFrame(sidebar, fg_color=COLORS["header_bg"], corner_radius=0, height=56)
        ws_header.grid(row=0, column=0, sticky="ew")
        ws_header.grid_propagate(False)

        self._workspace_label = ctk.CTkLabel(ws_header, text="  Vortex", font=FONTS["title"],
                     text_color=COLORS["accent_light"])
        self._workspace_label.place(relx=0.08, rely=0.5, anchor="w")

        self._admin_btn = ctk.CTkButton(
            ws_header, text="⚙", width=28, height=28, corner_radius=6,
            fg_color="transparent", hover_color=COLORS["sidebar_hover"],
            text_color=COLORS["sidebar_muted"], font=("Segoe UI", 16),
            command=self._open_admin_panel
        )

        self._status_dot = ctk.CTkFrame(ws_header, width=10, height=10, corner_radius=5,
                                         fg_color=COLORS["dnd_red"])
        self._status_dot.place(relx=0.88, rely=0.5, anchor="center")

        # --- CHANNELS section ---
        ch_header = ctk.CTkFrame(sidebar, fg_color="transparent", height=36)
        ch_header.grid(row=1, column=0, sticky="ew", padx=8, pady=(12, 0))
        ch_header.grid_propagate(False)
        ctk.CTkLabel(ch_header, text="CHANNELS", font=FONTS["sidebar_hd"],
                     text_color=COLORS["sidebar_muted"]).place(relx=0, rely=0.5, anchor="w")
        ctk.CTkButton(ch_header, text="+", width=26, height=26, corner_radius=6,
                      fg_color="transparent", hover_color=COLORS["sidebar_hover"],
                      text_color=COLORS["sidebar_muted"], font=("Segoe UI", 16, "bold"),
                      command=self._open_browse_channels).place(relx=1, rely=0.5, anchor="e")

        self._channels_frame = ctk.CTkScrollableFrame(sidebar, fg_color="transparent",
                                                       scrollbar_button_color=COLORS["sidebar_active"],
                                                       scrollbar_button_hover_color=COLORS["accent"])
        self._channels_frame.grid(row=2, column=0, sticky="nsew", padx=4, pady=4)
        self._channels_frame.grid_columnconfigure(0, weight=1)

        ctk.CTkFrame(sidebar, height=1, fg_color=COLORS["divider"]).grid(row=3, column=0, sticky="ew", padx=8)

        # --- DIRECT MESSAGES section ---
        dm_header = ctk.CTkFrame(sidebar, fg_color="transparent", height=36)
        dm_header.grid(row=4, column=0, sticky="ew", padx=8, pady=(8, 0))
        dm_header.grid_propagate(False)
        ctk.CTkLabel(dm_header, text="DIRECT MESSAGES", font=FONTS["sidebar_hd"],
                     text_color=COLORS["sidebar_muted"]).place(relx=0, rely=0.5, anchor="w")
        ctk.CTkButton(dm_header, text="+", width=26, height=26, corner_radius=6,
                      fg_color="transparent", hover_color=COLORS["sidebar_hover"],
                      text_color=COLORS["sidebar_muted"], font=("Segoe UI", 16, "bold"),
                      command=self._open_start_dm_dialog).place(relx=1, rely=0.5, anchor="e")

        self._dm_frame = ctk.CTkScrollableFrame(sidebar, fg_color="transparent",
                                                 scrollbar_button_color=COLORS["sidebar_active"],
                                                 scrollbar_button_hover_color=COLORS["accent"])
        self._dm_frame.grid(row=5, column=0, sticky="nsew", padx=4, pady=4)
        self._dm_frame.grid_columnconfigure(0, weight=1)

        ctk.CTkFrame(sidebar, height=1, fg_color=COLORS["divider"]).grid(row=6, column=0, sticky="ew", padx=8)

        # --- User footer ---
        self._user_footer = ctk.CTkFrame(sidebar, fg_color=COLORS["header_bg"], corner_radius=0, height=64)
        self._user_footer.grid(row=7, column=0, sticky="ew")
        self._user_footer.grid_propagate(False)
        self._avatar_label = ctk.CTkFrame(self._user_footer, width=36, height=36,
                                           corner_radius=18, fg_color=COLORS["accent"])
        self._avatar_label.place(x=12, rely=0.5, anchor="w")
        self._user_name_label = ctk.CTkLabel(self._user_footer, text="Not signed in",
                                              font=FONTS["sidebar"], text_color=COLORS["sidebar_text"])
        self._user_name_label.place(x=58, rely=0.35, anchor="w")
        self._user_status_label = ctk.CTkLabel(self._user_footer, text="connecting...",
                                                font=FONTS["small"], text_color=COLORS["sidebar_muted"])
        self._user_status_label.place(x=58, rely=0.65, anchor="w")

        self._user_settings_btn = ctk.CTkButton(
            self._user_footer, text="⚙", width=28, height=28, corner_radius=6,
            fg_color="transparent", hover_color=COLORS["sidebar_hover"],
            text_color=COLORS["sidebar_muted"], font=("Segoe UI", 16),
            command=self._open_user_settings
        )
        self._user_settings_btn.place(relx=0.88, rely=0.5, anchor="center")

    def _build_main_panel(self):
        main = ctk.CTkFrame(self, corner_radius=0, fg_color=COLORS["main_bg"])
        main.grid(row=0, column=1, sticky="nsew")
        main.grid_rowconfigure(1, weight=1)
        main.grid_columnconfigure(0, weight=1)
        self._main_frame = main

        # --- Header ---
        header = ctk.CTkFrame(main, height=56, corner_radius=0, fg_color=COLORS["header_bg"])
        header.grid(row=0, column=0, columnspan=2, sticky="ew")
        header.grid_propagate(False)
        header.grid_columnconfigure(1, weight=1)

        self._channel_name_label = ctk.CTkLabel(header, text="# Select a channel",
                                                 font=FONTS["channel_hd"], text_color="#FFFFFF")
        self._channel_name_label.grid(row=0, column=0, padx=(20, 8), pady=(6, 0), sticky="w")

        self._search_var = tk.StringVar()
        self._search_entry = ctk.CTkEntry(
            header, textvariable=self._search_var, width=220, height=30,
            fg_color=COLORS["search_bg"], border_color=COLORS["input_border"],
            text_color=COLORS["msg_text"], font=FONTS["small"], corner_radius=6,
            placeholder_text="Search messages... (Ctrl+F)",
        )
        self._search_entry.grid(row=0, column=1, padx=8, pady=12, sticky="e")
        self._search_entry.bind("<Return>", lambda e: self._do_search())
        self._search_entry.bind("<Escape>", lambda e: self._clear_search())

        self._members_toggle = ctk.CTkButton(
            header, text="Members", width=80, height=30, corner_radius=6,
            font=FONTS["small"], fg_color=COLORS["sidebar_active"],
            hover_color=COLORS["sidebar_hover"], text_color=COLORS["sidebar_text"],
            command=self._toggle_members,
        )
        self._members_toggle.grid(row=0, column=2, padx=(0, 12), pady=12)

        self._channel_topic_label = ctk.CTkLabel(header, text="", font=FONTS["small"],
                                                  text_color=COLORS["sidebar_muted"])
        self._channel_topic_label.grid(row=1, column=0, columnspan=3, padx=20, sticky="w")

        # --- Message area ---
        self._msg_frame = ScrollableMessageFrame(main, app_ref=self)
        self._msg_frame.grid(row=1, column=0, sticky="nsew", padx=0, pady=0)

        # --- Members panel (right) ---
        self._members_panel = MembersPanel(main, app_ref=self)
        self._members_panel.grid(row=1, column=1, sticky="nsew")

        # --- Input area ---
        input_panel = ctk.CTkFrame(main, corner_radius=0, fg_color=COLORS["header_bg"])
        input_panel.grid(row=2, column=0, columnspan=2, sticky="ew")
        input_panel.grid_columnconfigure(0, weight=1)

        # Typing indicator label
        self._typing_var = tk.StringVar()
        self._typing_label = ctk.CTkLabel(input_panel, textvariable=self._typing_var, font=FONTS["small"],
                                           text_color=COLORS["msg_muted"])
        self._typing_label.grid(row=0, column=0, sticky="w", padx=16, pady=(4, 0))

        # Reply Preview Frame
        self._reply_preview_frame = ctk.CTkFrame(input_panel, fg_color=COLORS["input_bg"], corner_radius=6)
        self._reply_preview_frame.grid(row=1, column=0, sticky="ew", padx=12, pady=4)
        self._reply_preview_frame.grid_columnconfigure(0, weight=1)
        self._reply_preview_frame.grid_remove() # hidden by default

        self._reply_preview_label = ctk.CTkLabel(self._reply_preview_frame, text="", font=FONTS["small"], text_color=COLORS["msg_text"])
        self._reply_preview_label.grid(row=0, column=0, sticky="w", padx=10, pady=2)
        
        self._reply_preview_close = ctk.CTkButton(self._reply_preview_frame, text="✕", width=20, height=20, corner_radius=10,
                                                   fg_color="transparent", text_color=COLORS["msg_muted"], hover_color=COLORS["sidebar_hover"],
                                                   command=self._clear_reply)
        self._reply_preview_close.grid(row=0, column=1, padx=6, pady=2)

        # Attachment Preview Frame
        self._attachment_preview_frame = ctk.CTkFrame(input_panel, fg_color=COLORS["input_bg"], corner_radius=6)
        self._attachment_preview_frame.grid(row=2, column=0, sticky="ew", padx=12, pady=4)
        self._attachment_preview_frame.grid_columnconfigure(0, weight=1)
        self._attachment_preview_frame.grid_remove() # hidden by default

        self._attachment_preview_label = ctk.CTkLabel(self._attachment_preview_frame, text="", font=FONTS["small"], text_color=COLORS["msg_text"])
        self._attachment_preview_label.grid(row=0, column=0, sticky="w", padx=10, pady=2)
        
        self._attachment_preview_close = ctk.CTkButton(self._attachment_preview_frame, text="✕", width=20, height=20, corner_radius=10,
                                                       fg_color="transparent", text_color=COLORS["msg_muted"], hover_color=COLORS["sidebar_hover"],
                                                       command=self._clear_attachments)
        self._attachment_preview_close.grid(row=0, column=1, padx=6, pady=2)

        # Main Input Row
        input_row = ctk.CTkFrame(input_panel, fg_color="transparent")
        input_row.grid(row=3, column=0, sticky="ew", padx=12, pady=(4, 12))
        input_row.grid_columnconfigure(3, weight=1)

        # 1. Attachment Clip Button
        self._attach_btn = ctk.CTkButton(input_row, text="📎", width=36, height=36, corner_radius=18,
                                          font=("Segoe UI Emoji", 16), fg_color="transparent", text_color=COLORS["sidebar_text"],
                                          hover_color=COLORS["sidebar_hover"], command=self._select_attachment)
        self._attach_btn.grid(row=0, column=0, padx=(0, 6))

        # 2. Voice Recorder mic button
        self._record_btn = ctk.CTkButton(input_row, text="🎤", width=36, height=36, corner_radius=18,
                                          font=("Segoe UI Emoji", 16), fg_color="transparent", text_color=COLORS["sidebar_text"],
                                          hover_color=COLORS["sidebar_hover"], command=self._toggle_voice_recording)
        self._record_btn.grid(row=0, column=1, padx=(0, 6))

        # 3. Location sharing button
        self._location_btn = ctk.CTkButton(input_row, text="📍", width=36, height=36, corner_radius=18,
                                            font=("Segoe UI Emoji", 16), fg_color="transparent", text_color=COLORS["sidebar_text"],
                                            hover_color=COLORS["sidebar_hover"], command=self._show_location_menu)
        self._location_btn.grid(row=0, column=2, padx=(0, 6))

        # 4. Message entry textbox (column 3)
        self._msg_input = ctk.CTkTextbox(input_row, height=36, fg_color=COLORS["input_bg"],
                                          border_color=COLORS["input_border"], border_width=1,
                                          text_color=COLORS["msg_text"], font=FONTS["input"],
                                          corner_radius=10, wrap="word")
        self._msg_input.grid(row=0, column=3, sticky="ew", padx=(0, 6))
        self._msg_input.bind("<Return>", self._on_enter_pressed)
        self._msg_input.bind("<KeyRelease>", self._on_key_release)
        self._msg_input.bind("<Button-1>", self._on_input_clicked)

        # 5. Emoji picker button
        self._emoji_btn = ctk.CTkButton(input_row, text="😀", width=36, height=36, corner_radius=18,
                                         font=("Segoe UI Emoji", 16), fg_color="transparent", text_color=COLORS["sidebar_text"],
                                         hover_color=COLORS["sidebar_hover"], command=self._open_emoji_picker)
        self._emoji_btn.grid(row=0, column=4, padx=(0, 6))

        # 6. Send button
        self._send_btn = ctk.CTkButton(input_row, text="Send", font=FONTS["button"],
                                        width=70, height=36, corner_radius=10,
                                        fg_color=COLORS["accent"], hover_color=COLORS["accent_hover"],
                                        command=self._send_message)
        self._send_btn.grid(row=0, column=5)

        # Welcome splash
        self._splash = ctk.CTkFrame(main, fg_color=COLORS["main_bg"])
        self._splash.grid(row=1, column=0, columnspan=2, sticky="nsew")
        ctk.CTkLabel(self._splash, text="Vortex", font=("Segoe UI", 48, "bold"),
                     text_color=COLORS["accent_light"]).place(relx=0.5, rely=0.40, anchor="center")
        ctk.CTkLabel(self._splash, text="Select a channel from the sidebar to start chatting",
                     font=FONTS["msg_body"], text_color=COLORS["sidebar_muted"]).place(relx=0.5, rely=0.52, anchor="center")

    # --- Queue polling -------------------------------------------------------

    def _poll_queue(self):
        try:
            while True:
                msg = self._in_q.get_nowait()
                self._handle_server_message(msg)
        except queue.Empty:
            pass
        self.after(50, self._poll_queue)

    def _handle_server_message(self, msg: dict):
        status = msg.get("status")
        action = msg.get("action")

        if status == "connected":
            self._on_ws_connected()
            return
        if status == "disconnected":
            self._on_ws_disconnected()
            return
        if status == "error" and not action:
            self._show_status(f"Connection error: {msg.get('message', '')}")
            return

        # 2FA / Verification Custom Event Routing
        if action == "registered_unverified":
            username = msg.get("username", "")
            email_addr = msg.get("email", "")
            if hasattr(self, "_auth_dialog") and self._auth_dialog.winfo_exists():
                self._auth_dialog.show_verification_screen(username, email_addr, "email_verify")
                self._auth_dialog._error_var.set(msg.get("message", ""))
            if self._auth_callback:
                self._auth_callback = None
            return

        if action == "login_2fa_required":
            username = msg.get("username", "")
            method = msg.get("method", "email")
            if hasattr(self, "_auth_dialog") and self._auth_dialog.winfo_exists():
                self._auth_dialog.show_verification_screen(username, "", f"2fa_{method}")
                self._auth_dialog._error_var.set(msg.get("message", ""))
            if self._auth_callback:
                self._auth_callback = None
            return

        if action in ("verification_code_resent", "resend_login_otp"):
            if hasattr(self, "_auth_dialog") and self._auth_dialog.winfo_exists():
                self._auth_dialog._error_var.set(msg.get("message", "Code resent successfully."))
            return

        if action == "totp_setup_requested":
            if hasattr(self, "_user_settings") and self._user_settings.winfo_exists():
                self._user_settings.on_totp_setup_data(msg.get("secret", ""), msg.get("provisioning_url", ""))
            return

        if action == "totp_setup_confirmed":
            if hasattr(self, "_user_settings") and self._user_settings.winfo_exists():
                self._user_settings.on_totp_setup_confirmed(True, "", msg.get("user"))
            return

        if action == "2fa_method_updated":
            if hasattr(self, "_user_settings") and self._user_settings.winfo_exists():
                self._user_settings.on_method_update_result(True, "", msg.get("user"))
            return

        # Auth responses — handle logged_in, registered_admin, registered_member
        if action in ("logged_in", "registered_admin", "registered_member"):
            self._user = msg.get("user", {})
            self._company = msg.get("company", {})
            self._unread_counts = {int(k): v for k, v in msg.get("unread_counts", {}).items()}
            self._on_authenticated(
                self._user,
                msg.get("channels", []),
                msg.get("dm_channels", []),
            )
            for cid, count in list(self._unread_counts.items()):
                if cid in self._channel_buttons:
                    self._channel_buttons[cid].set_unread(count)
                if cid in self._dm_buttons:
                    self._dm_buttons[cid].set_unread(count)

            # Admin signup: show company code modal
            if action == "registered_admin":
                company_code = msg.get("company_code", "????")
                company_name = self._company.get("company_name", "Your Company")
                self.after(200, lambda: CompanyCodeDialog(self, company_name, company_code, None))

            # Notify auth callback
            if self._auth_callback:
                self._auth_callback(True, "")
                self._auth_callback = None
            return

        if status == "error":
            error_msg = msg.get("message", "Unknown error")
            
            # Catch verification/settings-specific errors
            if action == "login_unverified":
                username = msg.get("username", "")
                if hasattr(self, "_auth_dialog") and self._auth_dialog.winfo_exists():
                    self._auth_dialog.show_verification_screen(username, "", "email_verify")
                    self._auth_dialog._error_var.set(error_msg)
                if self._auth_callback:
                    self._auth_callback = None
                return
            if action == "confirm_totp_setup":
                if hasattr(self, "_user_settings") and self._user_settings.winfo_exists():
                    self._user_settings.on_totp_setup_confirmed(False, error_msg)
                return
            if action == "update_2fa_method":
                if hasattr(self, "_user_settings") and self._user_settings.winfo_exists():
                    self._user_settings.on_method_update_result(False, error_msg)
                return

            if self._auth_callback:
                self._auth_callback(False, error_msg)
                self._auth_callback = None
            else:
                self._show_status(f"Error: {error_msg}")
            return

        # --- Broadcast events ---
        if action == "channels":
            self._update_channel_list(msg.get("channels", []))
        elif action == "joined_channel":
            self._on_joined_channel(msg)
        elif action == "new_message":
            self._on_new_message(msg.get("message", {}))
        elif action == "channel_created":
            ch = msg.get("channel", {})
            if not ch.get("is_dm"):
                self._add_channel_button(ch)
        elif action == "typing":
            self._show_typing(msg.get("display_name") or msg.get("username", "Someone"))
        elif action == "user_joined":
            ch_id = msg.get("channel_id")
            if ch_id == (self._current_channel or {}).get("id"):
                name = msg.get("display_name", msg.get("username"))
                self._msg_frame.add_system_message(f">> {name} joined the channel")
        elif action == "user_left":
            ch_id = msg.get("channel_id")
            if ch_id == (self._current_channel or {}).get("id"):
                self._msg_frame.add_system_message(f"<< {msg.get('username')} left the channel")
        elif action == "message_edited":
            new_msg = msg.get("message", {})
            mid = new_msg.get("id")
            if mid:
                self._msg_frame.update_message(mid, new_msg)
        elif action == "message_deleted":
            mid = msg.get("message_id")
            if mid:
                self._msg_frame.remove_message(mid)
        elif action == "reaction_updated":
            mid = msg.get("message_id")
            reactions = msg.get("reactions", [])
            if mid:
                self._msg_frame.update_reactions(mid, reactions)
        elif action == "location_updated":
            mid = msg.get("message_id")
            lat = msg.get("latitude")
            lon = msg.get("longitude")
            expires_at = msg.get("expires_at")
            if mid:
                self._msg_frame.update_location_message(mid, lat, lon, expires_at, True)
        elif action == "location_stopped":
            user_id = msg.get("user_id")
            if user_id == (self._user or {}).get("id"):
                self._location_sharing_active = False
                self._location_sharing_expires = None
            for mid, w_data in list(self._msg_frame._message_widgets.items()):
                loc_share = w_data.get("location_share")
                if loc_share and w_data.get("author") and loc_share.get("user_id") == user_id:
                    loc_share["is_active"] = False
                    self._msg_frame.update_location_message(mid, loc_share.get("latitude"), loc_share.get("longitude"), loc_share.get("expires_at"), False)
        elif action == "stop_location_updates":
            self._location_sharing_active = False
            self._location_sharing_expires = None
        elif action == "dm_started":
            self._on_dm_started(msg)
        elif action == "dm_created":
            dm_ch = msg.get("channel", {})
            dm_user = msg.get("dm_user", {})
            dm_ch["dm_user"] = dm_user
            self._add_dm_button(dm_ch)
        elif action == "unread_message":
            ch_id = msg.get("channel_id")
            self._increment_unread(ch_id)
            m = msg.get("message", {})
            self._send_desktop_notification(m, ch_id)
        elif action == "user_status":
            pass
        elif action == "users":
            if hasattr(self, "_admin_panel") and self._admin_panel.winfo_exists():
                self._admin_panel.update_users_dropdown(msg.get("users", []))
        elif action == "search_results":
            self._show_search_results(msg.get("messages", []))
        elif action == "channel_members":
            self._members_panel.update_members(msg.get("members", []))
        elif action == "browse_channels":
            if hasattr(self, "_browse_dialog") and self._browse_dialog.winfo_exists():
                self._browse_dialog.update_list(msg.get("channels", []))
        elif action == "dm_eligible_users":
            if hasattr(self, "_start_dm_dialog") and self._start_dm_dialog.winfo_exists():
                self._start_dm_dialog.update_list(msg.get("users", []))
        elif action == "pending_requests":
            if hasattr(self, "_admin_panel") and self._admin_panel.winfo_exists():
                self._admin_panel.update_requests(msg.get("requests", []))
        elif action == "channel_members_admin":
            if hasattr(self, "_admin_panel") and self._admin_panel.winfo_exists():
                self._admin_panel.update_members(msg.get("members", []))
        elif action == "member_updated":
            if hasattr(self, "_admin_panel") and self._admin_panel.winfo_exists():
                self._admin_panel.refresh_members()
        elif action == "request_approved":
            ch = msg.get("channel", {})
            for i, c in enumerate(self._channels):
                if c["id"] == ch["id"]:
                    ch["user_role"] = "member"
                    ch["user_status"] = "approved"
                    self._channels[i] = ch
                    break
            self._update_channel_list(self._channels)
            if self._current_channel and self._current_channel["id"] == ch["id"]:
                self._join_channel(ch)
            self._show_status(f"Your request to join #{ch.get('name')} was approved!")
        elif action == "request_rejected":
            cid = msg.get("channel_id")
            for c in self._channels:
                if c["id"] == cid:
                    c["user_status"] = "rejected"
                    break
            self._update_channel_list(self._channels)
            self._show_status("Your request to join was rejected.")
        elif action == "removed_from_channel":
            cid = msg.get("channel_id")
            self._channels = [c for c in self._channels if c["id"] != cid or not c.get("is_private")]
            for c in self._channels:
                if c["id"] == cid:
                    c["user_role"] = "viewer"
                    c["user_status"] = "none"
            self._update_channel_list(self._channels)
            if self._current_channel and self._current_channel["id"] == cid:
                self._splash.tkraise()
                self._current_channel = None
            self._show_status("You were removed from the channel.")
        elif action == "membership_updated":
            cid = msg.get("channel_id")
            new_role = msg.get("role")
            new_status = msg.get("status")
            for c in self._channels:
                if c["id"] == cid:
                    c["user_role"] = new_role
                    c["user_status"] = new_status
            self._update_channel_list(self._channels)
            if self._current_channel and self._current_channel["id"] == cid:
                if new_status == "approved":
                    self._ws_thread.send({"action": "join_channel", "channel_id": cid})
        elif action == "request_notification":
            m = {"author_display_name": "System Request", "content": msg.get("message", "New request")}
            self._send_desktop_notification(m, msg.get("channel_id", 0))
            self._show_status(msg.get("message"))
            if hasattr(self, "_admin_panel") and self._admin_panel.winfo_exists():
                self._admin_panel.refresh_requests()
        # Organization events
        elif action == "org_users":
            if hasattr(self, "_admin_panel") and self._admin_panel.winfo_exists():
                self._admin_panel.update_org_users(msg.get("users", []))
        elif action == "org_promoted":
            self._user = msg.get("user", self._user)
            self._show_status(msg.get("message", "You have been promoted to Channel Admin."))
            self._update_admin_button_visibility()
        elif action == "org_demoted":
            self._user = msg.get("user", self._user)
            self._show_status(msg.get("message", "Your admin privileges have been removed."))
            self._update_admin_button_visibility()
        elif action == "org_removed":
            self._show_status(msg.get("message", "Your account has been deactivated."))
        elif action == "code_regenerated":
            if hasattr(self, "_admin_panel") and self._admin_panel.winfo_exists():
                self._admin_panel.on_code_regenerated(msg.get("company_code", ""))

    # --- WS lifecycle --------------------------------------------------------

    def _on_ws_connected(self):
        self._status_dot.configure(fg_color=COLORS["online_green"])
        self._user_status_label.configure(text="connected")
        self.after(100, self._show_auth_dialog)

    def _on_ws_disconnected(self):
        self._status_dot.configure(fg_color=COLORS["dnd_red"])
        self._user_status_label.configure(text="disconnected — reconnecting...")

    def _show_auth_dialog(self):
        self._auth_dialog = AuthDialog(self, self._initiate_auth)

    def _initiate_auth(self, payload: dict, callback):
        self._auth_callback = callback
        self._ws_thread.send(payload)

    # --- Auth ----------------------------------------------------------------

    def _on_authenticated(self, user: dict, channels: List[dict], dm_channels: List[dict]):
        name = user.get("display_name") or user.get("username", "User")
        color = user.get("avatar_color") or avatar_color_for(user.get("username", ""))
        role = user.get("role", "member")

        self._user_name_label.configure(text=name)
        role_labels = {"lead_admin": "Owner", "channel_admin": "Admin", "member": "Member"}
        role_display = role_labels.get(role, role)
        self._user_status_label.configure(text=f"online  ·  {role_display}")
        self._avatar_label.configure(fg_color=color)

        # Update workspace header with company name
        if self._company:
            company_name = self._company.get("company_name", "Vortex")
            self._workspace_label.configure(text=f"  {company_name[:18]}")

        self._update_channel_list(channels)
        self._update_dm_list(dm_channels)
        self._update_admin_button_visibility()

    # --- Channel management --------------------------------------------------

    def _update_channel_list(self, channels: List[dict]):
        self._channels = channels
        for w in self._channels_frame.winfo_children():
            w.destroy()
        self._channel_buttons.clear()
        for ch in channels:
            self._add_channel_button(ch)

    def _add_channel_button(self, channel: dict):
        if channel["id"] in self._channel_buttons:
            return
        btn = ChannelButton(self._channels_frame, channel, command=self._join_channel)
        btn.pack(fill="x", padx=2, pady=1)
        self._channel_buttons[channel["id"]] = btn
        if channel not in self._channels:
            self._channels.append(channel)

    def _update_dm_list(self, dm_channels: List[dict]):
        self._dm_channels = dm_channels
        for w in self._dm_frame.winfo_children():
            w.destroy()
        self._dm_buttons.clear()
        for dm in dm_channels:
            self._add_dm_button(dm)

    def _add_dm_button(self, dm_data: dict):
        ch_id = dm_data["id"]
        if ch_id in self._dm_buttons:
            return
        btn = DMButton(self._dm_frame, dm_data, command=self._join_dm)
        btn.pack(fill="x", padx=2, pady=1)
        self._dm_buttons[ch_id] = btn
        if dm_data not in self._dm_channels:
            self._dm_channels.append(dm_data)

    def _join_channel(self, channel: dict):
        if self._current_channel and self._current_channel["id"] == channel["id"]:
            return
        if not self._user:
            return
        for btn in self._channel_buttons.values():
            btn.set_active(False)
        for btn in self._dm_buttons.values():
            btn.set_active(False)
        if channel["id"] in self._channel_buttons:
            self._channel_buttons[channel["id"]].set_active(True)
        self._ws_thread.send({"action": "join_channel", "channel_id": channel["id"]})

    def _join_dm(self, dm_data: dict):
        ch_id = dm_data["id"]
        if self._current_channel and self._current_channel["id"] == ch_id:
            return
        for btn in self._channel_buttons.values():
            btn.set_active(False)
        for btn in self._dm_buttons.values():
            btn.set_active(False)
        if ch_id in self._dm_buttons:
            self._dm_buttons[ch_id].set_active(True)
        self._ws_thread.send({"action": "join_channel", "channel_id": ch_id})

    def _on_joined_channel(self, data: dict):
        channel = data.get("channel", {})
        messages = data.get("messages", [])
        members = data.get("members", [])

        self._current_channel = channel
        self._splash.lower()

        ch_id = channel["id"]
        self._unread_counts[ch_id] = 0
        if ch_id in self._channel_buttons:
            self._channel_buttons[ch_id].set_unread(0)
        if ch_id in self._dm_buttons:
            self._dm_buttons[ch_id].set_unread(0)

        self._ws_thread.send({"action": "mark_read", "channel_id": ch_id})

        if channel.get("is_dm"):
            dm_user = channel.get("dm_user", {})
            name = dm_user.get("display_name") or dm_user.get("username", "Direct Message")
            self._channel_name_label.configure(text=f"@ {name}")
            self._channel_topic_label.configure(text="Direct message")
        else:
            prefix = "\U0001f512 " if channel.get("is_private") else "# "
            self._channel_name_label.configure(text=f"{prefix}{channel.get('name', '')}")
            topic = channel.get("topic") or channel.get("description") or ""
            self._channel_topic_label.configure(text=topic[:80])

        self._msg_frame.clear()
        self._last_msg_author = None
        welcome = f"Welcome to #{channel.get('name')}!" if not channel.get("is_dm") else "Start of conversation"
        self._msg_frame.add_system_message(welcome)

        for m in messages:
            is_own = self._user and m.get("author_id") == self._user["id"]
            show_header = m.get("author_username") != self._last_msg_author
            self._msg_frame.add_message(m, is_own=is_own, show_header=show_header)
            self._last_msg_author = m.get("author_username")

        for mem in members:
            mem["is_online"] = mem.get("status", "offline") == "online"
        self._members_panel.update_members(members)

        role = data.get("channel_role", "member")
        self._current_channel_role = role

        self._msg_input.configure(state="normal")
        self._msg_input.delete("1.0", "end")

        if role == "viewer":
            self._msg_input.insert("1.0", "Request access to send messages")
            self._msg_input.configure(state="disabled", text_color=COLORS["msg_muted"])
            self._send_btn.configure(state="disabled")
        else:
            self._msg_input.configure(state="normal", text_color=COLORS["msg_text"])
            self._send_btn.configure(state="normal")
            self._msg_input.focus_set()

    # --- Messaging -----------------------------------------------------------

    def _on_enter_pressed(self, event):
        if not (event.state & 0x1):
            self._send_message()
            return "break"

    def _on_key_release(self, event):
        now = time.time()
        if self._current_channel and self._user and now - self._typing_cooldown > 2:
            self._typing_cooldown = now
            self._ws_thread.send({"action": "typing", "channel_id": self._current_channel["id"]})

    def _send_message(self):
        if not self._current_channel or not self._user:
            return
        
        content = self._msg_input.get("1.0", "end").strip()
        attachments = self._selected_attachments.copy()
        
        if not content and not attachments:
            return
            
        self._msg_input.delete("1.0", "end")
        self._clear_attachments()
        
        reply_to_id = self._replying_to["id"] if self._replying_to else None
        self._clear_reply()
        
        if attachments:
            self._send_btn.configure(state="disabled", text="Sending...")
            self._msg_input.configure(state="disabled")
            
            def upload_and_send():
                uploaded_meta = []
                try:
                    for fp in attachments:
                        res = upload_file_http(
                            fp, 
                            self._user["id"], 
                            self._user["company_id"], 
                            self._current_channel["id"]
                        )
                        if res.get("status") == "ok":
                            uploaded_meta.append({
                                "file_path": res.get("file_path"),
                                "file_type": res.get("file_type"),
                                "file_size": res.get("file_size")
                            })
                        else:
                            raise Exception(res.get("message", "Upload failed"))
                            
                    self.after(0, lambda: self._complete_message_send(content, uploaded_meta, reply_to_id))
                except Exception as e:
                    err_msg = str(e)
                    self.after(0, lambda: tk.messagebox.showerror("Upload Error", f"Failed to upload file: {err_msg}", parent=self))
                    self.after(0, self._reset_input_state)
                    
            threading.Thread(target=upload_and_send, daemon=True).start()
        else:
            self._complete_message_send(content, [], reply_to_id)

    def _complete_message_send(self, content, attachments_meta, reply_to_id=None, message_type="text"):
        self._reset_input_state()
        self._ws_thread.send({
            "action": "send_message",
            "channel_id": self._current_channel["id"],
            "content": content,
            "message_type": message_type,
            "reply_to_id": reply_to_id,
            "attachments": attachments_meta
        })

    def _send_voice_message(self, local_wav_path):
        self._send_btn.configure(state="disabled", text="Sending...")
        self._msg_input.configure(state="disabled")
        
        def upload_and_send():
            try:
                res = upload_file_http(
                    local_wav_path, 
                    self._user["id"], 
                    self._user["company_id"], 
                    self._current_channel["id"]
                )
                if res.get("status") == "ok":
                    uploaded_meta = [{
                        "file_path": res.get("file_path"),
                        "file_type": res.get("file_type"),
                        "file_size": res.get("file_size")
                    }]
                    self.after(0, lambda: self._complete_message_send(
                        "", 
                        uploaded_meta, 
                        reply_to_id=None, 
                        message_type="voice"
                    ))
                else:
                    raise Exception(res.get("message", "Upload failed"))
            except Exception as e:
                err_msg = str(e)
                self.after(0, lambda: tk.messagebox.showerror("Voice Upload Error", f"Failed to upload voice message: {err_msg}", parent=self))
                self.after(0, self._reset_input_state)
                
        threading.Thread(target=upload_and_send, daemon=True).start()

    def _reset_input_state(self):
        self._send_btn.configure(state="normal", text="Send")
        self._msg_input.configure(state="normal")
        self._msg_input.focus_set()

    def _clear_reply(self):
        self._replying_to = None
        self._reply_preview_frame.grid_remove()

    def _show_location_menu(self):
        menu = tk.Menu(self, tearoff=0, bg=COLORS["main_bg"], fg=COLORS["sidebar_text"],
                       activebackground=COLORS["sidebar_hover"], activeforeground="#FFFFFF", bd=1)
        menu.add_command(label="Share for 15 minutes", command=lambda: self._start_location_sharing(15))
        menu.add_command(label="Share for 1 hour", command=lambda: self._start_location_sharing(60))
        menu.add_command(label="Share for 8 hours", command=lambda: self._start_location_sharing(480))
        
        has_active = getattr(self, "_location_sharing_active", False)
        if has_active:
            menu.add_separator()
            menu.add_command(label="Stop sharing", command=self._stop_location_sharing)
        else:
            menu.add_separator()
            menu.add_command(label="Stop sharing (Disabled)", state="disabled")
            
        x = self._location_btn.winfo_rootx()
        y = self._location_btn.winfo_rooty() - 110
        menu.post(x, y)

    def _start_location_sharing(self, duration_minutes):
        self._location_btn.configure(state="disabled")
        
        def fetch_coords():
            lat = 6.9318
            lon = 79.8863
            try:
                import urllib.request
                import json
                req = urllib.request.Request("http://ip-api.com/json/", timeout=3)
                with urllib.request.urlopen(req) as res:
                    geo = json.loads(res.read().decode("utf-8"))
                    if geo.get("status") == "success":
                        lat = float(geo.get("lat"))
                        lon = float(geo.get("lon"))
            except Exception as e:
                print(f"Failed to fetch IP coordinates, using fallback: {e}")
                
            self.after(0, lambda: self._show_confirmation_dialog(lat, lon, duration_minutes))
            
        threading.Thread(target=fetch_coords, daemon=True).start()

    def _show_confirmation_dialog(self, default_lat, default_lon, duration_minutes):
        self._location_btn.configure(state="normal")
        
        def on_confirm(lat, lon):
            self._ws_thread.send({
                "action": "send_message",
                "channel_id": self._current_channel["id"],
                "content": "📍 Shared live location",
                "message_type": "location",
                "duration_minutes": duration_minutes,
                "latitude": lat,
                "longitude": lon
            })
            
            self._location_sharing_active = True
            from datetime import datetime, timedelta
            self._location_sharing_expires = datetime.now() + timedelta(minutes=duration_minutes)
            self._location_current_lat = lat
            self._location_current_lon = lon
            self._run_location_update_loop()
            
        LocationConfirmationDialog(self, default_lat, default_lon, on_confirm)

    def _run_location_update_loop(self):
        if not getattr(self, "_location_sharing_active", False):
            return
            
        from datetime import datetime
        if datetime.now() >= getattr(self, "_location_sharing_expires", datetime.min):
            self._stop_location_sharing()
            return
            
        def update_task():
            try:
                import random
                lat_jitter = random.uniform(-0.00008, 0.00008)
                lon_jitter = random.uniform(-0.00008, 0.00008)
                
                new_lat = self._location_current_lat + lat_jitter
                new_lon = self._location_current_lon + lon_jitter
                
                self._location_current_lat = new_lat
                self._location_current_lon = new_lon
                
                self._ws_thread.send({
                    "action": "update_location",
                    "latitude": new_lat,
                    "longitude": new_lon
                })
            except Exception as e:
                print(f"Error sending location update: {e}")
                
        threading.Thread(target=update_task, daemon=True).start()
        self.after(30000, self._run_location_update_loop)

    def _stop_location_sharing(self):
        self._location_sharing_active = False
        self._location_sharing_expires = None
        if self._current_channel:
            self._ws_thread.send({
                "action": "stop_location_sharing",
                "channel_id": self._current_channel["id"]
            })

    def _set_reply(self, msg):
        self._replying_to = msg
        author = msg.get("author_display_name") or msg.get("author_username") or "Unknown"
        snippet = msg.get("content", "")
        if msg.get("message_type") == "voice":
            snippet = "[Voice Message]"
        elif msg.get("attachments"):
            snippet = f"[Attachment] {snippet}"
        if len(snippet) > 50:
            snippet = snippet[:50] + "..."
        self._reply_preview_label.configure(text=f"Replying to @{author}: \"{snippet}\"")
        self._reply_preview_frame.grid()

    def _clear_attachments(self):
        self._selected_attachments = []
        self._attachment_preview_frame.grid_remove()

    def _select_attachment(self):
        from tkinter import filedialog
        file_path = filedialog.askopenfilename(
            title="Select File to Attach",
            parent=self
        )
        if not file_path:
            return
            
        file_size = os.path.getsize(file_path)
        if file_size > 25 * 1024 * 1024:
            tk.messagebox.showerror(
                "File Too Large", 
                "The selected file exceeds the 25MB limit. Please select a smaller file.",
                parent=self
            )
            return
            
        ext = os.path.splitext(file_path)[1].lower()
        if ext in (".exe", ".bat", ".sh", ".cmd", ".msi", ".lnk", ".vbs", ".ps1"):
            tk.messagebox.showerror(
                "Blocked File Type", 
                "Executable files (.exe, .bat, .sh, etc.) cannot be attached for security reasons.",
                parent=self
            )
            return
            
        self._selected_attachments = [file_path]
        filename = os.path.basename(file_path)
        size_mb = file_size / (1024 * 1024)
        self._attachment_preview_label.configure(text=f"📎 {filename} ({size_mb:.2f} MB)")
        self._attachment_preview_frame.grid()

    def _open_emoji_picker(self):
        picker = EmojiPickerWindow(self, self._on_emoji_selected)
        picker.grab_set()

    def _on_emoji_selected(self, emoji_char):
        self._msg_input.insert("insert", emoji_char)
        self._msg_input.focus_set()

    def _toggle_voice_recording(self):
        if self._is_recording:
            self._is_recording = False
            self._record_btn.configure(text="🎤", fg_color="transparent")
            self._typing_var.set("")
            
            temp_wav = os.path.join("client", "cache", "temp_voice.wav")
            os.makedirs(os.path.dirname(temp_wav), exist_ok=True)
            
            if self._recorder and self._recorder.stop_recording(temp_wav):
                self._send_voice_message(temp_wav)
            else:
                tk.messagebox.showerror("Recording Failed", "Failed to capture audio.", parent=self)
            self._recorder = None
        else:
            self._recorder = AudioRecorder()
            if self._recorder.start_recording():
                self._is_recording = True
                self._record_btn.configure(text="🔴", fg_color=COLORS["dnd_red"])
                self._voice_record_start_time = time.time()
                self._update_recording_timer()
            else:
                tk.messagebox.showerror("Recording Error", "Could not start audio recording. Check your microphone settings.", parent=self)

    def _update_recording_timer(self):
        if self._is_recording:
            elapsed = int(time.time() - self._voice_record_start_time)
            mins = elapsed // 60
            secs = elapsed % 60
            self._typing_var.set(f"Voice recording: {mins}:{secs:02d}")
            self.after(1000, self._update_recording_timer)

    def _on_new_message(self, msg: dict):
        if not self._current_channel:
            return
        if msg.get("channel_id") != self._current_channel["id"]:
            return
        is_own = self._user and msg.get("author_id") == self._user["id"]
        show_header = msg.get("author_username") != self._last_msg_author
        self._msg_frame.add_message(msg, is_own=is_own, show_header=show_header)
        self._last_msg_author = msg.get("author_username")

    # --- Typing indicator ----------------------------------------------------

    def _show_typing(self, display_name: str):
        self._typing_var.set(f"{display_name} is typing...")
        if self._typing_timer:
            self.after_cancel(self._typing_timer)
        self._typing_timer = self.after(3000, lambda: self._typing_var.set(""))

    # --- Unread badges -------------------------------------------------------

    def _increment_unread(self, channel_id: int):
        self._unread_counts[channel_id] = self._unread_counts.get(channel_id, 0) + 1
        count = self._unread_counts[channel_id]
        if channel_id in self._channel_buttons:
            self._channel_buttons[channel_id].set_unread(count)
        if channel_id in self._dm_buttons:
            self._dm_buttons[channel_id].set_unread(count)

    # --- Desktop notifications -----------------------------------------------

    def _send_desktop_notification(self, msg: dict, channel_id: int):
        if not HAS_NOTIFICATIONS:
            return
        now = time.time()
        if now - self._last_notif_time < 5:
            return
        self._last_notif_time = now
        author = msg.get("author_display_name") or msg.get("author_username", "Someone")
        content = msg.get("content", "")[:100]
        try:
            desktop_notify.notify(
                title=f"Vortex Chat — {author}",
                message=content,
                timeout=5,
            )
        except Exception:
            pass

    # --- Context menu actions ------------------------------------------------

    def _open_edit_dialog(self, msg: dict):
        EditMessageDialog(self, msg, self._do_edit_message)

    def _do_edit_message(self, msg_id: int, new_content: str):
        self._ws_thread.send({"action": "edit_message", "message_id": msg_id, "content": new_content})

    def _open_delete_dialog(self, msg: dict):
        DeleteConfirmDialog(self, msg, self._do_delete_message)

    def _do_delete_message(self, msg_id: int):
        self._ws_thread.send({"action": "delete_message", "message_id": msg_id})

    # --- Reactions -----------------------------------------------------------

    def _toggle_reaction(self, msg_id: int, emoji: str):
        self._ws_thread.send({"action": "toggle_reaction", "message_id": msg_id, "emoji": emoji})

    # --- DMs -----------------------------------------------------------------

    def _start_dm(self, target_user_id: int):
        if not self._user:
            return
        self._ws_thread.send({"action": "start_dm", "target_user_id": target_user_id})

    def _on_dm_started(self, data: dict):
        dm_ch = data.get("channel", {})
        self._add_dm_button(dm_ch)
        self._join_dm(dm_ch)

    # --- Channel creation ----------------------------------------------------

    def _open_create_channel(self):
        if not self._user:
            return
        CreateChannelDialog(self, self._on_create_channel)

    def _on_create_channel(self, name: str, description: str, is_private: bool):
        self._ws_thread.send({
            "action": "create_channel",
            "name": name,
            "description": description,
            "is_private": is_private,
        })

    # --- Search --------------------------------------------------------------

    def _focus_search(self):
        self._search_entry.focus_set()

    def _do_search(self):
        query = self._search_var.get().strip()
        if not query or not self._current_channel:
            return
        self._ws_thread.send({
            "action": "search_messages",
            "channel_id": self._current_channel["id"],
            "query": query,
        })

    def _clear_search(self):
        self._search_var.set("")
        self._msg_input.focus_set()

    def _show_search_results(self, messages: List[dict]):
        if not messages:
            self._show_status("No results found.")
            return
        self._msg_frame.clear()
        self._last_msg_author = None
        self._msg_frame.add_system_message(f"-- Search results ({len(messages)} found) --")
        for m in messages:
            is_own = self._user and m.get("author_id") == self._user["id"]
            self._msg_frame.add_message(m, is_own=is_own, show_header=True)

    # --- Members toggle ------------------------------------------------------

    def _toggle_members(self):
        if self._members_visible:
            self._members_panel.grid_forget()
            self._members_visible = False
            self._members_toggle.configure(fg_color="transparent")
        else:
            self._members_panel.grid(row=1, column=1, sticky="nsew")
            self._members_visible = True
            self._members_toggle.configure(fg_color=COLORS["sidebar_active"])

    # --- Utilities -----------------------------------------------------------

    def _show_status(self, text: str):
        if self._current_channel:
            self._msg_frame.add_system_message(text)

    def _on_close(self):
        if self._ws_thread:
            self._ws_thread.stop()
        self.destroy()

    def _on_input_clicked(self, event):
        if hasattr(self, "_current_channel_role") and self._current_channel_role == "viewer":
            if self._current_channel:
                self._ws_thread.send({"action": "join_channel", "channel_id": self._current_channel["id"]})
                self._show_status("Requesting access/joining channel...")

    def _open_browse_channels(self):
        if not self._user:
            return
        self._browse_dialog = BrowseChannelsDialog(self)

    def _open_start_dm_dialog(self):
        if not self._user:
            return
        self._start_dm_dialog = StartDMDialog(self)

    def _open_admin_panel(self):
        if not self._user:
            return
        self._admin_panel = AdminPanelWindow(self)

    def _open_user_settings(self):
        if not self._user:
            return
        self._user_settings = UserSettingsWindow(self)

    def _update_admin_button_visibility(self):
        if not self._user:
            self._admin_btn.place_forget()
            return
        role = self._user.get("role", "member")
        is_admin_role = role in ("lead_admin", "channel_admin")
        is_channel_admin_anywhere = any(ch.get("user_role") == "admin" for ch in self._channels)
        if is_admin_role or is_channel_admin_anywhere:
            self._admin_btn.place(relx=0.72, rely=0.5, anchor="center")
        else:
            self._admin_btn.place_forget()


# ---------------------------------------------------------------------------
# Browse Channels Dialog
# ---------------------------------------------------------------------------

class BrowseChannelsDialog(ctk.CTkToplevel):
    def __init__(self, master):
        super().__init__(master)
        self.title("Browse Channels")
        self.geometry("640x500")
        self.resizable(False, False)
        self.configure(fg_color=COLORS["main_bg"])
        self.grab_set()
        self._app = master
        self.after(100, self._center)
        self._build_ui()
        self.refresh_list()

    def _center(self):
        self.update_idletasks()
        w, h = self.winfo_width(), self.winfo_height()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")

    def _build_ui(self):
        ctk.CTkLabel(self, text="Browse Channels", font=FONTS["channel_hd"],
                     text_color="#FFFFFF").pack(pady=(20, 10))

        filter_frame = ctk.CTkFrame(self, fg_color="transparent")
        filter_frame.pack(fill="x", padx=20, pady=5)
        self._filter_var = tk.StringVar()
        self._filter_entry = ctk.CTkEntry(
            filter_frame, textvariable=self._filter_var, placeholder_text="Filter channels...",
            fg_color=COLORS["input_bg"], border_color=COLORS["input_border"], text_color=COLORS["msg_text"],
            font=FONTS["small"], height=32
        )
        self._filter_entry.pack(side="left", fill="x", expand=True, padx=(0, 10))
        self._filter_entry.bind("<KeyRelease>", lambda e: self._apply_filter())

        ctk.CTkButton(
            filter_frame, text="Refresh", width=80, height=32, corner_radius=6,
            fg_color=COLORS["sidebar_active"], hover_color=COLORS["sidebar_hover"], text_color="#FFF",
            command=self.refresh_list
        ).pack(side="right")

        self._scroll = ctk.CTkScrollableFrame(self, fg_color=COLORS["sidebar_bg"],
                                               scrollbar_button_color=COLORS["sidebar_active"])
        self._scroll.pack(fill="both", expand=True, padx=20, pady=15)
        self._scroll.grid_columnconfigure(0, weight=1)

        self._channels_data: List[dict] = []

    def refresh_list(self):
        self._app._ws_thread.send({"action": "get_browse_channels"})

    def update_list(self, channels: List[dict]):
        self._channels_data = channels
        self._apply_filter()

    def _apply_filter(self):
        for w in self._scroll.winfo_children():
            w.destroy()

        query = self._filter_var.get().strip().lower()
        row = 0
        for ch in self._channels_data:
            if query and query not in ch["name"].lower() and query not in (ch.get("description") or "").lower():
                continue
            self._add_channel_row(ch, row)
            row += 1

    def _add_channel_row(self, ch: dict, row: int):
        item_frame = ctk.CTkFrame(self._scroll, fg_color=COLORS["main_bg"], corner_radius=8, height=64)
        item_frame.grid(row=row, column=0, sticky="ew", padx=5, pady=4)
        item_frame.grid_propagate(False)
        item_frame.grid_columnconfigure(0, weight=1)

        info = ctk.CTkFrame(item_frame, fg_color="transparent")
        info.grid(row=0, column=0, sticky="w", padx=12, pady=10)

        header = ctk.CTkFrame(info, fg_color="transparent")
        header.pack(anchor="w")

        prefix = "🔒 " if ch.get("is_private") else "# "
        ctk.CTkLabel(header, text=f"{prefix}{ch['name']}", font=FONTS["msg_author"], text_color="#FFFFFF").pack(side="left")

        vis = ch.get("visibility", "public")
        vis_text = "🌐 Public" if vis == "public" else "🔒 Restricted"
        vis_color = COLORS["online_green"] if vis == "public" else COLORS["accent_light"]
        ctk.CTkLabel(header, text=vis_text, font=FONTS["role_badge"], text_color=vis_color, padx=6).pack(side="left", padx=8)

        m_count = ch.get("member_count", 0)
        ctk.CTkLabel(header, text=f"({m_count} members)", font=FONTS["small"], text_color=COLORS["msg_timestamp"]).pack(side="left")

        desc = ch.get("description") or "No description."
        ctk.CTkLabel(info, text=desc[:60] + "..." if len(desc) > 60 else desc, font=FONTS["small"], text_color=COLORS["sidebar_muted"]).pack(anchor="w", pady=(2, 0))

        btn_frame = ctk.CTkFrame(item_frame, fg_color="transparent")
        btn_frame.grid(row=0, column=1, padx=12, pady=12)

        status = ch.get("membership_status", "none")
        if status == "joined":
            ctk.CTkButton(btn_frame, text="✔ Joined", width=120, height=32, corner_radius=6,
                          fg_color="transparent", border_width=1, border_color=COLORS["divider"],
                          text_color=COLORS["sidebar_muted"], state="disabled").pack()
        elif status == "pending":
            ctk.CTkButton(btn_frame, text="⏳ Pending...", width=120, height=32, corner_radius=6,
                          fg_color="transparent", border_width=1, border_color=COLORS["accent"],
                          text_color=COLORS["accent_light"], state="disabled").pack()
        elif status == "rejected":
            ctk.CTkButton(btn_frame, text="🚫 Denied", width=120, height=32, corner_radius=6,
                          fg_color="transparent", border_width=1, border_color=COLORS["dnd_red"],
                          text_color=COLORS["dnd_red"], state="disabled").pack()
        else:
            btn_text = "Join" if vis == "public" else "Request Join"
            btn_color = COLORS["online_green"] if vis == "public" else COLORS["accent"]
            ctk.CTkButton(btn_frame, text=btn_text, width=120, height=32, corner_radius=6,
                          fg_color=btn_color, hover_color=COLORS["accent_hover"], text_color="#FFF",
                          command=lambda cid=ch["id"]: self._join_channel(cid)).pack()

    def _join_channel(self, channel_id: int):
        self._app._ws_thread.send({"action": "join_channel", "channel_id": channel_id})
        self.after(400, self.refresh_list)


# ---------------------------------------------------------------------------
# Admin Panel Dashboard
# ---------------------------------------------------------------------------

class AdminPanelWindow(ctk.CTkToplevel):
    def __init__(self, master):
        super().__init__(master)
        self.title("Admin Panel — Vortex Chat")
        self.geometry("860x640")
        self.configure(fg_color=COLORS["main_bg"])
        self.grab_set()
        self._app = master
        self._selected_channel_id: Optional[int] = None
        self._org_channels: List[dict] = []
        self.after(100, self._center)
        self._build_ui()
        self.refresh_requests()

    def _center(self):
        self.update_idletasks()
        w, h = self.winfo_width(), self.winfo_height()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")

    def _build_ui(self):
        title_frame = ctk.CTkFrame(self, fg_color=COLORS["header_bg"], height=50, corner_radius=0)
        title_frame.pack(fill="x")
        title_frame.pack_propagate(False)
        ctk.CTkLabel(title_frame, text="Vortex Admin Panel", font=FONTS["channel_hd"], text_color="#FFFFFF").pack(side="left", padx=20)

        self._tabs = ctk.CTkTabview(
            self, fg_color="transparent", segmented_button_selected_color=COLORS["accent"],
            segmented_button_selected_hover_color=COLORS["accent_hover"],
            segmented_button_unselected_color=COLORS["sidebar_bg"],
            text_color="#FFFFFF"
        )
        self._tabs.pack(fill="both", expand=True, padx=15, pady=10)

        self._tab_reqs = self._tabs.add("Pending Requests")
        self._tab_members = self._tabs.add("Channel Members")

        is_lead = self._app._user and self._app._user.get("role") == "lead_admin"
        if is_lead:
            self._tab_create = self._tabs.add("Create Channel")
            self._build_create_tab()
            self._tab_org = self._tabs.add("🏢 Organization")
            self._build_org_tab()

        self._build_requests_tab()
        self._build_members_tab()

    # --- Tab 1: Pending Requests ---

    def _build_requests_tab(self):
        self._tab_reqs.grid_columnconfigure(0, weight=1)
        self._tab_reqs.grid_rowconfigure(1, weight=1)

        hdr = ctk.CTkFrame(self._tab_reqs, fg_color="transparent")
        hdr.grid(row=0, column=0, sticky="ew", pady=(5, 10))
        ctk.CTkLabel(hdr, text="Approve or reject join and access requests",
                     font=FONTS["sidebar_hd"], text_color=COLORS["sidebar_muted"]).pack(side="left")
        ctk.CTkButton(hdr, text="Refresh", width=80, height=28,
                      command=self.refresh_requests, fg_color=COLORS["sidebar_active"]).pack(side="right")

        self._req_scroll = ctk.CTkScrollableFrame(self._tab_reqs, fg_color=COLORS["sidebar_bg"],
                                                   scrollbar_button_color=COLORS["sidebar_active"])
        self._req_scroll.grid(row=1, column=0, sticky="nsew")
        self._req_scroll.grid_columnconfigure(0, weight=1)

    def refresh_requests(self):
        self._app._ws_thread.send({"action": "get_pending_requests"})

    def update_requests(self, requests: List[dict]):
        for w in self._req_scroll.winfo_children():
            w.destroy()

        if not requests:
            ctk.CTkLabel(self._req_scroll, text="No pending requests at this time.",
                         font=FONTS["sidebar"], text_color=COLORS["sidebar_muted"]).pack(pady=40)
            return

        for idx, req in enumerate(requests):
            row_frame = ctk.CTkFrame(self._req_scroll, fg_color=COLORS["main_bg"], corner_radius=6, height=54)
            row_frame.grid(row=idx, column=0, sticky="ew", padx=8, pady=4)
            row_frame.grid_propagate(False)
            row_frame.grid_columnconfigure(0, weight=1)

            info = ctk.CTkFrame(row_frame, fg_color="transparent")
            info.grid(row=0, column=0, sticky="w", padx=12, pady=8)

            user_lbl = f"{req.get('display_name')} (@{req.get('username')})"
            ch_lbl = f"#{req.get('channel_name')}"
            type_lbl = "Access" if req.get("request_type") == "message_access" else "Join Channel"

            ctk.CTkLabel(info, text=f"{user_lbl} requested {type_lbl} in {ch_lbl}",
                         font=FONTS["small"], text_color="#FFFFFF").pack(anchor="w")
            ctk.CTkLabel(info, text=f"Requested: {format_timestamp(req.get('requested_at'))}",
                         font=("Segoe UI", 9), text_color=COLORS["msg_timestamp"]).pack(anchor="w")

            btns = ctk.CTkFrame(row_frame, fg_color="transparent")
            btns.grid(row=0, column=1, padx=12, pady=10)

            ctk.CTkButton(btns, text="Approve ✅", font=("Segoe UI", 10, "bold"), width=80, height=28,
                          fg_color=COLORS["online_green"],
                          command=lambda rid=req["id"]: self._approve_request(rid)).pack(side="left", padx=4)

            ctk.CTkButton(btns, text="Reject ❌", font=("Segoe UI", 10, "bold"), width=80, height=28,
                          fg_color=COLORS["dnd_red"],
                          command=lambda rid=req["id"]: self._reject_request(rid)).pack(side="left", padx=4)

    def _approve_request(self, request_id: int):
        self._app._ws_thread.send({"action": "approve_request", "request_id": request_id})
        self.after(300, self.refresh_requests)

    def _reject_request(self, request_id: int):
        self._app._ws_thread.send({"action": "reject_request", "request_id": request_id})
        self.after(300, self.refresh_requests)

    # --- Tab Pending Admins: Pending Admin Requests ---

    def _build_pending_admins_tab(self):
        self._tab_pending_admins.grid_columnconfigure(0, weight=1)
        self._tab_pending_admins.grid_rowconfigure(1, weight=1)

        hdr = ctk.CTkFrame(self._tab_pending_admins, fg_color="transparent")
        hdr.grid(row=0, column=0, sticky="ew", pady=(5, 10))
        ctk.CTkLabel(hdr, text="Approve or reject admin registration requests",
                     font=FONTS["sidebar_hd"], text_color=COLORS["sidebar_muted"]).pack(side="left")
        ctk.CTkButton(hdr, text="Refresh", width=80, height=28,
                      command=self.refresh_requests, fg_color=COLORS["sidebar_active"]).pack(side="right")

        self._pending_admins_scroll = ctk.CTkScrollableFrame(self._tab_pending_admins, fg_color=COLORS["sidebar_bg"],
                                                             scrollbar_button_color=COLORS["sidebar_active"])
        self._pending_admins_scroll.grid(row=1, column=0, sticky="nsew")
        self._pending_admins_scroll.grid_columnconfigure(0, weight=1)

    def update_pending_admins(self, admins: List[dict]):
        for w in self._pending_admins_scroll.winfo_children():
            w.destroy()

        if not admins:
            ctk.CTkLabel(self._pending_admins_scroll, text="No pending admin requests at this time.",
                         font=FONTS["sidebar"], text_color=COLORS["sidebar_muted"]).pack(pady=40)
            return

        for idx, adm in enumerate(admins):
            row_frame = ctk.CTkFrame(self._pending_admins_scroll, fg_color=COLORS["main_bg"], corner_radius=6, height=72)
            row_frame.grid(row=idx, column=0, sticky="ew", padx=8, pady=4)
            row_frame.grid_propagate(False)
            row_frame.grid_columnconfigure(0, weight=1)

            info = ctk.CTkFrame(row_frame, fg_color="transparent")
            info.grid(row=0, column=0, sticky="w", padx=12, pady=6)

            user_lbl = f"{adm.get('display_name')} (@{adm.get('username')})"
            dept_job = f"Dept: {adm.get('department')} | Job: {adm.get('job_title')}"
            email_lbl = f"Email: {adm.get('email')}"

            ctk.CTkLabel(info, text=user_lbl, font=FONTS["small"], text_color="#FFFFFF").pack(anchor="w")
            ctk.CTkLabel(info, text=dept_job, font=("Segoe UI", 10), text_color=COLORS["sidebar_muted"]).pack(anchor="w")
            ctk.CTkLabel(info, text=email_lbl, font=("Segoe UI", 9), text_color=COLORS["msg_timestamp"]).pack(anchor="w")

            btns = ctk.CTkFrame(row_frame, fg_color="transparent")
            btns.grid(row=0, column=1, padx=12, pady=18)

            ctk.CTkButton(btns, text="Approve ✅", font=("Segoe UI", 10, "bold"), width=80, height=28,
                          fg_color=COLORS["online_green"],
                          command=lambda target=adm: self._approve_pending_admin_prompt(target)).pack(side="left", padx=4)

            ctk.CTkButton(btns, text="Reject ❌", font=("Segoe UI", 10, "bold"), width=80, height=28,
                          fg_color=COLORS["dnd_red"],
                          command=lambda target=adm: self._reject_pending_admin(target)).pack(side="left", padx=4)

    def _approve_pending_admin_prompt(self, admin_info: dict):
        # Open PromoteDialog to select channels
        all_channels = [ch for ch in self._app._channels if not ch.get("is_dm")]
        PromoteDialog(self, user_info=admin_info, channels=all_channels, on_promote=self._approve_pending_admin)

    def _approve_pending_admin(self, target_user_id: int, channel_ids: List[int]):
        self._app._ws_thread.send({
            "action": "approve_admin",
            "target_user_id": target_user_id,
            "channel_ids": channel_ids
        })
        self.after(300, self.refresh_requests)

    def _reject_pending_admin(self, admin_info: dict):
        import tkinter.simpledialog
        reason = tkinter.simpledialog.askstring(
            "Reject Admin Request",
            f"Enter an optional rejection reason for {admin_info['display_name']}:",
            parent=self
        )
        if reason is not None:  # User didn't click Cancel
            self._app._ws_thread.send({
                "action": "reject_admin",
                "target_user_id": admin_info["id"],
                "reason": reason
            })
            self.after(300, self.refresh_requests)

    # --- Tab 2: Channel Members ---

    def _build_members_tab(self):
        self._tab_members.grid_columnconfigure(0, weight=1)
        self._tab_members.grid_rowconfigure(1, weight=1)

        header = ctk.CTkFrame(self._tab_members, fg_color="transparent", height=40)
        header.grid(row=0, column=0, sticky="ew", pady=(5, 10))

        ctk.CTkLabel(header, text="Select Channel:", font=FONTS["small"],
                     text_color=COLORS["sidebar_muted"]).pack(side="left", padx=(0, 8))

        is_lead = self._app._user and self._app._user.get("role") == "lead_admin"
        ch_list = [ch for ch in self._app._channels
                   if is_lead or ch.get("user_role") == "admin"]

        self._ch_map = {c["name"]: c["id"] for c in ch_list}
        ch_names = list(self._ch_map.keys())

        if ch_names:
            self._select_ch_menu = ctk.CTkOptionMenu(
                header, values=ch_names, width=160, height=28, fg_color=COLORS["sidebar_bg"],
                button_color=COLORS["sidebar_active"], dropdown_fg_color=COLORS["sidebar_bg"],
                text_color="#FFFFFF", dropdown_text_color="#FFFFFF",
                command=self._on_channel_selected
            )
            self._select_ch_menu.pack(side="left")
            self._selected_channel_id = self._ch_map[ch_names[0]]
        else:
            ctk.CTkLabel(header, text="No channels managed", font=FONTS["small"],
                         text_color=COLORS["dnd_red"]).pack(side="left")

        ctk.CTkButton(header, text="Refresh", width=80, height=28,
                      command=self.refresh_members, fg_color=COLORS["sidebar_active"]).pack(side="right")

        self._mem_scroll = ctk.CTkScrollableFrame(self._tab_members, fg_color=COLORS["sidebar_bg"],
                                                   scrollbar_button_color=COLORS["sidebar_active"])
        self._mem_scroll.grid(row=1, column=0, sticky="nsew")
        self._mem_scroll.grid_columnconfigure(0, weight=1)

        self.refresh_members()

    def _on_channel_selected(self, name: str):
        self._selected_channel_id = self._ch_map.get(name)
        self.refresh_members()

    def refresh_members(self):
        if self._selected_channel_id:
            self._app._ws_thread.send({"action": "get_channel_members_admin", "channel_id": self._selected_channel_id})

    def update_members(self, members: List[dict]):
        for w in self._mem_scroll.winfo_children():
            w.destroy()

        if not members:
            ctk.CTkLabel(self._mem_scroll, text="No members in this channel.",
                         font=FONTS["sidebar"], text_color=COLORS["sidebar_muted"]).pack(pady=40)
            return

        for idx, mem in enumerate(members):
            row_frame = ctk.CTkFrame(self._mem_scroll, fg_color=COLORS["main_bg"], corner_radius=6, height=54)
            row_frame.grid(row=idx, column=0, sticky="ew", padx=8, pady=4)
            row_frame.grid_propagate(False)
            row_frame.grid_columnconfigure(0, weight=1)

            info = ctk.CTkFrame(row_frame, fg_color="transparent")
            info.grid(row=0, column=0, sticky="w", padx=12, pady=6)

            color = mem.get("avatar_color", "#7C5CBF")
            av = ctk.CTkFrame(info, width=28, height=28, corner_radius=14, fg_color=color)
            av.pack(side="left", padx=(0, 8))
            ctk.CTkLabel(av, text=(mem.get("display_name") or "U")[:1].upper(),
                         font=("Segoe UI", 9, "bold"), text_color="#FFFFFF").place(relx=0.5, rely=0.5, anchor="center")

            ctk.CTkLabel(info, text=mem.get("display_name"), font=FONTS["small"], text_color="#FFFFFF").pack(side="left")

            r = mem.get("channel_role", "member")
            r_color = "#E01E5A" if r == "admin" else COLORS["sidebar_muted"]
            ctk.CTkLabel(info, text=r.upper(), font=FONTS["role_badge"], text_color=r_color, padx=6).pack(side="left", padx=8)

            s = mem.get("channel_status", "approved")
            s_color = COLORS["online_green"] if s == "approved" else (COLORS["away_yellow"] if s == "pending" else COLORS["dnd_red"])
            ctk.CTkLabel(info, text=s.upper(), font=FONTS["role_badge"], text_color=s_color, padx=6).pack(side="left")

            btns = ctk.CTkFrame(row_frame, fg_color="transparent")
            btns.grid(row=0, column=1, padx=12, pady=10)

            target_role = "member" if r == "admin" else "admin"
            ctk.CTkButton(btns, text="Demote ⬇" if r == "admin" else "Promote ⬆",
                          font=("Segoe UI", 10), width=80, height=28, fg_color=COLORS["sidebar_active"],
                          command=lambda uid=mem["id"], role=target_role: self._update_member(uid, role=role)).pack(side="left", padx=4)

            next_status = "approved" if s != "approved" else "rejected"
            ctk.CTkButton(btns, text="Approve" if s != "approved" else "Ban 🚫",
                          font=("Segoe UI", 10), width=70, height=28,
                          fg_color=COLORS["online_green"] if s != "approved" else COLORS["dnd_red"],
                          command=lambda uid=mem["id"], st=next_status: self._update_member(uid, status=st)).pack(side="left", padx=4)

            ctk.CTkButton(btns, text="Remove ❌", font=("Segoe UI", 10), width=70, height=28,
                          fg_color=COLORS["divider"],
                          command=lambda uid=mem["id"]: self._update_member(uid, member_action="remove")).pack(side="left", padx=4)

    def _update_member(self, target_user_id: int, role=None, status=None, member_action="update"):
        if self._selected_channel_id:
            payload = {
                "action": "update_channel_member",
                "channel_id": self._selected_channel_id,
                "target_user_id": target_user_id,
                "member_action": member_action
            }
            if role:
                payload["role"] = role
            if status:
                payload["status"] = status
            self._app._ws_thread.send(payload)
            self.after(300, self.refresh_members)

    # --- Tab 3: Create Channel ---

    def _build_create_tab(self):
        form = ctk.CTkFrame(self._tab_create, fg_color="transparent")
        form.pack(padx=60, fill="both", expand=True, pady=20)

        ctk.CTkLabel(form, text="Create a New Channel", font=FONTS["channel_hd"],
                     text_color="#FFFFFF").pack(anchor="w", pady=(0, 15))

        ctk.CTkLabel(form, text="Channel Name", font=FONTS["small"], text_color=COLORS["sidebar_muted"]).pack(anchor="w", pady=(5, 2))
        self._cname_var = tk.StringVar()
        ctk.CTkEntry(form, textvariable=self._cname_var, placeholder_text="e.g. support-issues",
                     fg_color=COLORS["input_bg"], border_color=COLORS["input_border"],
                     text_color=COLORS["msg_text"], font=FONTS["input"], height=36).pack(fill="x", pady=4)

        ctk.CTkLabel(form, text="Description", font=FONTS["small"], text_color=COLORS["sidebar_muted"]).pack(anchor="w", pady=(5, 2))
        self._cdesc_var = tk.StringVar()
        ctk.CTkEntry(form, textvariable=self._cdesc_var, placeholder_text="What is this channel about?",
                     fg_color=COLORS["input_bg"], border_color=COLORS["input_border"],
                     text_color=COLORS["msg_text"], font=FONTS["input"], height=36).pack(fill="x", pady=4)

        ctk.CTkLabel(form, text="Visibility Level", font=FONTS["small"], text_color=COLORS["sidebar_muted"]).pack(anchor="w", pady=(5, 2))
        self._cvis_menu = ctk.CTkOptionMenu(
            form, values=["public", "restricted"], height=32, fg_color=COLORS["sidebar_bg"],
            button_color=COLORS["sidebar_active"], dropdown_fg_color=COLORS["sidebar_bg"]
        )
        self._cvis_menu.pack(anchor="w", pady=4)

        ctk.CTkLabel(form, text="Assign Initial Channel Admin (optional)", font=FONTS["small"],
                     text_color=COLORS["sidebar_muted"]).pack(anchor="w", pady=(5, 2))
        self._cadmin_menu = ctk.CTkOptionMenu(
            form, values=["None / No assignment"], height=32, fg_color=COLORS["sidebar_bg"],
            button_color=COLORS["sidebar_active"], dropdown_fg_color=COLORS["sidebar_bg"]
        )
        self._cadmin_menu.pack(anchor="w", pady=4)

        self._app._ws_thread.send({"action": "get_users"})

        self._err_var = tk.StringVar()
        ctk.CTkLabel(form, textvariable=self._err_var, font=FONTS["small"], text_color=COLORS["dnd_red"]).pack(anchor="w", pady=8)

        ctk.CTkButton(form, text="Create Channel", font=FONTS["button"], fg_color=COLORS["accent"],
                      hover_color=COLORS["accent_hover"], height=42, corner_radius=8,
                      command=self._submit_channel).pack(fill="x", pady=(15, 0))

    def update_users_dropdown(self, users: List[dict]):
        self._users_map = {f"{u['display_name']} (@{u['username']})": u["id"] for u in users}
        vals = ["None / No assignment"] + list(self._users_map.keys())
        if hasattr(self, "_cadmin_menu"):
            self._cadmin_menu.configure(values=vals)
            self._cadmin_menu.set(vals[0])

    def _submit_channel(self):
        name = self._cname_var.get().strip().lower().replace(" ", "-")
        desc = self._cdesc_var.get().strip()
        vis = self._cvis_menu.get()
        admin_select = self._cadmin_menu.get()

        if not name:
            self._err_var.set("Channel name is required.")
            return

        admin_id = None
        if hasattr(self, "_users_map") and admin_select != "None / No assignment":
            admin_id = self._users_map.get(admin_select)

        self._app._ws_thread.send({
            "action": "create_channel",
            "name": name,
            "description": desc,
            "visibility": vis,
            "initial_admin_id": admin_id,
        })
        self.destroy()

    # --- Tab 4: Organization (lead_admin only) ---

    def _build_org_tab(self):
        self._tab_org.grid_columnconfigure(0, weight=1)
        self._tab_org.grid_rowconfigure(1, weight=1)

        # Company code section
        code_section = ctk.CTkFrame(self._tab_org, fg_color=COLORS["sidebar_bg"], corner_radius=10)
        code_section.grid(row=0, column=0, sticky="ew", padx=8, pady=(8, 12))

        ctk.CTkLabel(code_section, text="Company Join Code", font=FONTS["sidebar_hd"],
                     text_color=COLORS["sidebar_muted"]).pack(side="left", padx=16, pady=12)

        company = self._app._company or {}
        self._code_display_var = tk.StringVar(value=company.get("company_code", "—"))
        code_lbl = ctk.CTkLabel(code_section, textvariable=self._code_display_var,
                                 font=("Segoe UI", 26, "bold"), text_color=COLORS["owner_badge"])
        code_lbl.pack(side="left", padx=8)

        def _copy_code():
            self.clipboard_clear()
            self.clipboard_append(self._code_display_var.get())

        ctk.CTkButton(code_section, text="📋 Copy", width=80, height=28, corner_radius=6,
                      fg_color=COLORS["accent"], hover_color=COLORS["accent_hover"],
                      command=_copy_code).pack(side="left", padx=6)

        ctk.CTkButton(code_section, text="🔄 Regenerate", width=110, height=28, corner_radius=6,
                      fg_color=COLORS["dnd_red"], hover_color="#C41A50",
                      command=self._regen_code).pack(side="right", padx=12)

        # User list header
        hdr = ctk.CTkFrame(self._tab_org, fg_color="transparent")
        hdr.grid(row=1, column=0, sticky="new", padx=8, pady=(0, 4))
        ctk.CTkLabel(hdr, text="Company Members", font=FONTS["sidebar_hd"],
                     text_color=COLORS["sidebar_muted"]).pack(side="left")
        ctk.CTkButton(hdr, text="Refresh", width=80, height=28,
                      fg_color=COLORS["sidebar_active"], command=self._refresh_org_users).pack(side="right")

        # User scroll list
        self._org_scroll = ctk.CTkScrollableFrame(self._tab_org, fg_color=COLORS["sidebar_bg"],
                                                   scrollbar_button_color=COLORS["sidebar_active"])
        self._org_scroll.grid(row=2, column=0, sticky="nsew", padx=8, pady=(0, 8))
        self._org_scroll.grid_columnconfigure(0, weight=1)
        self._tab_org.grid_rowconfigure(2, weight=1)

        # Fetch users
        self._refresh_org_users()

    def _refresh_org_users(self):
        self._app._ws_thread.send({"action": "get_org_users"})

    def _regen_code(self):
        confirm = tk.messagebox.askyesno(
            "Regenerate Code",
            "This will invalidate the current company code. "
            "Members who haven't joined yet will need the new code.\n\nProceed?",
            parent=self
        )
        if confirm:
            self._app._ws_thread.send({"action": "regenerate_company_code"})

    def on_code_regenerated(self, new_code: str):
        """Called when the server confirms code regeneration."""
        self._code_display_var.set(new_code)
        # Also update app's cached company info
        if self._app._company:
            self._app._company["company_code"] = new_code
        tk.messagebox.showinfo("Code Updated", f"New company code: {new_code}", parent=self)

    def update_org_users(self, users: List[dict]):
        """Render the company user list in the Organization tab."""
        # Cache company channels for PromoteDialog
        self._org_channels = [ch for ch in self._app._channels if not ch.get("is_dm")]

        for w in self._org_scroll.winfo_children():
            w.destroy()

        if not users:
            ctk.CTkLabel(self._org_scroll, text="No users found.", font=FONTS["sidebar"],
                         text_color=COLORS["sidebar_muted"]).pack(pady=40)
            return

        me = self._app._user or {}
        for idx, u in enumerate(users):
            row_frame = ctk.CTkFrame(self._org_scroll, fg_color=COLORS["main_bg"], corner_radius=6, height=56)
            row_frame.grid(row=idx, column=0, sticky="ew", padx=8, pady=4)
            row_frame.grid_propagate(False)
            row_frame.grid_columnconfigure(0, weight=1)

            info = ctk.CTkFrame(row_frame, fg_color="transparent")
            info.grid(row=0, column=0, sticky="w", padx=12, pady=8)

            # Avatar
            color = u.get("avatar_color", "#7C5CBF")
            av = ctk.CTkFrame(info, width=32, height=32, corner_radius=16, fg_color=color)
            av.pack(side="left", padx=(0, 10))
            av.grid_propagate(False)
            ctk.CTkLabel(av, text=(u.get("display_name") or "?")[:1].upper(),
                         font=("Segoe UI", 11, "bold"), text_color="#FFFFFF").place(relx=0.5, rely=0.5, anchor="center")

            name_col = ctk.CTkFrame(info, fg_color="transparent")
            name_col.pack(side="left")

            name_row = ctk.CTkFrame(name_col, fg_color="transparent")
            name_row.pack(anchor="w")

            ctk.CTkLabel(name_row, text=u.get("display_name", "?"), font=FONTS["msg_author"],
                         text_color="#FFFFFF").pack(side="left")

            # Role badge
            badge_info = _role_badge_info(u.get("role", "member"))
            if badge_info:
                badge_text, badge_color = badge_info
                ctk.CTkLabel(name_row, text=badge_text, font=FONTS["role_badge"],
                             text_color="#FFFFFF", fg_color=badge_color, corner_radius=4,
                             width=46, height=16).pack(side="left", padx=(6, 0))

            # Deactivated badge
            if not u.get("is_active", True):
                ctk.CTkLabel(name_row, text="INACTIVE", font=FONTS["role_badge"],
                             text_color="#FFFFFF", fg_color=COLORS["offline_grey"], corner_radius=4,
                             width=56, height=16).pack(side="left", padx=(6, 0))

            # Username + online dot
            sub_row = ctk.CTkFrame(name_col, fg_color="transparent")
            sub_row.pack(anchor="w")
            ctk.CTkLabel(sub_row, text=f"@{u.get('username', '')}", font=FONTS["small"],
                         text_color=COLORS["sidebar_muted"]).pack(side="left")
            is_online = u.get("is_online", False)
            dot_color = COLORS["online_green"] if is_online else COLORS["offline_grey"]
            ctk.CTkFrame(sub_row, width=7, height=7, corner_radius=4, fg_color=dot_color).pack(side="left", padx=(6, 0))

            # Action buttons (skip for self and other lead_admins)
            is_self = u.get("id") == me.get("id")
            is_lead = u.get("role") == "lead_admin"
            is_inactive = not u.get("is_active", True)

            if not is_self and not is_lead and not is_inactive:
                btns = ctk.CTkFrame(row_frame, fg_color="transparent")
                btns.grid(row=0, column=1, padx=12, pady=10)

                role = u.get("role", "member")
                if role == "channel_admin":
                    ctk.CTkButton(btns, text="Edit Channels", font=("Segoe UI", 10), width=100, height=28,
                                  fg_color=COLORS["admin_badge"], hover_color=COLORS["accent_hover"],
                                  command=lambda u_info=u: self._open_promote_dialog(u_info)).pack(side="left", padx=4)
                    ctk.CTkButton(btns, text="Demote ⬇", font=("Segoe UI", 10), width=80, height=28,
                                  fg_color=COLORS["sidebar_active"],
                                  command=lambda uid=u["id"]: self._demote_user(uid)).pack(side="left", padx=4)
                else:
                    ctk.CTkButton(btns, text="Promote ⬆", font=("Segoe UI", 10), width=90, height=28,
                                  fg_color=COLORS["admin_badge"], hover_color=COLORS["accent_hover"],
                                  command=lambda u_info=u: self._open_promote_dialog(u_info)).pack(side="left", padx=4)

                ctk.CTkButton(btns, text="Remove 🗑", font=("Segoe UI", 10), width=80, height=28,
                              fg_color=COLORS["dnd_red"], hover_color="#C41A50",
                              command=lambda uid=u["id"], uname=u.get("display_name", "?"): self._remove_user(uid, uname)).pack(side="left", padx=4)

    def _open_promote_dialog(self, user_info: dict):
        PromoteDialog(self, user_info, self._org_channels, self._do_promote)

    def _do_promote(self, user_id: int, channel_ids: List[int]):
        self._app._ws_thread.send({
            "action": "promote_to_channel_admin",
            "target_user_id": user_id,
            "channel_ids": channel_ids,
        })
        self.after(400, self._refresh_org_users)

    def _demote_user(self, user_id: int):
        self._app._ws_thread.send({
            "action": "demote_to_member",
            "target_user_id": user_id,
        })
        self.after(400, self._refresh_org_users)

    def _remove_user(self, user_id: int, display_name: str):
        confirm = tk.messagebox.askyesno(
            "Remove User",
            f"Deactivate {display_name}'s account?\n\n"
            "Their messages will be preserved but they will no longer be able to sign in.",
            parent=self
        )
        if confirm:
            self._app._ws_thread.send({
                "action": "remove_from_company",
                "target_user_id": user_id,
            })
            self.after(400, self._refresh_org_users)


# ---------------------------------------------------------------------------
# HTTP File Transfer Helpers & Audio/Emoji Helpers
# ---------------------------------------------------------------------------

import urllib.request
import urllib.parse
import mimetypes
import wave
import numpy as np
import sounddevice as sd
from PIL import Image, ImageTk

def upload_file_http(file_path, user_id, company_id, channel_id):
    filename = os.path.basename(file_path)
    url = "http://localhost:8766/upload"
    
    with open(file_path, "rb") as f:
        file_data = f.read()
        
    mime_type, _ = mimetypes.guess_type(file_path)
    mime_type = mime_type or "application/octet-stream"
        
    req = urllib.request.Request(
        url,
        data=file_data,
        headers={
            "X-User-ID": str(user_id),
            "X-Company-ID": str(company_id),
            "X-Channel-ID": str(channel_id),
            "X-File-Name": filename,
            "Content-Type": mime_type
        },
        method="POST"
    )
    
    with urllib.request.urlopen(req) as response:
        return json.loads(response.read().decode("utf-8"))

def download_file_http(remote_path, user_id):
    url = f"http://localhost:8766/download?path={urllib.parse.quote(remote_path)}&user_id={user_id}"
    req = urllib.request.Request(url)
    with urllib.request.urlopen(req) as response:
        return response.read()

def get_cached_file(remote_path, user_id, on_downloaded=None):
    local_path = os.path.join("client", "cache", remote_path.replace("/", os.sep))
    if os.path.exists(local_path):
        return local_path
        
    def download():
        try:
            os.makedirs(os.path.dirname(local_path), exist_ok=True)
            data = download_file_http(remote_path, user_id)
            with open(local_path, "wb") as f:
                f.write(data)
            if on_downloaded:
                on_downloaded(local_path)
        except Exception as e:
            print(f"Error downloading {remote_path}: {e}")
            
    threading.Thread(target=download, daemon=True).start()
    return None

def extract_waveform_heights(wav_path, num_bars=35):
    try:
        with wave.open(wav_path, 'rb') as wf:
            n_frames = wf.getnframes()
            data = wf.readframes(n_frames)
            audio_data = np.frombuffer(data, dtype=np.int16)
            if len(audio_data) == 0:
                return [10] * num_bars
            
            abs_data = np.abs(audio_data)
            block_size = len(abs_data) // num_bars
            if block_size == 0:
                return [10] * num_bars
                
            heights = []
            for i in range(num_bars):
                block = abs_data[i * block_size : (i + 1) * block_size]
                if len(block) > 0:
                    heights.append(int(np.mean(block)))
                else:
                    heights.append(0)
                    
            max_val = max(heights) if max(heights) > 0 else 1
            heights = [max(2, int((h / max_val) * 22)) for h in heights]
            return heights
    except Exception as e:
        print(f"Error extracting waveform: {e}")
        return [6] * num_bars


class AudioRecorder:
    def __init__(self, sample_rate=44100):
        self.fs = sample_rate
        self.recording = False
        self.audio_data = []
        self.stream = None

    def start_recording(self):
        try:
            self.recording = True
            self.audio_data = []
            
            def callback(indata, frames, time, status):
                if self.recording:
                    self.audio_data.append(indata.copy())
                    
            self.stream = sd.InputStream(samplerate=self.fs, channels=1, callback=callback)
            self.stream.start()
            return True
        except Exception as e:
            print(f"Failed to start recording: {e}")
            self.recording = False
            self.stream = None
            return False

    def stop_recording(self, file_path):
        self.recording = False
        if self.stream:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass
            self.stream = None
            
        if len(self.audio_data) > 0:
            try:
                audio_np = np.concatenate(self.audio_data, axis=0)
                with wave.open(file_path, 'wb') as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(self.fs)
                    audio_int16 = (audio_np * 32767).astype(np.int16)
                    wf.writeframes(audio_int16.tobytes())
                return True
            except Exception as e:
                print(f"Error saving wave file: {e}")
        return False


class AudioPlayer:
    def __init__(self, wav_path, on_progress, on_finished):
        self.wav_path = wav_path
        self.on_progress = on_progress
        self.on_finished = on_finished
        self.playing = False
        self.thread = None
        self.fs = 44100
        self.audio_data = None
        self.play_index = 0
        
    def start(self):
        try:
            with wave.open(self.wav_path, 'rb') as wf:
                self.fs = wf.getframerate()
                n_frames = wf.getnframes()
                data = wf.readframes(n_frames)
                self.audio_data = np.frombuffer(data, dtype=np.int16)
        except Exception as e:
            print(f"Error opening wav: {e}")
            self.on_finished()
            return False
            
        self.playing = True
        self.play_index = 0
        self.thread = threading.Thread(target=self._play_loop, daemon=True)
        self.thread.start()
        return True
        
    def _play_loop(self):
        try:
            chunk_size = int(self.fs * 0.05)
            with sd.OutputStream(samplerate=self.fs, channels=1, dtype='int16') as stream:
                while self.playing and self.play_index < len(self.audio_data):
                    chunk = self.audio_data[self.play_index : self.play_index + chunk_size]
                    if len(chunk) < chunk_size:
                        pad = np.zeros(chunk_size - len(chunk), dtype=np.int16)
                        chunk = np.concatenate([chunk, pad])
                    stream.write(chunk)
                    self.play_index += chunk_size
                    progress = self.play_index / len(self.audio_data)
                    self.on_progress(min(1.0, progress))
        except Exception as e:
            print(f"Error playing audio stream: {e}")
        finally:
            self.playing = False
            self.on_finished()
        
    def stop(self):
        self.playing = False


class LightboxWindow(ctk.CTkToplevel):
    def __init__(self, master, image_path):
        super().__init__(master)
        self.title("Image Lightbox")
        self.state("zoomed")
        self.configure(fg_color="#000000")
        self.attributes("-topmost", True)
        
        self.bind("<Escape>", lambda e: self.destroy())
        self.bind("<Button-1>", lambda e: self.destroy())
        
        try:
            self.pil_img = Image.open(image_path)
            self.update_idletasks()
            self.after(100, self._render_image)
        except Exception as e:
            print(f"Error loading image in lightbox: {e}")
            self.destroy()

    def _render_image(self):
        w = self.winfo_width()
        h = self.winfo_height()
        if w < 10 or h < 10:
            w, h = 800, 600
            
        img_w, img_h = self.pil_img.size
        ratio = min(w / img_w, h / img_h, 1.0)
        new_w = int(img_w * ratio)
        new_h = int(img_h * ratio)
        
        resized = self.pil_img.resize((new_w, new_h), Image.Resampling.LANCZOS)
        self.tk_img = ImageTk.PhotoImage(resized)
        
        lbl = ctk.CTkLabel(self, image=self.tk_img, text="")
        lbl.place(relx=0.5, rely=0.5, anchor="center")
        
        instr = ctk.CTkLabel(self, text="Click anywhere or press Esc to close", font=("Segoe UI", 12), text_color="#888888")
        instr.pack(side="bottom", pady=10)


class EmojiPickerWindow(ctk.CTkToplevel):
    def __init__(self, master, on_select):
        super().__init__(master)
        self.on_select = on_select
        self.title("Emoji Picker")
        self.geometry("380x450")
        self.minsize(380, 450)
        self.resizable(False, False)
        self.configure(fg_color=COLORS["sidebar_bg"])
        self.attributes("-topmost", True)
        
        self._center()
        self._build_ui()

    def _center(self):
        self.update_idletasks()
        w = 380
        h = 450
        px = self.master.winfo_pointerx()
        py = self.master.winfo_pointery()
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        x = min(sw - w - 20, max(10, px - w // 2))
        y = min(sh - h - 50, max(10, py - h - 10))
        self.geometry(f"{w}x{h}+{x}+{y}")

    def _build_ui(self):
        search_frame = ctk.CTkFrame(self, fg_color="transparent")
        search_frame.pack(fill="x", padx=10, pady=(10, 5))
        
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", self._on_search)
        
        self.search_entry = ctk.CTkEntry(
            search_frame, textvariable=self.search_var, placeholder_text="Search emojis...",
            fg_color=COLORS["input_bg"], border_color=COLORS["input_border"],
            text_color=COLORS["msg_text"], font=FONTS["small"]
        )
        self.search_entry.pack(fill="x", expand=True)
        self.search_entry.focus_set()
        
        cat_frame = ctk.CTkScrollableFrame(self, height=40, fg_color="transparent", orientation="horizontal")
        cat_frame.pack(fill="x", padx=10, pady=2)
        
        self.categories = [
            ("Smileys & Emotion", "😀"),
            ("People & Body", "👋"),
            ("Animals & Nature", "🐱"),
            ("Food & Drink", "🍎"),
            ("Activities", "⚽"),
            ("Travel & Places", "🚗"),
            ("Objects", "💡"),
            ("Symbols", "🔣"),
            ("Flags", "🏁"),
            ("Other", "❓")
        ]
        
        self.current_category = "Smileys & Emotion"
        self.category_buttons = {}
        
        for name, symbol in self.categories:
            btn = ctk.CTkButton(
                cat_frame, text=symbol, width=32, height=32, corner_radius=16,
                fg_color=COLORS["sidebar_active"] if name == self.current_category else "transparent",
                hover_color=COLORS["sidebar_hover"], text_color=COLORS["msg_text"],
                command=lambda n=name: self._set_category(n)
            )
            btn.pack(side="left", padx=2)
            self.category_buttons[name] = btn

        self.emoji_scroll = ctk.CTkScrollableFrame(self, fg_color=COLORS["main_bg"])
        self.emoji_scroll.pack(fill="both", expand=True, padx=10, pady=(5, 10))
        
        self.emoji_data = self._get_emoji_data()
        self._display_emojis()

    def _get_emoji_data(self):
        import emoji
        data = {c[0]: [] for c in self.categories}
        
        for em, info in emoji.EMOJI_DATA.items():
            if info.get('status') != 2:
                continue
            name = info.get('en', '').lower().strip(':')
            if 'tone' in name:
                continue
            
            if 'flag' in name:
                cat = "Flags"
            elif any(k in name for k in ['face', 'smile', 'grin', 'laugh', 'cry', 'sad', 'angry', 'neutral', 'expression', 'wink', 'heart', 'kiss', 'devil', 'ghost', 'skull', 'alien', 'monster', 'clown', 'poop']):
                cat = "Smileys & Emotion"
            elif any(k in name for k in ['man', 'woman', 'boy', 'girl', 'person', 'people', 'hand', 'finger', 'thumb', 'foot', 'leg', 'ear', 'nose', 'eye', 'mouth', 'tongue', 'brain', 'hair', 'baby', 'child', 'adult', 'elder', 'cop', 'guard', 'ninja', 'angel', 'santa', 'elf', 'fairy', 'super', 'hero', 'villain', 'zombie', 'vampire', 'mermaid']):
                cat = "People & Body"
            elif any(k in name for k in ['cat', 'dog', 'bear', 'wolf', 'fox', 'lion', 'tiger', 'leopard', 'horse', 'zebra', 'deer', 'cow', 'pig', 'sheep', 'goat', 'camel', 'giraffe', 'elephant', 'mouse', 'rat', 'rabbit', 'squirrel', 'hedgehog', 'bat', 'koala', 'panda', 'kangaroo', 'badger', 'otter', 'sloth', 'monkey', 'chicken', 'rooster', 'bird', 'penguin', 'eagle', 'duck', 'swan', 'owl', 'flamingo', 'peacock', 'parrot', 'frog', 'crocodile', 'turtle', 'lizard', 'snake', 'dragon', 'dinosaur', 'whale', 'dolphin', 'fish', 'shark', 'octopus', 'crab', 'lobster', 'shrimp', 'squid', 'snail', 'butterfly', 'bug', 'ant', 'bee', 'ladybug', 'spider', 'flower', 'blossom', 'rose', 'hibiscus', 'sunflower', 'cherry', 'seedling', 'tree', 'palm', 'cactus', 'herb', 'clover', 'maple', 'leaf', 'grape', 'melon', 'banana', 'pineapple', 'mango', 'peach', 'cherry', 'strawberry', 'blueberry', 'kiwi', 'tomato', 'coconut', 'avocado', 'eggplant', 'potato', 'carrot', 'corn', 'hot_pepper', 'bell_pepper', 'cucumber', 'mushroom', 'peanut', 'chestnut']):
                cat = "Animals & Nature"
            elif any(k in name for k in ['bread', 'croissant', 'baguette', 'pretzel', 'bagel', 'pancake', 'waffle', 'cheese', 'meat', 'chicken', 'bacon', 'hamburger', 'fries', 'pizza', 'hotdog', 'sandwich', 'taco', 'burrito', 'egg', 'cooking', 'pot', 'bowl', 'sushi', 'bento', 'dumpling', 'fortune', 'crab', 'lobster', 'shrimp', 'squid', 'ice_cream', 'cookie', 'cake', 'cupcake', 'pie', 'chocolate', 'candy', 'lollipop', 'custard', 'honey', 'milk', 'coffee', 'tea', 'sake', 'wine', 'cocktail', 'beer', 'whiskey', 'soda', 'juice', 'coconut', 'avocado', 'pear', 'peach', 'lemon', 'orange', 'apple']):
                cat = "Food & Drink"
            elif any(k in name for k in ['sport', 'game', 'ball', 'soccer', 'basketball', 'football', 'baseball', 'tennis', 'volleyball', 'rugby', 'cricket', 'golf', 'badminton', 'table_tennis', 'hockey', 'boxing', 'martial', 'gymnastic', 'wrestling', 'fencing', 'goal', 'skate', 'ski', 'sled', 'curling', 'trophy', 'medal', 'award', 'ticket', 'circus', 'performing', 'theater', 'art', 'palette', 'yarn', 'chess', 'dart', 'bowling', 'video_game', 'joystick', 'slot', 'die', 'puzzle']):
                cat = "Activities"
            elif any(k in name for k in ['car', 'truck', 'bus', 'train', 'tram', 'railway', 'metro', 'subway', 'airplane', 'flight', 'helicopter', 'space', 'rocket', 'satellite', 'ship', 'boat', 'anchor', 'bicycle', 'motorcycle', 'scooter', 'station', 'map', 'globe', 'compass', 'mountain', 'volcano', 'mount', 'fuji', 'hill', 'park', 'desert', 'island', 'beach', 'building', 'house', 'office', 'post_office', 'hospital', 'bank', 'hotel', 'school', 'church', 'mosque', 'synagogue', 'temple', 'shrine', 'tower', 'statue', 'fountain', 'tent', 'highway', 'track', 'bridge', 'castle', 'stadium', 'tent']):
                cat = "Travel & Places"
            elif any(k in name for k in ['book', 'notebook', 'paper', 'document', 'envelope', 'mail', 'letter', 'pencil', 'pen', 'ruler', 'clip', 'card', 'box', 'package', 'gift', 'balloon', 'party', 'ribbon', 'confetti', 'doll', 'balloon', 'firework', 'sparkler', 'lantern', 'red_envelope', 'computer', 'laptop', 'desktop', 'keyboard', 'mouse', 'printer', 'phone', 'telephone', 'mobile', 'pager', 'fax', 'tv', 'television', 'radio', 'microphone', 'headphone', 'speaker', 'battery', 'plug', 'bulb', 'flashlight', 'camera', 'video', 'cassette', 'dvd', 'microscope', 'telescope', 'satellite', 'hourglass', 'watch', 'clock', 'alarm', 'thermometer', 'key', 'lock', 'hammer', 'wrench', 'screwdriver', 'nut', 'bolt', 'saw', 'axe', 'pick', 'shovel', 'shield', 'sword', 'gun', 'pistol', 'bomb', 'fire', 'extinguisher', 'trash', 'bucket', 'soap', 'sponge', 'mirror', 'window', 'bed', 'chair', 'toilet', 'shower', 'bathtub', 'coffin', 'funeral', 'gravestone', 'urn']):
                cat = "Objects"
            elif any(k in name for k in ['arrow', 'mark', 'symbol', 'button', 'circle', 'square', 'triangle', 'diamond', 'cross', 'check', 'heavy', 'warning', 'no_entry', 'prohibited', 'under_18', 'radioactive', 'biohazard', 'recycling', 'trident', 'fleur', 'sparkle', 'star', 'sun', 'moon', 'cloud', 'rain', 'snow', 'wind', 'wave', 'water', 'droplet', 'zap', 'lightning', 'zodiac', 'aries', 'taurus', 'gemini', 'cancer', 'leo', 'virgo', 'libra', 'scorpio', 'sagittarius', 'capricorn', 'aquarius', 'pisces', 'ophiuchus', 'shuffle', 'repeat', 'play', 'pause', 'stop', 'record', 'fast', 'next', 'previous', 'up', 'down', 'left', 'right', 'back', 'end', 'on_indicator', 'top', 'soon', 'clear', 'free', 'new', 'free', 'cool', 'ok', 'up_button', 'cool_button', 'ok_button', 'ab_button', 'cl_button', 'sos', 'id', 'vs', 'hebrew', 'latin', 'japanese', 'chinese', 'korean', 'abcd', '1234', 'symbols', 'gemini']):
                cat = "Symbols"
            else:
                cat = "Other"
                
            data[cat].append((em, name))
        return data

    def _set_category(self, cat_name):
        self.current_category = cat_name
        for name, btn in self.category_buttons.items():
            btn.configure(fg_color=COLORS["sidebar_active"] if name == cat_name else "transparent")
        self._display_emojis()

    def _display_emojis(self):
        for child in self.emoji_scroll.winfo_children():
            child.destroy()
            
        search_query = self.search_var.get().lower().strip()
        emojis_to_show = []
        
        if search_query:
            for cat, list_e in self.emoji_data.items():
                for em, name in list_e:
                    if search_query in name:
                        emojis_to_show.append(em)
        else:
            emojis_to_show = [em for em, name in self.emoji_data.get(self.current_category, [])]

        cols = 7
        row = 0
        col = 0
        for c in range(cols):
            self.emoji_scroll.grid_columnconfigure(c, weight=1)
            
        for emoji_char in emojis_to_show[:300]:
            btn = tk.Button(
                self.emoji_scroll, text=emoji_char, font=("Segoe UI Emoji", 20),
                bg=COLORS["main_bg"], fg="#FFFFFF", relief="flat", bd=0,
                activebackground=COLORS["sidebar_hover"], activeforeground="#FFFFFF",
                command=lambda e=emoji_char: self._select_emoji(e)
            )
            btn.grid(row=row, column=col, padx=2, pady=2, sticky="nsew")
            col += 1
            if col >= cols:
                col = 0
                row += 1

    def _on_search(self, *args):
        self._display_emojis()

    def _select_emoji(self, emoji_char):
        self.on_select(emoji_char)
        self.destroy()


def get_static_map(message_id, lat, lon):
    """Downloads tiles around (lat, lon) from OpenStreetMap, stitches, crops,
    draws a red pin, and returns the path to a 300x200 image.
    Uses local cache at database/map_tiles/ to avoid re-downloads.
    """
    import math
    from PIL import Image, ImageDraw
    import urllib.request
    
    zoom = 15
    lat_rad = math.radians(lat)
    n = 2.0 ** zoom
    xtile_frac = (lon + 180.0) / 360.0 * n
    ytile_frac = (1.0 - math.log(math.tan(lat_rad) + (1.0 / math.cos(lat_rad))) / math.pi) / 2.0 * n
    
    x_center = int(xtile_frac)
    y_center = int(ytile_frac)
    
    maps_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "uploads", "maps")
    os.makedirs(maps_dir, exist_ok=True)
    out_path = os.path.join(maps_dir, f"{message_id}_{lat:.6f}_{lon:.6f}.png")
    if os.path.exists(out_path):
        return out_path
        
    cache_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "database", "map_tiles", str(zoom))
    os.makedirs(cache_dir, exist_ok=True)
    
    stitched = Image.new("RGBA", (768, 768), (220, 220, 220, 255))
    
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            x = x_center + dx
            y = y_center + dy
            
            tile_sub_dir = os.path.join(cache_dir, str(x))
            os.makedirs(tile_sub_dir, exist_ok=True)
            tile_path = os.path.join(tile_sub_dir, f"{y}.png")
            
            tile_img = None
            if os.path.exists(tile_path):
                try:
                    tile_img = Image.open(tile_path).convert("RGBA")
                except Exception:
                    pass
                    
            if tile_img is None:
                url = f"https://tile.openstreetmap.org/{zoom}/{x}/{y}.png"
                try:
                    req = urllib.request.Request(url, headers={"User-Agent": "VortexChatApp/1.0"})
                    with urllib.request.urlopen(req, timeout=3) as res:
                        tile_data = res.read()
                    with open(tile_path, "wb") as f:
                        f.write(tile_data)
                    tile_img = Image.open(tile_path).convert("RGBA")
                except Exception as ex:
                    print(f"Failed to fetch tile {zoom}/{x}/{y}: {ex}")
                    tile_img = Image.new("RGBA", (256, 256), (235, 235, 235, 255))
                    draw = ImageDraw.Draw(tile_img)
                    draw.rectangle([(0,0), (255,255)], outline=(200,200,200), width=1)
                    
            stitched.paste(tile_img, ((dx + 1) * 256, (dy + 1) * 256))
            
    center_px = 256 + int((xtile_frac - x_center) * 256)
    center_py = 256 + int((ytile_frac - y_center) * 256)
    
    left = center_px - 150
    top = center_py - 100
    right = center_px + 150
    bottom = center_py + 100
    
    cropped = stitched.crop((left, top, right, bottom))
    
    draw = ImageDraw.Draw(cropped)
    draw.ellipse([(150 - 8, 100 - 8), (150 + 8, 100 + 8)], fill="white")
    draw.ellipse([(150 - 6, 100 - 6), (150 + 6, 100 + 6)], fill="#E01E5A")
    draw.ellipse([(150 - 2, 100 - 2), (150 + 2, 100 + 2)], fill="black")
    
    try:
        cropped.save(out_path, "PNG")
    except Exception as ex:
        print(f"Failed to save cropped map: {ex}")
        
    return out_path


class LocationConfirmationDialog(ctk.CTkToplevel):
    """Dialog for confirming and manually editing location coordinates."""
    
    def __init__(self, parent, default_lat, default_lon, on_confirm):
        super().__init__(parent)
        self.title("Confirm Location Share")
        self.geometry("380x260")
        self.resizable(False, False)
        self.configure(fg_color=COLORS["main_bg"])
        
        self.transient(parent)
        self.grab_set()
        
        self.on_confirm = on_confirm
        
        title_lbl = ctk.CTkLabel(
            self, text="📍 Confirm Coordinates", 
            font=("Segoe UI", 16, "bold"), text_color=COLORS["accent_light"]
        )
        title_lbl.pack(pady=(15, 10))
        
        info_lbl = ctk.CTkLabel(
            self, text="Please confirm the coordinates you wish to share.\nYou can manually override them if they are incorrect.",
            font=FONTS["small"], text_color=COLORS["msg_muted"], justify="center"
        )
        info_lbl.pack(pady=(0, 15))
        
        form_frame = ctk.CTkFrame(self, fg_color="transparent")
        form_frame.pack(padx=20, fill="x")
        
        lat_lbl = ctk.CTkLabel(form_frame, text="Latitude:", font=FONTS["small"], text_color=COLORS["msg_text"])
        lat_lbl.grid(row=0, column=0, padx=(0, 10), pady=5, sticky="w")
        self.lat_var = tk.StringVar(value=f"{default_lat:.6f}")
        self.lat_entry = ctk.CTkEntry(
            form_frame, textvariable=self.lat_var, width=180,
            fg_color=COLORS["input_bg"], text_color=COLORS["msg_text"],
            border_color=COLORS["input_border"]
        )
        self.lat_entry.grid(row=0, column=1, pady=5, sticky="e")
        
        lon_lbl = ctk.CTkLabel(form_frame, text="Longitude:", font=FONTS["small"], text_color=COLORS["msg_text"])
        lon_lbl.grid(row=1, column=0, padx=(0, 10), pady=5, sticky="w")
        self.lon_var = tk.StringVar(value=f"{default_lon:.6f}")
        self.lon_entry = ctk.CTkEntry(
            form_frame, textvariable=self.lon_var, width=180,
            fg_color=COLORS["input_bg"], text_color=COLORS["msg_text"],
            border_color=COLORS["input_border"]
        )
        self.lon_entry.grid(row=1, column=1, pady=5, sticky="e")
        
        btn_frame = ctk.CTkFrame(self, fg_color="transparent")
        btn_frame.pack(pady=15, fill="x", padx=20)
        
        cancel_btn = ctk.CTkButton(
            btn_frame, text="Cancel", width=100,
            fg_color="transparent", text_color=COLORS["msg_text"],
            hover_color=COLORS["sidebar_hover"], border_width=1, border_color=COLORS["input_border"],
            command=self.destroy
        )
        cancel_btn.pack(side="left", padx=(10, 0))
        
        confirm_btn = ctk.CTkButton(
            btn_frame, text="Share Location", width=140,
            fg_color=COLORS["accent"], text_color="#FFFFFF",
            hover_color=COLORS["accent_hover"],
            command=self._on_submit
        )
        confirm_btn.pack(side="right", padx=(0, 10))
        
        self.bind("<Return>", lambda e: self._on_submit())
        self.bind("<Escape>", lambda e: self.destroy())
        self.lat_entry.focus()
        
    def _on_submit(self):
        try:
            lat = float(self.lat_var.get().strip())
            lon = float(self.lon_var.get().strip())
            if not (-90.0 <= lat <= 90.0) or not (-180.0 <= lon <= 180.0):
                raise ValueError("Latitude/longitude out of range.")
        except ValueError as ex:
            tk.messagebox.showerror("Invalid Value", f"Coordinates must be valid numbers:\n{ex}", parent=self)
            return
            
        self.on_confirm(lat, lon)
        self.destroy()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    app = ChatApp()
    app.mainloop()


if __name__ == "__main__":
    main()
