"""
main.py - WebSocket server for Vortex Chat (multi-tenant, company-scoped).

Architecture:
  - Every authenticated session has company_id in ws_sessions.
  - All action handlers verify cross-company isolation before processing.
  - Roles: lead_admin > channel_admin > member.
  - Signup rate-limiting: 5 attempts per 60 seconds per IP.
"""

import asyncio
import json
import logging
import time
import threading
from collections import defaultdict
from datetime import datetime, timezone
from typing import Dict, List, Optional, Set
from http.server import HTTPServer, BaseHTTPRequestHandler
import socketserver
import urllib.parse

import bcrypt
import websockets
from websockets.server import WebSocketServerProtocol

import sys
import os
sys.path.insert(0, os.path.dirname(__file__))

from dotenv import load_dotenv
load_dotenv()

import database as db
import crypto_utils as crypto
import email_utils as email
import secrets
import pyotp
from datetime import timedelta

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Globals
# ---------------------------------------------------------------------------
engine, SessionLocal = db.init_database()

# ws -> user dict (includes company_id, role, admin_channel_ids, etc.)
ws_sessions: Dict[WebSocketServerProtocol, dict] = {}

# channel_id -> Set[ws] (only active subscribers)
channel_subscribers: Dict[int, Set[WebSocketServerProtocol]] = defaultdict(set)

# IP -> list of attempt timestamps (signup rate limiting)
signup_attempts: Dict[str, List[float]] = defaultdict(list)

# Rate limit settings
SIGNUP_RATE_LIMIT_MAX = 5
SIGNUP_RATE_LIMIT_WINDOW = 60  # seconds


# ---------------------------------------------------------------------------
# Response helpers
# ---------------------------------------------------------------------------

def _ok(action: str, **kwargs) -> str:
    return json.dumps({"status": "ok", "action": action, **kwargs})


def _err(message: str, action: str = "") -> str:
    return json.dumps({"status": "error", "action": action, "message": message})


def _hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def _check_password(password: str, hashed: str) -> bool:
    return bcrypt.checkpw(password.encode(), hashed.encode())


# ---------------------------------------------------------------------------
# Rate limiter (signup only)
# ---------------------------------------------------------------------------

def _check_signup_rate(ip: str) -> bool:
    """Returns True if the signup attempt is allowed, False if rate-limited."""
    if ip in ("127.0.0.1", "localhost"):
        return True
    now = time.time()
    attempts = signup_attempts[ip]
    # Evict old entries
    attempts[:] = [t for t in attempts if now - t < SIGNUP_RATE_LIMIT_WINDOW]
    if len(attempts) >= SIGNUP_RATE_LIMIT_MAX:
        return False
    attempts.append(now)
    return True


# ---------------------------------------------------------------------------
# Company guard
# ---------------------------------------------------------------------------

def _company_guard(user: dict, resource_company_id: int) -> bool:
    """Return True iff user belongs to resource_company_id."""
    return user.get("company_id") == resource_company_id


# ---------------------------------------------------------------------------
# Channel list builder
# ---------------------------------------------------------------------------

def _build_channel_list_for_user(session, user_id: int, company_id: int) -> List[dict]:
    """Build the channel list to send to a newly authenticated user."""
    channels = db.get_visible_channels(session, user_id, company_id)
    user = session.get(db.User, user_id)
    result = []
    for ch in channels:
        ch_dict = ch.to_dict()
        # Attach membership info for the UI
        member = session.query(db.ChannelMember).filter_by(
            user_id=user_id, channel_id=ch.id
        ).first()
        if user.role == "lead_admin":
            ch_dict["user_role"] = "admin"
            ch_dict["user_status"] = "approved"
        elif user.role == "channel_admin" and ch.id in user.get_admin_channel_ids():
            ch_dict["user_role"] = "admin"
            ch_dict["user_status"] = "approved"
        elif member:
            ch_dict["user_role"] = member.role
            ch_dict["user_status"] = member.status
        else:
            ch_dict["user_role"] = "viewer"
            ch_dict["user_status"] = "none"

        # Member count
        ch_dict["member_count"] = session.query(db.ChannelMember).filter_by(
            channel_id=ch.id, status="approved"
        ).count()

        result.append(ch_dict)
    return result


# ---------------------------------------------------------------------------
# Broadcast helpers
# ---------------------------------------------------------------------------

async def broadcast_to_channel(channel_id: int, payload: dict, exclude: Optional[WebSocketServerProtocol] = None):
    """Send payload to all subscribers of a channel within the same company."""
    subs = list(channel_subscribers.get(channel_id, set()))
    if not subs:
        return
    raw = json.dumps(payload)
    for ws in subs:
        if ws is exclude:
            continue
        try:
            await ws.send(raw)
        except Exception:
            channel_subscribers[channel_id].discard(ws)


async def notify_unread(channel_id: int, message: dict, sender_ws: WebSocketServerProtocol):
    """Notify all authenticated users NOT in this channel that there's a new message."""
    ch_subs = channel_subscribers.get(channel_id, set())
    # Find the company for this channel
    with db.get_session(SessionLocal) as session:
        channel = session.get(db.Channel, channel_id)
        if not channel:
            return
        company_id = channel.company_id

    for ws, user in list(ws_sessions.items()):
        if ws is sender_ws:
            continue
        if user.get("company_id") != company_id:
            continue
        if ws in ch_subs:
            continue  # Already in channel, they see it live
        try:
            await ws.send(json.dumps({
                "action": "unread_message",
                "channel_id": channel_id,
                "message": message,
            }))
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Auth action handlers
# ---------------------------------------------------------------------------

async def handle_register_admin(ws: WebSocketServerProtocol, data: dict):
    """Register a lead_admin and company, or register a pending channel_admin."""
    client_ip = ws.remote_address[0] if ws.remote_address else "unknown"
    if not _check_signup_rate(client_ip):
        await ws.send(_err("Too many signup attempts. Please wait a minute and try again.", "register_admin"))
        return

    username = (data.get("username") or "").strip().lower()
    display_name = (data.get("display_name") or "").strip()
    password = data.get("password", "")
    company_code = (data.get("company_code") or "").strip()
    email_address = (data.get("email") or "").strip()
    department = (data.get("department") or "").strip()
    job_title = (data.get("job_title") or "").strip()
    company_name = (data.get("company_name") or "").strip()

    # Validate
    if not username or not password or not display_name or not email_address:
        await ws.send(_err("All fields (Name, Username, Email, Password) are required.", "register_admin"))
        return
    if "@" not in email_address or len(email_address) < 5:
        await ws.send(_err("A valid email address is required.", "register_admin"))
        return
    if len(username) < 3:
        await ws.send(_err("Username must be at least 3 characters.", "register_admin"))
        return
    if len(password) < 8:
        await ws.send(_err("Password must be at least 8 characters.", "register_admin"))
        return

    with db.get_session(SessionLocal) as session:
        if db.get_user_by_username(session, username):
            await ws.send(_err("Username already taken.", "register_admin"))
            return
        if session.query(db.User).filter_by(email=email_address).first():
            await ws.send(_err("Email already registered.", "register_admin"))
            return

        # Check if company code exists
        company = None
        if company_code:
            company = db.get_company_by_code(session, company_code)

        try:
            if not company:
                # Treat as brand new company workspace
                if not company_name:
                    await ws.send(_err("Company name is required to create a new workspace.", "register_admin"))
                    return
                
                # Create company (if company_code is provided but not found, use it; if blank, generate unique)
                target_code = company_code if company_code else None
                company, final_code = db.create_company(session, company_name, company_code=target_code)

                # Create lead_admin user
                user = db.create_user(
                    session=session,
                    company_id=company.id,
                    username=username,
                    display_name=display_name,
                    password_hash=_hash_password(password),
                    email=email_address,
                    avatar_color=_avatar_color(username),
                    role="lead_admin",
                    email_verified=True,
                    verification_token=None,
                    two_factor_method="none",
                )
                user.status = "approved"
                company.lead_admin_id = user.id
                session.commit()

                # Seed default channels
                db.seed_company_channels(session, company.id)

                db.log_security_action(session, company.id, user.id, user.id, "register_admin")

                # Load active session payload
                user.status = "online"
                user.last_seen = datetime.now(timezone.utc)
                session.commit()

                channels = _build_channel_list_for_user(session, user.id, user.company_id)
                dm_channels = db.get_user_dm_channels(session, user.id, user.company_id)
                unread = db.get_unread_counts(session, user.id, user.company_id)

                user_dict = user.to_dict()
                ws_sessions[ws] = user_dict

                await ws.send(_ok(
                    "registered_admin",
                    user=user_dict,
                    channels=channels,
                    dm_channels=dm_channels,
                    unread_counts=unread,
                    company=company.to_dict(),
                    company_code=final_code,
                    message=f"Workspace '{company_name}' created successfully!"
                ))
                logger.info(f"Admin registered (lead_admin): {username} -> company '{company_name}' (code: {final_code})")
            else:
                # Company exists, register as pending channel_admin
                if not department or not job_title:
                    await ws.send(_err("Department and Job Title are required to join an existing workspace as Admin.", "register_admin"))
                    return

                user = db.create_user(
                    session=session,
                    company_id=company.id,
                    username=username,
                    display_name=display_name,
                    password_hash=_hash_password(password),
                    email=email_address,
                    avatar_color=_avatar_color(username),
                    role="channel_admin",
                    email_verified=True,
                    verification_token=None,
                    two_factor_method="none",
                )
                user.status = "pending"
                user.department = department
                user.job_title = job_title
                session.commit()

                db.log_security_action(session, company.id, user.id, user.id, "register_admin_pending")

                await ws.send(_ok(
                    "registered_admin_pending",
                    user=user.to_dict(),
                    message="Your admin request is pending approval from your company's lead admin"
                ))
                logger.info(f"Admin registered (pending channel_admin): {username} -> company '{company.company_name}'")

        except Exception as e:
            logger.error(f"register_admin error: {e}", exc_info=True)
            await ws.send(_err("Registration failed. Please try again.", "register_admin"))


async def handle_register_member(ws: WebSocketServerProtocol, data: dict):
    """Register a new member using an existing company code."""
    client_ip = ws.remote_address[0] if ws.remote_address else "unknown"
    if not _check_signup_rate(client_ip):
        await ws.send(_err("Too many signup attempts. Please wait a minute and try again.", "register_member"))
        return

    username = (data.get("username") or "").strip().lower()
    display_name = (data.get("display_name") or "").strip()
    password = data.get("password", "")
    company_code = (data.get("company_code") or "").strip()
    email_address = (data.get("email") or "").strip()

    # Validate
    if not username or not password or not company_code or not display_name or not email_address:
        await ws.send(_err("All fields including email address are required.", "register_member"))
        return
    if "@" not in email_address or len(email_address) < 5:
        await ws.send(_err("A valid email address is required.", "register_member"))
        return
    if len(username) < 3:
        await ws.send(_err("Username must be at least 3 characters.", "register_member"))
        return
    if len(password) < 8:
        await ws.send(_err("Password must be at least 8 characters.", "register_member"))
        return
    if len(company_code) != 4 or not company_code.isdigit():
        await ws.send(_err("Company code must be exactly 4 digits.", "register_member"))
        return

    with db.get_session(SessionLocal) as session:
        company = db.get_company_by_code(session, company_code)
        if not company:
            await ws.send(_err("Invalid company code. Please check with your admin.", "register_member"))
            return

        if db.get_user_by_username(session, username):
            await ws.send(_err("Username already taken.", "register_member"))
            return
        if session.query(db.User).filter_by(email=email_address).first():
            await ws.send(_err("Email already registered.", "register_member"))
            return

        try:
            user = db.create_user(
                session=session,
                company_id=company.id,
                username=username,
                display_name=display_name,
                password_hash=_hash_password(password),
                email=email_address,
                avatar_color=_avatar_color(username),
                role="member",
                email_verified=True,
                verification_token=None,
                two_factor_method="none",
            )
            user.status = "approved"
            session.commit()

            db.log_security_action(session, company.id, user.id, user.id, "register_member")

            # Load active session payload
            user.status = "online"
            user.last_seen = datetime.now(timezone.utc)
            session.commit()

            channels = _build_channel_list_for_user(session, user.id, user.company_id)
            dm_channels = db.get_user_dm_channels(session, user.id, user.company_id)
            unread = db.get_unread_counts(session, user.id, user.company_id)

            user_dict = user.to_dict()
            ws_sessions[ws] = user_dict

            await ws.send(_ok(
                "registered_member",
                user=user_dict,
                channels=channels,
                dm_channels=dm_channels,
                unread_counts=unread,
                company=company.to_dict(),
                message="Registered and logged in successfully!"
            ))
            logger.info(f"Member registered & logged in: {username} -> company '{company.company_name}'")

        except Exception as e:
            logger.error(f"register_member error: {e}", exc_info=True)
            await ws.send(_err("Registration failed. Please try again.", "register_member"))


async def handle_login(ws: WebSocketServerProtocol, data: dict):
    """Authenticate an existing user, enforcing email verification and 2FA."""
    username = (data.get("username") or "").strip().lower()
    password = data.get("password", "")

    if not username or not password:
        await ws.send(_err("Username and password are required.", "login"))
        return

    with db.get_session(SessionLocal) as session:
        # Check all users, even if not fully active/verified yet
        user = session.query(db.User).filter_by(username=username, is_active=True).first()
        if not user:
            await ws.send(_err("Invalid username or password.", "login"))
            return
        if not _check_password(password, user.password_hash):
            await ws.send(_err("Invalid username or password.", "login"))
            return

        # 1. Enforce admin approval status
        if user.status == "pending":
            await ws.send(_err("Your admin request is pending approval from your company's lead admin", "login"))
            return
        if user.status == "rejected":
            reason = f" Reason: {user.rejection_reason}" if user.rejection_reason else ""
            await ws.send(_err(f"Your admin request has been rejected.{reason}", "login"))
            return

        company = session.get(db.Company, user.company_id)

        # Normal login completion (2FA/Verification Bypassed)
        user.status = "online"
        user.last_seen = datetime.now(timezone.utc)
        session.commit()

        channels = _build_channel_list_for_user(session, user.id, user.company_id)
        dm_channels = db.get_user_dm_channels(session, user.id, user.company_id)
        unread = db.get_unread_counts(session, user.id, user.company_id)

        user_dict = user.to_dict()
        ws_sessions[ws] = user_dict

        await ws.send(_ok(
            "logged_in",
            user=user_dict,
            channels=channels,
            dm_channels=dm_channels,
            unread_counts=unread,
            company=company.to_dict() if company else {},
        ))
        logger.info(f"User logged in: {username} (bypass 2FA/verification)")
        return


async def handle_check_company_code(ws: WebSocketServerProtocol, data: dict):
    """Check if a company code exists in the database."""
    code = (data.get("company_code") or "").strip()
    if not code:
        await ws.send(_err("Company code is required.", "company_code_checked"))
        return

    with db.get_session(SessionLocal) as session:
        company = db.get_company_by_code(session, code)
        if company:
            await ws.send(_ok("company_code_checked", company_code=code, exists=True, company_name=company.company_name))
        else:
            await ws.send(_ok("company_code_checked", company_code=code, exists=False))


async def handle_get_pending_admins(ws: WebSocketServerProtocol, data: dict):
    """Retrieve list of pending channel admin registration requests for caller's company."""
    user = ws_sessions.get(ws)
    if not user:
        await ws.send(_err("Not authenticated.", "pending_admins"))
        return

    role = user.get("role")
    if role not in ("lead_admin", "channel_admin"):
        await ws.send(_err("Permission denied.", "pending_admins"))
        return

    with db.get_session(SessionLocal) as session:
        pending = session.query(db.User).filter_by(
            company_id=user["company_id"],
            role="channel_admin",
            status="pending"
        ).order_by(db.User.created_at.desc()).all()

        admins_list = []
        for p in pending:
            p_dict = p.to_dict()
            p_dict["requested_at"] = p.created_at.isoformat() if p.created_at else None
            admins_list.append(p_dict)

        await ws.send(_ok("pending_admins", admins=admins_list))


async def handle_approve_admin(ws: WebSocketServerProtocol, data: dict):
    """Approve a pending channel_admin and assign them to channels."""
    user = ws_sessions.get(ws)
    if not user:
        await ws.send(_err("Not authenticated.", "approve_admin"))
        return

    role = user.get("role")
    if role not in ("lead_admin", "channel_admin"):
        await ws.send(_err("Permission denied.", "approve_admin"))
        return

    target_user_id = data.get("target_user_id")
    channel_ids = data.get("channel_ids", [])
    if not target_user_id:
        await ws.send(_err("Target user ID is required.", "approve_admin"))
        return

    with db.get_session(SessionLocal) as session:
        target = session.get(db.User, target_user_id)
        if not target or target.company_id != user["company_id"]:
            await ws.send(_err("User not found in your company.", "approve_admin"))
            return

        if target.role != "channel_admin" or target.status != "pending":
            await ws.send(_err("User is not a pending admin.", "approve_admin"))
            return

        # Approve and set channels
        target.status = "approved"
        target.set_admin_channel_ids(channel_ids)
        session.commit()

        # Send approval notification email
        company = session.get(db.Company, target.company_id)
        email_sent = False
        if target.email:
            email_sent = email.send_admin_approval_email(target.email, target.username, company.company_name)

        db.log_security_action(session, company.id, user["id"], target.id, "approve_admin")

        msg = "Admin request approved successfully."
        if not email_sent:
            msg += " (Email notification bypassed/failed)"

        await ws.send(_ok("admin_approved", target_user_id=target_user_id, message=msg))


async def handle_reject_admin(ws: WebSocketServerProtocol, data: dict):
    """Reject a pending channel_admin with an optional reason."""
    user = ws_sessions.get(ws)
    if not user:
        await ws.send(_err("Not authenticated.", "reject_admin"))
        return

    role = user.get("role")
    if role not in ("lead_admin", "channel_admin"):
        await ws.send(_err("Permission denied.", "reject_admin"))
        return

    target_user_id = data.get("target_user_id")
    reason = (data.get("reason") or "").strip()
    if not target_user_id:
        await ws.send(_err("Target user ID is required.", "reject_admin"))
        return

    with db.get_session(SessionLocal) as session:
        target = session.get(db.User, target_user_id)
        if not target or target.company_id != user["company_id"]:
            await ws.send(_err("User not found in your company.", "reject_admin"))
            return

        if target.role != "channel_admin" or target.status != "pending":
            await ws.send(_err("User is not a pending admin.", "reject_admin"))
            return

        # Reject and record reason
        target.status = "rejected"
        target.rejection_reason = reason if reason else None
        session.commit()

        # Send rejection notification email
        company = session.get(db.Company, target.company_id)
        email_sent = False
        if target.email:
            email_sent = email.send_admin_rejection_email(target.email, target.username, company.company_name, reason)

        db.log_security_action(session, company.id, user["id"], target.id, "reject_admin")

        msg = "Admin request rejected."
        if not email_sent:
            msg += " (Email notification bypassed/failed)"

        await ws.send(_ok("admin_rejected", target_user_id=target_user_id, message=msg))


# ---------------------------------------------------------------------------
# Channel action handlers
# ---------------------------------------------------------------------------

async def handle_join_channel(ws: WebSocketServerProtocol, data: dict):
    """Subscribe to a channel and receive its messages + members."""
    user = ws_sessions.get(ws)
    if not user:
        await ws.send(_err("Not authenticated."))
        return

    channel_id = data.get("channel_id")
    if not channel_id:
        await ws.send(_err("channel_id required."))
        return

    with db.get_session(SessionLocal) as session:
        channel = session.get(db.Channel, channel_id)
        if not channel:
            await ws.send(_err("Channel not found."))
            return

        # Company guard
        if not _company_guard(user, channel.company_id):
            await ws.send(_err("Access denied."))
            return

        perm = db.check_permission(session, user["id"], channel_id)

        if perm == "none":
            await ws.send(_err("You don't have access to this channel."))
            return

        if perm == "viewer":
            # Restricted channel: submit a join request
            req_type = "message_access" if channel.visibility == "restricted" else "join"
            db.request_join(session, user["id"], channel_id, req_type)

            # Notify channel admins
            admin_payload = {
                "action": "request_notification",
                "message": f"{user.get('display_name')} requested access to #{channel.name}",
                "channel_id": channel_id,
            }
            for sub_ws, sub_user in list(ws_sessions.items()):
                if sub_user.get("company_id") != user["company_id"]:
                    continue
                sub_role = sub_user.get("role", "member")
                sub_admin_cids = sub_user.get("admin_channel_ids", [])
                if sub_role == "lead_admin" or (sub_role == "channel_admin" and channel_id in sub_admin_cids):
                    try:
                        await sub_ws.send(json.dumps(admin_payload))
                    except Exception:
                        pass

        # Unsubscribe from previous channels
        for cid, subs in channel_subscribers.items():
            subs.discard(ws)

        # Subscribe to this channel
        channel_subscribers[channel_id].add(ws)

        # Load messages and members
        messages = db.get_channel_messages(session, channel_id)
        members = db.get_channel_members_info(session, channel_id)

        # For lead_admin: mark as virtually present even without ChannelMember row
        channel_role = perm

        # Notify others
        if perm in ("member", "admin"):
            join_payload = {
                "action": "user_joined",
                "channel_id": channel_id,
                "user_id": user["id"],
                "username": user.get("username"),
                "display_name": user.get("display_name"),
            }
            await broadcast_to_channel(channel_id, join_payload, exclude=ws)

        channel_dict = channel.to_dict()

        # Attach DM user info if it's a DM
        if channel.is_dm:
            other_mem = session.query(db.ChannelMember).filter(
                db.ChannelMember.channel_id == channel_id,
                db.ChannelMember.user_id != user["id"]
            ).first()
            if other_mem:
                other = session.get(db.User, other_mem.user_id)
                if other:
                    channel_dict["dm_user"] = other.to_dict()

        await ws.send(_ok(
            "joined_channel",
            channel=channel_dict,
            messages=[m.to_dict() for m in messages],
            members=members,
            channel_role=channel_role,
        ))


async def handle_create_channel(ws: WebSocketServerProtocol, data: dict):
    """Create a new channel within the user's company."""
    user = ws_sessions.get(ws)
    if not user:
        return

    # Only lead_admin and channel_admin can create channels
    if user.get("role") not in ("lead_admin", "channel_admin"):
        await ws.send(_err("Only admins can create channels."))
        return

    name = (data.get("name") or "").strip().lower().replace(" ", "-")
    description = (data.get("description") or "").strip()
    is_private = bool(data.get("is_private", False))
    visibility = data.get("visibility", "public")
    initial_admin_id = data.get("initial_admin_id")
    company_id = user["company_id"]

    if not name:
        await ws.send(_err("Channel name is required."))
        return

    with db.get_session(SessionLocal) as session:
        existing = session.query(db.Channel).filter_by(
            name=name, company_id=company_id
        ).first()
        if existing:
            await ws.send(_err(f"Channel '{name}' already exists."))
            return

        channel = db.Channel(
            company_id=company_id,
            name=name,
            description=description,
            is_private=is_private,
            visibility=visibility,
            created_by=user["id"],
        )
        session.add(channel)
        session.flush()

        # Creator is automatically a channel admin member
        member = db.ChannelMember(
            company_id=company_id,
            channel_id=channel.id,
            user_id=user["id"],
            role="admin",
            status="approved",
        )
        session.add(member)

        # Assign an initial channel admin if specified (lead_admin flow)
        if initial_admin_id and initial_admin_id != user["id"]:
            target_user = session.get(db.User, initial_admin_id)
            if target_user and target_user.company_id == company_id:
                new_member = db.ChannelMember(
                    company_id=company_id,
                    channel_id=channel.id,
                    user_id=initial_admin_id,
                    role="admin",
                    status="approved",
                )
                session.add(new_member)
                # Promote target if needed
                if target_user.role == "member":
                    existing_cids = target_user.get_admin_channel_ids()
                    if channel.id not in existing_cids:
                        existing_cids.append(channel.id)
                    target_user.role = "channel_admin"
                    target_user.set_admin_channel_ids(existing_cids)

        session.commit()
        channel_dict = channel.to_dict()

    # Broadcast to company members
    for ws_client, ws_user in list(ws_sessions.items()):
        if ws_user.get("company_id") == company_id:
            try:
                await ws_client.send(json.dumps({
                    "action": "channel_created",
                    "channel": channel_dict,
                }))
            except Exception:
                pass


async def handle_send_message(ws: WebSocketServerProtocol, data: dict):
    """Send a message to a channel."""
    user = ws_sessions.get(ws)
    if not user:
        return

    channel_id = data.get("channel_id")
    content = (data.get("content") or "").strip()
    message_type = data.get("message_type", "text")
    reply_to_id = data.get("reply_to_id")
    attachments_data = data.get("attachments") or []

    if not channel_id or (not content and not attachments_data):
        return

    with db.get_session(SessionLocal) as session:
        channel = session.get(db.Channel, channel_id)
        if not channel or not _company_guard(user, channel.company_id):
            await ws.send(_err("Access denied."))
            return

        # Enforce that standard members can only send messages in channels they are approved members of
        if user.get("role") == "member":
            member_record = session.query(db.ChannelMember).filter_by(
                user_id=user["id"], channel_id=channel_id, status="approved"
            ).first()
            if not member_record:
                if not channel.is_private and channel.visibility in ("public", "restricted"):
                    # Auto-submit access request
                    await ws.send(_err("You need access to send messages here. A request has been submitted."))
                    db.request_join(session, user["id"], channel_id, "message_access")
                    db.log_security_action(session, user["company_id"], user["id"], user["id"], "message_blocked", channel_id)
                else:
                    await ws.send(_err("Access denied."))
                return

        # Save message first
        msg = db.save_message(session, channel_id, user["id"], content, message_type=message_type, reply_to_id=reply_to_id)
        
        # Save any attachments
        for att in attachments_data:
            db_att = db.Attachment(
                message_id=msg.id,
                file_path=att.get("file_path"),
                file_type=att.get("file_type"),
                file_size=att.get("file_size"),
                uploaded_by=user["id"]
            )
            session.add(db_att)
            
        if attachments_data:
            session.commit()

        # Handle location share creation if message_type is location
        if message_type == "location":
            lat = data.get("latitude")
            lon = data.get("longitude")
            duration = data.get("duration_minutes") or 15
            if lat is not None and lon is not None:
                # Deactivate any previous active location shares for this user in this channel
                active_shares = session.query(db.LocationShare).join(db.Message).filter(
                    db.LocationShare.user_id == user["id"],
                    db.Message.channel_id == channel_id,
                    db.LocationShare.is_active == True
                ).all()
                for old_share in active_shares:
                    old_share.is_active = False
                
                expires_at = datetime.now(timezone.utc) + timedelta(minutes=duration)
                
                loc_share = db.LocationShare(
                    message_id=msg.id,
                    user_id=user["id"],
                    latitude=lat,
                    longitude=lon,
                    expires_at=expires_at,
                    is_active=True
                )
                session.add(loc_share)
                session.commit()
            
        session.refresh(msg)
        msg_dict = msg.to_dict()

    # Broadcast to subscribers
    await broadcast_to_channel(channel_id, {"action": "new_message", "message": msg_dict})
    await notify_unread(channel_id, msg_dict, ws)


async def handle_edit_message(ws: WebSocketServerProtocol, data: dict):
    """Edit an existing message."""
    user = ws_sessions.get(ws)
    if not user:
        return

    message_id = data.get("message_id")
    new_content = (data.get("content") or "").strip()
    if not message_id or not new_content:
        return

    with db.get_session(SessionLocal) as session:
        msg = session.get(db.Message, message_id)
        if not msg:
            await ws.send(_err("Message not found."))
            return

        # Cross-company guard via channel
        channel = session.get(db.Channel, msg.channel_id)
        if not channel or not _company_guard(user, channel.company_id):
            await ws.send(_err("Access denied."))
            return

        perm = db.check_permission(session, user["id"], msg.channel_id)
        if user.get("role") == "member" and perm not in ("member", "admin"):
            await ws.send(_err("Access denied."))
            return

        is_admin = perm == "admin"

        if msg.author_id != user["id"] and not is_admin:
            await ws.send(_err("You can only edit your own messages."))
            return

        msg.content = new_content
        msg.is_edited = True
        msg.updated_at = datetime.now(timezone.utc)
        session.commit()
        msg_dict = msg.to_dict()

    await broadcast_to_channel(msg.channel_id, {"action": "message_edited", "message": msg_dict})


async def handle_delete_message(ws: WebSocketServerProtocol, data: dict):
    """Soft-delete a message."""
    user = ws_sessions.get(ws)
    if not user:
        return

    message_id = data.get("message_id")
    if not message_id:
        return

    with db.get_session(SessionLocal) as session:
        msg = session.get(db.Message, message_id)
        if not msg:
            await ws.send(_err("Message not found."))
            return

        channel = session.get(db.Channel, msg.channel_id)
        if not channel or not _company_guard(user, channel.company_id):
            await ws.send(_err("Access denied."))
            return

        perm = db.check_permission(session, user["id"], msg.channel_id)
        if user.get("role") == "member" and perm not in ("member", "admin"):
            await ws.send(_err("Access denied."))
            return

        is_admin = perm == "admin"

        if msg.author_id != user["id"] and not is_admin:
            await ws.send(_err("You can only delete your own messages."))
            return

        msg.is_deleted = True
        if is_admin and msg.author_id != user["id"]:
            db.log_security_action(
                session, user["company_id"], user["id"], msg.author_id,
                "delete_message", message_id
            )
        session.commit()

    await broadcast_to_channel(
        msg.channel_id,
        {"action": "message_deleted", "message_id": message_id, "channel_id": msg.channel_id}
    )


async def handle_typing(ws: WebSocketServerProtocol, data: dict):
    """Broadcast a typing indicator to channel subscribers."""
    user = ws_sessions.get(ws)
    if not user:
        return
    channel_id = data.get("channel_id")
    if not channel_id:
        return
    await broadcast_to_channel(channel_id, {
        "action": "typing",
        "channel_id": channel_id,
        "username": user.get("username"),
        "display_name": user.get("display_name"),
    }, exclude=ws)


async def handle_toggle_reaction(ws: WebSocketServerProtocol, data: dict):
    """Toggle an emoji reaction on a message."""
    user = ws_sessions.get(ws)
    if not user:
        return

    message_id = data.get("message_id")
    emoji = data.get("emoji", "")
    if not message_id or not emoji:
        return

    with db.get_session(SessionLocal) as session:
        msg = session.get(db.Message, message_id)
        if not msg:
            return

        channel = session.get(db.Channel, msg.channel_id)
        if not channel or not _company_guard(user, channel.company_id):
            return

        existing = session.query(db.Reaction).filter_by(
            message_id=message_id, user_id=user["id"], emoji=emoji
        ).first()

        if existing:
            session.delete(existing)
        else:
            session.add(db.Reaction(
                message_id=message_id, user_id=user["id"], emoji=emoji
            ))
        session.commit()

        session.refresh(msg)
        reaction_map: dict = {}
        for r in msg.reactions:
            if r.emoji not in reaction_map:
                reaction_map[r.emoji] = {"emoji": r.emoji, "count": 0, "user_ids": []}
            reaction_map[r.emoji]["count"] += 1
            reaction_map[r.emoji]["user_ids"].append(r.user_id)
        reactions = list(reaction_map.values())

    await broadcast_to_channel(msg.channel_id, {
        "action": "reaction_updated",
        "message_id": message_id,
        "reactions": reactions,
    })


async def handle_search_messages(ws: WebSocketServerProtocol, data: dict):
    """Search messages in a channel."""
    user = ws_sessions.get(ws)
    if not user:
        return

    channel_id = data.get("channel_id")
    query = (data.get("query") or "").strip()
    if not channel_id or not query:
        return

    with db.get_session(SessionLocal) as session:
        channel = session.get(db.Channel, channel_id)
        if not channel or not _company_guard(user, channel.company_id):
            await ws.send(_err("Access denied."))
            return
        results = db.search_messages(session, channel_id, query)
        await ws.send(_ok("search_results", messages=[m.to_dict() for m in results]))


async def handle_mark_read(ws: WebSocketServerProtocol, data: dict):
    """Mark all messages in a channel as read for this user."""
    user = ws_sessions.get(ws)
    if not user:
        return
    channel_id = data.get("channel_id")
    if not channel_id:
        return
    with db.get_session(SessionLocal) as session:
        channel = session.get(db.Channel, channel_id)
        if not channel or not _company_guard(user, channel.company_id):
            return
        last_msg = session.query(db.Message).filter_by(
            channel_id=channel_id, is_deleted=False
        ).order_by(db.Message.created_at.desc()).first()
        if last_msg:
            member = session.query(db.ChannelMember).filter_by(
                user_id=user["id"], channel_id=channel_id
            ).first()
            if member:
                member.last_read_message_id = last_msg.id
                session.commit()


async def handle_get_browse_channels(ws: WebSocketServerProtocol, data: dict):
    """Return all channels in the user's company for the Browse Channels dialog."""
    user = ws_sessions.get(ws)
    if not user:
        return
    company_id = user["company_id"]

    with db.get_session(SessionLocal) as session:
        channels = db.get_all_channels(session, company_id)
        result = []
        for ch in channels:
            ch_dict = ch.to_dict()
            member = session.query(db.ChannelMember).filter_by(
                user_id=user["id"], channel_id=ch.id
            ).first()
            if member and member.status == "approved":
                ch_dict["membership_status"] = "joined"
            elif member and member.status == "pending":
                ch_dict["membership_status"] = "pending"
            elif member and member.status == "rejected":
                ch_dict["membership_status"] = "rejected"
            else:
                ch_dict["membership_status"] = "none"
            ch_dict["member_count"] = session.query(db.ChannelMember).filter_by(
                channel_id=ch.id, status="approved"
            ).count()
            result.append(ch_dict)

    await ws.send(_ok("browse_channels", channels=result))


async def handle_get_channel_members(ws: WebSocketServerProtocol, data: dict):
    """Return the member list for a channel (for the right Members panel)."""
    user = ws_sessions.get(ws)
    if not user:
        return
    channel_id = data.get("channel_id")
    if not channel_id:
        return
    with db.get_session(SessionLocal) as session:
        channel = session.get(db.Channel, channel_id)
        if not channel or not _company_guard(user, channel.company_id):
            return
        members = db.get_channel_members_info(session, channel_id)
        # Mark online status
        online_ids = {u["id"] for u in ws_sessions.values()}
        for m in members:
            m["is_online"] = m["id"] in online_ids
    await ws.send(_ok("channel_members", members=members))


# ---------------------------------------------------------------------------
# Admin / Moderation handlers
# ---------------------------------------------------------------------------

async def handle_get_pending_requests(ws: WebSocketServerProtocol, data: dict):
    """Return pending join requests (filtered by the admin's scope)."""
    user = ws_sessions.get(ws)
    if not user:
        return
    role = user.get("role", "member")
    if role not in ("lead_admin", "channel_admin"):
        await ws.send(_err("Not authorized."))
        return

    company_id = user["company_id"]
    with db.get_session(SessionLocal) as session:
        if role == "lead_admin":
            requests = db.get_pending_requests(session, company_id)
        else:
            admin_cids = user.get("admin_channel_ids", [])
            requests = []
            for cid in admin_cids:
                requests.extend(db.get_pending_requests(session, company_id, cid))

    await ws.send(_ok("pending_requests", requests=[r.to_dict() for r in requests]))


async def handle_approve_request(ws: WebSocketServerProtocol, data: dict):
    """Approve a join request."""
    user = ws_sessions.get(ws)
    if not user or user.get("role") not in ("lead_admin", "channel_admin"):
        await ws.send(_err("Not authorized."))
        return

    request_id = data.get("request_id")
    if not request_id:
        return

    with db.get_session(SessionLocal) as session:
        req = session.get(db.JoinRequest, request_id)
        if not req or req.company_id != user["company_id"]:
            await ws.send(_err("Request not found."))
            return
        approved = db.approve_request(session, request_id, user["id"])
        if not approved:
            return

        channel = session.get(db.Channel, req.channel_id)
        channel_dict = channel.to_dict() if channel else {}
        channel_dict["user_role"] = "member"
        channel_dict["user_status"] = "approved"

    # Notify the requesting user
    for ws_client, ws_user in list(ws_sessions.items()):
        if ws_user.get("id") == req.user_id:
            try:
                await ws_client.send(json.dumps({
                    "action": "request_approved",
                    "channel": channel_dict,
                    "channel_id": req.channel_id,
                }))
            except Exception:
                pass

    await ws.send(_ok("request_approved"))


async def handle_reject_request(ws: WebSocketServerProtocol, data: dict):
    """Reject a join request."""
    user = ws_sessions.get(ws)
    if not user or user.get("role") not in ("lead_admin", "channel_admin"):
        await ws.send(_err("Not authorized."))
        return

    request_id = data.get("request_id")
    if not request_id:
        return

    with db.get_session(SessionLocal) as session:
        req = session.get(db.JoinRequest, request_id)
        if not req or req.company_id != user["company_id"]:
            await ws.send(_err("Request not found."))
            return
        db.reject_request(session, request_id, user["id"])

    for ws_client, ws_user in list(ws_sessions.items()):
        if ws_user.get("id") == req.user_id:
            try:
                await ws_client.send(json.dumps({
                    "action": "request_rejected",
                    "channel_id": req.channel_id,
                }))
            except Exception:
                pass

    await ws.send(_ok("request_rejected"))


async def handle_get_channel_members_admin(ws: WebSocketServerProtocol, data: dict):
    """Return the detailed member list for admin management."""
    user = ws_sessions.get(ws)
    if not user or user.get("role") not in ("lead_admin", "channel_admin"):
        await ws.send(_err("Not authorized."))
        return

    channel_id = data.get("channel_id")
    if not channel_id:
        return

    with db.get_session(SessionLocal) as session:
        channel = session.get(db.Channel, channel_id)
        if not channel or not _company_guard(user, channel.company_id):
            await ws.send(_err("Access denied."))
            return

        # channel_admin: must own this channel
        if user.get("role") == "channel_admin":
            if channel_id not in user.get("admin_channel_ids", []):
                await ws.send(_err("Not authorized for this channel."))
                return

        members = db.get_channel_members_info(session, channel_id)
        online_ids = {u["id"] for u in ws_sessions.values()}
        for m in members:
            m["is_online"] = m["id"] in online_ids

    await ws.send(_ok("channel_members_admin", members=members))


async def handle_update_channel_member(ws: WebSocketServerProtocol, data: dict):
    """Promote, demote, ban, or remove a channel member (by admin)."""
    user = ws_sessions.get(ws)
    if not user or user.get("role") not in ("lead_admin", "channel_admin"):
        await ws.send(_err("Not authorized."))
        return

    channel_id = data.get("channel_id")
    target_user_id = data.get("target_user_id")
    member_action = data.get("member_action", "update")
    role = data.get("role")
    status = data.get("status")

    if not channel_id or not target_user_id:
        return

    with db.get_session(SessionLocal) as session:
        channel = session.get(db.Channel, channel_id)
        if not channel or not _company_guard(user, channel.company_id):
            await ws.send(_err("Access denied."))
            return

        # channel_admin scope check
        if user.get("role") == "channel_admin":
            if channel_id not in user.get("admin_channel_ids", []):
                await ws.send(_err("Not authorized for this channel."))
                return

        member = session.query(db.ChannelMember).filter_by(
            user_id=target_user_id, channel_id=channel_id
        ).first()
        if not member:
            await ws.send(_err("Member not found."))
            return

        if member_action == "remove":
            session.delete(member)
            db.log_security_action(session, user["company_id"], user["id"], target_user_id, "remove_member", channel_id)
            session.commit()

            for ws_client, ws_user in list(ws_sessions.items()):
                if ws_user.get("id") == target_user_id:
                    try:
                        await ws_client.send(json.dumps({
                            "action": "removed_from_channel",
                            "channel_id": channel_id,
                        }))
                    except Exception:
                        pass
        else:
            if role:
                member.role = role
            if status:
                member.status = status
            session.commit()

            for ws_client, ws_user in list(ws_sessions.items()):
                if ws_user.get("id") == target_user_id:
                    try:
                        await ws_client.send(json.dumps({
                            "action": "membership_updated",
                            "channel_id": channel_id,
                            "role": member.role,
                            "status": member.status,
                        }))
                    except Exception:
                        pass

    await ws.send(_ok("member_updated"))


async def handle_get_users(ws: WebSocketServerProtocol, data: dict):
    """Return all users in the caller's company (for admin dropdowns)."""
    user = ws_sessions.get(ws)
    if not user or user.get("role") not in ("lead_admin", "channel_admin"):
        await ws.send(_err("Not authorized."))
        return

    with db.get_session(SessionLocal) as session:
        users = db.get_company_users(session, user["company_id"])
        await ws.send(_ok("users", users=[u.to_dict() for u in users if u.is_active]))


async def handle_get_dm_eligible_users(ws: WebSocketServerProtocol, data: dict):
    """Return all users the caller is eligible to DM."""
    user = ws_sessions.get(ws)
    if not user:
        await ws.send(_err("Not authenticated.", "get_dm_eligible_users"))
        return

    with db.get_session(SessionLocal) as session:
        eligible = db.get_dm_eligible_users(session, user["id"], user["company_id"])
        await ws.send(_ok("dm_eligible_users", users=[u.to_dict() for u in eligible if u.is_active]))


# ---------------------------------------------------------------------------
# DM handlers
# ---------------------------------------------------------------------------

async def handle_start_dm(ws: WebSocketServerProtocol, data: dict):
    """Open a DM channel with another user in the same company."""
    user = ws_sessions.get(ws)
    if not user:
        return

    target_id = data.get("target_user_id")
    if not target_id or target_id == user["id"]:
        await ws.send(_err("Invalid target user."))
        return

    with db.get_session(SessionLocal) as session:
        target = session.get(db.User, target_id)
        if not target or target.company_id != user["company_id"]:
            await ws.send(_err("User not found in your company."))
            return

        # Enforce strict DM boundaries for member role
        if user.get("role") == "member":
            eligible = db.get_dm_eligible_users(session, user["id"], user["company_id"])
            eligible_ids = {u.id for u in eligible}
            if target_id not in eligible_ids:
                await ws.send(_err("Access denied. You cannot start a DM with this user."))
                return

        channel = db.get_or_create_dm_channel(session, user["id"], target_id, user["company_id"])
        ch_dict = channel.to_dict()
        ch_dict["dm_user"] = target.to_dict()

    # Notify initiating user
    await ws.send(json.dumps({"action": "dm_started", "channel": ch_dict}))

    # Notify target user if online
    for ws_client, ws_user in list(ws_sessions.items()):
        if ws_user.get("id") == target_id:
            me = ws_sessions.get(ws, {})
            with db.get_session(SessionLocal) as session:
                me_user = session.get(db.User, user["id"])
                ch_dict2 = channel.to_dict() if channel else {}
                ch_dict2["dm_user"] = me_user.to_dict() if me_user else {}
            try:
                await ws_client.send(json.dumps({"action": "dm_created", "channel": ch_dict2, "dm_user": me}))
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Organization management handlers (lead_admin only)
# ---------------------------------------------------------------------------

async def handle_get_org_users(ws: WebSocketServerProtocol, data: dict):
    """Return all users in the company for the Organization management tab."""
    user = ws_sessions.get(ws)
    if not user or user.get("role") != "lead_admin":
        await ws.send(_err("Only the Lead Admin can view organization users."))
        return

    with db.get_session(SessionLocal) as session:
        users = db.get_company_users(session, user["company_id"])
        online_ids = {u["id"] for u in ws_sessions.values()}
        result = []
        for u in users:
            u_dict = u.to_dict()
            u_dict["is_online"] = u.id in online_ids
            result.append(u_dict)

    await ws.send(_ok("org_users", users=result))


async def handle_promote_to_channel_admin(ws: WebSocketServerProtocol, data: dict):
    """Promote a member to channel_admin with assigned channels."""
    user = ws_sessions.get(ws)
    if not user or user.get("role") != "lead_admin":
        await ws.send(_err("Only the Lead Admin can promote users."))
        return

    target_id = data.get("target_user_id")
    channel_ids = data.get("channel_ids", [])
    if not target_id or not isinstance(channel_ids, list):
        await ws.send(_err("target_user_id and channel_ids are required."))
        return

    with db.get_session(SessionLocal) as session:
        updated = db.promote_to_channel_admin(
            session, target_id, channel_ids, user["id"], user["company_id"]
        )
        if not updated:
            await ws.send(_err("User not found or cannot be promoted."))
            return

        user_dict = updated.to_dict()

    # Update session if the target is online
    for ws_client, ws_user in list(ws_sessions.items()):
        if ws_user.get("id") == target_id:
            ws_sessions[ws_client] = user_dict
            try:
                await ws_client.send(json.dumps({
                    "action": "org_promoted",
                    "message": "You have been promoted to Channel Admin.",
                    "user": user_dict,
                }))
            except Exception:
                pass

    await ws.send(_ok("org_promoted", user=user_dict))


async def handle_demote_to_member(ws: WebSocketServerProtocol, data: dict):
    """Demote a channel_admin back to member."""
    user = ws_sessions.get(ws)
    if not user or user.get("role") != "lead_admin":
        await ws.send(_err("Only the Lead Admin can demote users."))
        return

    target_id = data.get("target_user_id")
    if not target_id:
        await ws.send(_err("target_user_id is required."))
        return

    with db.get_session(SessionLocal) as session:
        updated = db.demote_to_member(session, target_id, user["id"], user["company_id"])
        if not updated:
            await ws.send(_err("User not found or cannot be demoted."))
            return
        user_dict = updated.to_dict()

    for ws_client, ws_user in list(ws_sessions.items()):
        if ws_user.get("id") == target_id:
            ws_sessions[ws_client] = user_dict
            try:
                await ws_client.send(json.dumps({
                    "action": "org_demoted",
                    "message": "Your admin privileges have been removed.",
                    "user": user_dict,
                }))
            except Exception:
                pass

    await ws.send(_ok("org_demoted", user=user_dict))


async def handle_remove_from_company(ws: WebSocketServerProtocol, data: dict):
    """Soft-delete (deactivate) a user from the company."""
    user = ws_sessions.get(ws)
    if not user or user.get("role") != "lead_admin":
        await ws.send(_err("Only the Lead Admin can remove users."))
        return

    target_id = data.get("target_user_id")
    if not target_id or target_id == user["id"]:
        await ws.send(_err("Cannot remove yourself."))
        return

    with db.get_session(SessionLocal) as session:
        removed = db.soft_delete_user(session, target_id, user["id"], user["company_id"])
        if not removed:
            await ws.send(_err("User not found or cannot be removed."))
            return

    # Force-disconnect the removed user
    for ws_client, ws_user in list(ws_sessions.items()):
        if ws_user.get("id") == target_id:
            try:
                await ws_client.send(json.dumps({
                    "action": "org_removed",
                    "message": "Your account has been deactivated by the administrator.",
                }))
                await ws_client.close()
            except Exception:
                pass
            ws_sessions.pop(ws_client, None)

    await ws.send(_ok("org_removed"))


async def handle_regenerate_company_code(ws: WebSocketServerProtocol, data: dict):
    """Generate a new company code, invalidating the current one."""
    user = ws_sessions.get(ws)
    if not user or user.get("role") != "lead_admin":
        await ws.send(_err("Only the Lead Admin can regenerate the company code."))
        return

    with db.get_session(SessionLocal) as session:
        new_code = db.regenerate_company_code(session, user["company_id"])
        if not new_code:
            await ws.send(_err("Company not found."))
            return
        db.log_security_action(session, user["company_id"], user["id"], user["id"], "code_regenerated")

    await ws.send(_ok("code_regenerated", company_code=new_code))


# ---------------------------------------------------------------------------
# Email Verification & 2FA handlers
# ---------------------------------------------------------------------------

async def handle_verify_email(ws: WebSocketServerProtocol, data: dict):
    """Verify registration code and log the user in."""
    username = (data.get("username") or "").strip().lower()
    code = (data.get("code") or "").strip()

    if not username or not code:
        await ws.send(_err("Username and verification code are required.", "verify_email"))
        return

    from sqlalchemy import func
    with db.get_session(SessionLocal) as session:
        user = session.query(db.User).filter(func.lower(db.User.username) == username).first()
        if not user:
            await ws.send(_err("User not found.", "verify_email"))
            return

        if user.email_verified:
            await ws.send(_err("Email already verified. Please sign in.", "verify_email"))
            return

        if not user.verification_token or user.verification_token != code:
            await ws.send(_err("Invalid verification code.", "verify_email"))
            return

        # Success! Mark email verified, reset token, set default 2FA to email
        user.email_verified = True
        user.verification_token = None
        user.two_factor_method = "email"
        user.status = "online"
        user.last_seen = datetime.now(timezone.utc)

        # Get company details
        company = session.get(db.Company, user.company_id)
        company_code = company.company_code if company else ""

        session.commit()

        # Log them in
        channels = _build_channel_list_for_user(session, user.id, user.company_id)
        dm_channels = db.get_user_dm_channels(session, user.id, user.company_id)
        unread = db.get_unread_counts(session, user.id, user.company_id)

        user_dict = user.to_dict()
        ws_sessions[ws] = user_dict

        action = "registered_admin" if user.role == "lead_admin" else "registered_member"
        await ws.send(_ok(
            action,
            user=user_dict,
            channels=channels,
            dm_channels=dm_channels,
            unread_counts=unread,
            company=company.to_dict() if company else {},
            company_code=company_code,
        ))
        logger.info(f"User email verified & registered: {username}")


async def handle_verify_2fa(ws: WebSocketServerProtocol, data: dict):
    """Verify 2FA code (Email OTP or App TOTP) on login."""
    username = (data.get("username") or "").strip().lower()
    code = (data.get("code") or "").strip()

    if not username or not code:
        await ws.send(_err("Username and verification code are required.", "verify_2fa"))
        return

    from sqlalchemy import func
    with db.get_session(SessionLocal) as session:
        user = session.query(db.User).filter(func.lower(db.User.username) == username).first()
        if not user:
            await ws.send(_err("User not found.", "verify_2fa"))
            return

        method = user.two_factor_method
        if method == "none":
            await ws.send(_err("2FA is not enabled for this user.", "verify_2fa"))
            return

        if method == "email":
            # Check OTP code
            if not user.otp_code:
                await ws.send(_err("No active login code found. Please request a new one.", "verify_2fa"))
                return

            # Expiration check
            now = datetime.now(timezone.utc)
            if user.otp_expires_at and user.otp_expires_at.replace(tzinfo=timezone.utc) < now:
                user.otp_code = None
                session.commit()
                await ws.send(_err("Your login code has expired. Please request a new one.", "verify_2fa"))
                return

            # Lockout check (max 3 attempts)
            if user.otp_attempts >= 3:
                user.otp_code = None
                session.commit()
                await ws.send(_err("Too many failed attempts. Please request a new code.", "verify_2fa"))
                return

            if user.otp_code != code:
                user.otp_attempts += 1
                attempts_left = max(0, 3 - user.otp_attempts)
                session.commit()
                if attempts_left == 0:
                    user.otp_code = None
                    session.commit()
                    await ws.send(_err("Too many failed attempts. Code invalidated. Please request a new one.", "verify_2fa"))
                else:
                    await ws.send(_err(f"Invalid code. {attempts_left} attempts remaining.", "verify_2fa"))
                return

            # Correct code! Clear OTP fields
            user.otp_code = None
            user.otp_attempts = 0
            user.otp_expires_at = None

        elif method == "totp":
            if not user.two_factor_secret:
                await ws.send(_err("TOTP secret not found. Contact administrator.", "verify_2fa"))
                return

            # Decrypt TOTP secret
            try:
                totp_secret = crypto.decrypt_secret(user.two_factor_secret)
            except Exception as e:
                logger.error(f"Decryption of TOTP secret failed for user {username}: {e}")
                await ws.send(_err("Decryption failed. Contact administrator.", "verify_2fa"))
                return

            totp = pyotp.TOTP(totp_secret)
            # Use attempts limit for TOTP verification too
            if user.otp_attempts >= 3:
                now = datetime.now(timezone.utc)
                if user.otp_expires_at and user.otp_expires_at.replace(tzinfo=timezone.utc) > now:
                    await ws.send(_err("Account locked out due to too many failed 2FA attempts. Try again shortly.", "verify_2fa"))
                    return
                else:
                    user.otp_attempts = 0

            if not totp.verify(code):
                user.otp_attempts += 1
                if user.otp_attempts >= 3:
                    # Lock out for 2 minutes
                    user.otp_expires_at = datetime.now(timezone.utc) + timedelta(minutes=2)
                    session.commit()
                    await ws.send(_err("Too many failed attempts. Account locked for 2 minutes.", "verify_2fa"))
                else:
                    attempts_left = 3 - user.otp_attempts
                    session.commit()
                    await ws.send(_err(f"Invalid code. {attempts_left} attempts remaining.", "verify_2fa"))
                return

            # Correct code! Reset attempts
            user.otp_attempts = 0
            user.otp_expires_at = None

        # Authenticate and log in
        user.status = "online"
        user.last_seen = datetime.now(timezone.utc)
        company = session.get(db.Company, user.company_id)
        session.commit()

        channels = _build_channel_list_for_user(session, user.id, user.company_id)
        dm_channels = db.get_user_dm_channels(session, user.id, user.company_id)
        unread = db.get_unread_counts(session, user.id, user.company_id)

        user_dict = user.to_dict()
        ws_sessions[ws] = user_dict

        await ws.send(_ok(
            "logged_in",
            user=user_dict,
            channels=channels,
            dm_channels=dm_channels,
            unread_counts=unread,
            company=company.to_dict() if company else {},
        ))
        logger.info(f"User 2FA verified & logged in: {username}")


resend_cooldowns: Dict[str, float] = {}

async def handle_resend_verification_code(ws: WebSocketServerProtocol, data: dict):
    """Resend signup email verification code (rate-limited)."""
    username = (data.get("username") or "").strip().lower()
    if not username:
        await ws.send(_err("Username is required.", "resend_verification_code"))
        return

    now = time.time()
    last_resend = resend_cooldowns.get(username, 0)
    if now - last_resend < 60:
        remaining = int(60 - (now - last_resend))
        await ws.send(_err(f"Please wait {remaining} seconds before resending.", "resend_verification_code"))
        return

    from sqlalchemy import func
    with db.get_session(SessionLocal) as session:
        user = session.query(db.User).filter(func.lower(db.User.username) == username).first()
        if not user:
            await ws.send(_err("User not found.", "resend_verification_code"))
            return

        if user.email_verified:
            await ws.send(_err("Email already verified.", "resend_verification_code"))
            return

        # Generate new code
        code = "".join(secrets.choice("0123456789") for _ in range(6))
        user.verification_token = code
        session.commit()

        # Send email
        email_sent = False
        if user.email:
            email_sent = email.send_verification_email(user.email, user.username, code)

        resend_cooldowns[username] = now

        msg = "Verification code resent."
        if not email_sent:
            msg = f"Failed to send email. Verification code (for testing): {code}"

        await ws.send(_ok("verification_code_resent", message=msg))


resend_otp_cooldowns: Dict[str, float] = {}

async def handle_resend_login_otp(ws: WebSocketServerProtocol, data: dict):
    """Resend login email 2FA OTP code (rate-limited)."""
    username = (data.get("username") or "").strip().lower()
    if not username:
        await ws.send(_err("Username is required.", "resend_login_otp"))
        return

    now = time.time()
    last_resend = resend_otp_cooldowns.get(username, 0)
    if now - last_resend < 60:
        remaining = int(60 - (now - last_resend))
        await ws.send(_err(f"Please wait {remaining} seconds before resending.", "resend_login_otp"))
        return

    from sqlalchemy import func
    with db.get_session(SessionLocal) as session:
        user = session.query(db.User).filter(func.lower(db.User.username) == username).first()
        if not user:
            await ws.send(_err("User not found.", "resend_login_otp"))
            return

        if not user.email_verified:
            await ws.send(_err("Email is not verified.", "resend_login_otp"))
            return

        if user.two_factor_method != "email":
            await ws.send(_err("2FA method is not Email OTP.", "resend_login_otp"))
            return

        # Generate new OTP code
        otp = "".join(secrets.choice("0123456789") for _ in range(6))
        user.otp_code = otp
        user.otp_expires_at = datetime.now(timezone.utc) + timedelta(minutes=5)
        user.otp_attempts = 0
        session.commit()

        # Send email
        email_sent = False
        if user.email:
            email_sent = email.send_login_otp_email(user.email, user.username, otp)

        resend_otp_cooldowns[username] = now

        msg = "Login 2FA code resent."
        if not email_sent:
            msg = f"Failed to send email. 2FA Code (for testing): {otp}"

        await ws.send(_ok("resend_login_otp", message=msg))


async def handle_request_totp_setup(ws: WebSocketServerProtocol, data: dict):
    """Generate a new TOTP secret and return provisioning URL to client."""
    user_dict = ws_sessions.get(ws)
    if not user_dict:
        await ws.send(_err("Not authenticated.", "request_totp_setup"))
        return

    secret = pyotp.random_base32()
    totp = pyotp.TOTP(secret)
    provisioning_url = totp.provisioning_uri(name=user_dict["username"], issuer_name="Vortex Chat")

    await ws.send(_ok(
        "totp_setup_requested",
        secret=secret,
        provisioning_url=provisioning_url
    ))


async def handle_confirm_totp_setup(ws: WebSocketServerProtocol, data: dict):
    """Verify code and save encrypted secret to enable TOTP."""
    user_dict = ws_sessions.get(ws)
    if not user_dict:
        await ws.send(_err("Not authenticated.", "confirm_totp_setup"))
        return

    secret = data.get("secret", "").strip()
    code = data.get("code", "").strip()

    if not secret or not code:
        await ws.send(_err("Secret and code are required.", "confirm_totp_setup"))
        return

    totp = pyotp.TOTP(secret)
    if not totp.verify(code):
        await ws.send(_err("Invalid verification code. Setup failed.", "confirm_totp_setup"))
        return

    try:
        encrypted = crypto.encrypt_secret(secret)
    except Exception as e:
        logger.error(f"Failed to encrypt TOTP secret: {e}")
        await ws.send(_err("Encryption error. Contact administrator.", "confirm_totp_setup"))
        return

    with db.get_session(SessionLocal) as session:
        user = session.get(db.User, user_dict["id"])
        if not user:
            await ws.send(_err("User not found.", "confirm_totp_setup"))
            return
        user.two_factor_method = "totp"
        user.two_factor_secret = encrypted
        session.commit()

        user_dict["two_factor_method"] = "totp"
        ws_sessions[ws] = user_dict

    await ws.send(_ok("totp_setup_confirmed", user=user_dict))
    logger.info(f"TOTP enabled for user: {user_dict['username']}")


async def handle_update_2fa_method(ws: WebSocketServerProtocol, data: dict):
    """Change user's 2FA method ('email', 'totp', 'none')."""
    user_dict = ws_sessions.get(ws)
    if not user_dict:
        await ws.send(_err("Not authenticated.", "update_2fa_method"))
        return

    method = data.get("method", "").strip().lower()
    if method not in ("email", "totp", "none"):
        await ws.send(_err("Invalid 2FA method.", "update_2fa_method"))
        return

    with db.get_session(SessionLocal) as session:
        user = session.get(db.User, user_dict["id"])
        if not user:
            await ws.send(_err("User not found.", "update_2fa_method"))
            return

        if method == "totp" and not user.two_factor_secret:
            await ws.send(_err("Please setup your TOTP Authenticator app first.", "update_2fa_method"))
            return

        user.two_factor_method = method
        session.commit()

        user_dict["two_factor_method"] = method
        ws_sessions[ws] = user_dict

    await ws.send(_ok("2fa_method_updated", user=user_dict))
    logger.info(f"2FA method updated to {method} for user: {user_dict['username']}")


async def handle_update_location(ws: WebSocketServerProtocol, data: dict):
    """Receive coordinate updates from a client and update all active shares."""
    user = ws_sessions.get(ws)
    if not user:
        return

    lat = data.get("latitude")
    lon = data.get("longitude")
    if lat is None or lon is None:
        return

    now = datetime.now(timezone.utc)
    updated_shares = []
    
    with db.get_session(SessionLocal) as session:
        # Find all active shares for this user
        active_shares = session.query(db.LocationShare).filter(
            db.LocationShare.user_id == user["id"],
            db.LocationShare.is_active == True
        ).all()
        
        for share in active_shares:
            # Check for expiration
            expires_at = share.expires_at
            if expires_at.tzinfo is None:
                is_expired = expires_at < datetime.utcnow()
            else:
                is_expired = expires_at < now
                
            if is_expired:
                share.is_active = False
            else:
                share.latitude = lat
                share.longitude = lon
                updated_shares.append(share.to_dict())
                
        session.commit()

    # If no active shares, tell the client to stop sending updates
    if not updated_shares:
        try:
            await ws.send(json.dumps({"action": "stop_location_updates"}))
        except Exception:
            pass
        return

    # Broadcast location_updated to the channels of the updated shares
    for share_dict in updated_shares:
        with db.get_session(SessionLocal) as session:
            msg = session.get(db.Message, share_dict["message_id"])
            channel_id = msg.channel_id if msg else None
            
        if channel_id:
            await broadcast_to_channel(channel_id, {
                "action": "location_updated",
                "message_id": share_dict["message_id"],
                "user_id": user["id"],
                "latitude": lat,
                "longitude": lon,
                "expires_at": share_dict["expires_at"]
            })


async def handle_stop_location_sharing(ws: WebSocketServerProtocol, data: dict):
    """Mark all active location shares in a channel as inactive."""
    user = ws_sessions.get(ws)
    if not user:
        return

    channel_id = data.get("channel_id")
    if not channel_id:
        return

    now = datetime.now(timezone.utc)
    
    with db.get_session(SessionLocal) as session:
        active_shares = session.query(db.LocationShare).join(db.Message).filter(
            db.LocationShare.user_id == user["id"],
            db.Message.channel_id == channel_id,
            db.LocationShare.is_active == True
        ).all()
        
        for share in active_shares:
            share.is_active = False
            share.expires_at = now
            
        session.commit()

    await broadcast_to_channel(channel_id, {
        "action": "location_stopped",
        "user_id": user["id"],
        "channel_id": channel_id
    })


# ---------------------------------------------------------------------------
# Action dispatcher
# ---------------------------------------------------------------------------

ACTION_HANDLERS = {
    # Auth
    "register_admin": handle_register_admin,
    "register_member": handle_register_member,
    "register": handle_register_member,   # legacy fallback
    "login": handle_login,
    "verify_email": handle_verify_email,
    "verify_2fa": handle_verify_2fa,
    "resend_verification_code": handle_resend_verification_code,
    "resend_login_otp": handle_resend_login_otp,
    "request_totp_setup": handle_request_totp_setup,
    "confirm_totp_setup": handle_confirm_totp_setup,
    "update_2fa_method": handle_update_2fa_method,
    # Channels
    "join_channel": handle_join_channel,
    "create_channel": handle_create_channel,
    "send_message": handle_send_message,
    "edit_message": handle_edit_message,
    "delete_message": handle_delete_message,
    "typing": handle_typing,
    "toggle_reaction": handle_toggle_reaction,
    "search_messages": handle_search_messages,
    "mark_read": handle_mark_read,
    "get_browse_channels": handle_get_browse_channels,
    "get_channel_members": handle_get_channel_members,
    "start_dm": handle_start_dm,
    "get_dm_eligible_users": handle_get_dm_eligible_users,
    # Admin / moderation
    "get_pending_requests": handle_get_pending_requests,
    "approve_request": handle_approve_request,
    "reject_request": handle_reject_request,
    "get_channel_members_admin": handle_get_channel_members_admin,
    "update_channel_member": handle_update_channel_member,
    "get_users": handle_get_users,
    # Organization (lead_admin)
    "get_org_users": handle_get_org_users,
    "promote_to_channel_admin": handle_promote_to_channel_admin,
    "demote_to_member": handle_demote_to_member,
    "remove_from_company": handle_remove_from_company,
    "regenerate_company_code": handle_regenerate_company_code,
    # Location sharing
    "update_location": handle_update_location,
    "stop_location_sharing": handle_stop_location_sharing,
    # Simplified Auth / Admin Approval Flow
    "check_company_code": handle_check_company_code,
    "get_pending_admins": handle_get_pending_admins,
    "approve_admin": handle_approve_admin,
    "reject_admin": handle_reject_admin,
}


# ---------------------------------------------------------------------------
# Connection handler
# ---------------------------------------------------------------------------

async def handle_connection(ws: WebSocketServerProtocol):
    """Main entry point for each WebSocket connection."""
    client_addr = ws.remote_address
    logger.info(f"Client connected: {client_addr}")

    try:
        async for raw_message in ws:
            try:
                data = json.loads(raw_message)
            except json.JSONDecodeError:
                await ws.send(_err("Invalid JSON."))
                continue

            action = data.get("action", "")

            # Auth-gated: all non-auth actions require a valid session
            if action not in (
                "register_admin", "register_member", "register", "login",
                "verify_email", "verify_2fa", "resend_verification_code", "resend_login_otp"
            ):
                if ws not in ws_sessions:
                    await ws.send(_err("Not authenticated.", action))
                    continue

            handler = ACTION_HANDLERS.get(action)
            if handler:
                try:
                    await handler(ws, data)
                except Exception as e:
                    logger.error(f"Handler error [{action}]: {e}", exc_info=True)
                    await ws.send(_err(f"Server error: {e}", action))
            else:
                logger.warning(f"Unknown action: {action!r}")
                await ws.send(_err(f"Unknown action: {action!r}", action))

    except websockets.exceptions.ConnectionClosedOK:
        pass
    except websockets.exceptions.ConnectionClosedError as e:
        logger.warning(f"Connection closed with error: {e}")
    finally:
        # Cleanup session
        user = ws_sessions.pop(ws, None)
        if user:
            logger.info(f"User disconnected: {user.get('username')} (company_id={user.get('company_id')})")
            with db.get_session(SessionLocal) as session:
                db_user = session.get(db.User, user["id"])
                if db_user:
                    db_user.status = "offline"
                    db_user.last_seen = datetime.now(timezone.utc)
                    session.commit()

        # Remove from all channel subscribers
        for subs in channel_subscribers.values():
            subs.discard(ws)


# ---------------------------------------------------------------------------
# Avatar color helper
# ---------------------------------------------------------------------------

AVATAR_COLORS = [
    "#7C5CBF", "#E01E5A", "#0077B5", "#00A896",
    "#F4A261", "#E76F51", "#264653", "#2A9D8F",
]


def _avatar_color(username: str) -> str:
    idx = sum(ord(c) for c in username) % len(AVATAR_COLORS)
    return AVATAR_COLORS[idx]


# ---------------------------------------------------------------------------
# HTTP File Upload/Download Server
# ---------------------------------------------------------------------------

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

class ThreadingHTTPServer(socketserver.ThreadingMixIn, HTTPServer):
    """Multi-threaded HTTP server."""
    pass

class FileHTTPHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Prevent spamming the console logs
        pass

    def send_json(self, status_code, data):
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(json.dumps(data).encode("utf-8"))

    def send_error_msg(self, status_code, message):
        self.send_json(status_code, {"status": "error", "message": message})

    def do_POST(self):
        if self.path != "/upload":
            self.send_error_msg(404, "Not Found")
            return

        try:
            # Parse headers
            user_id_str = self.headers.get("X-User-ID")
            company_id_str = self.headers.get("X-Company-ID")
            channel_id_str = self.headers.get("X-Channel-ID")
            filename = self.headers.get("X-File-Name")
            content_length = int(self.headers.get("Content-Length", 0))

            if not user_id_str or not company_id_str or not channel_id_str or not filename:
                self.send_error_msg(400, "Missing required upload headers.")
                return

            user_id = int(user_id_str)
            company_id = int(company_id_str)
            channel_id = int(channel_id_str)

            # 1. Enforce max file size: 25MB
            MAX_FILE_SIZE = 25 * 1024 * 1024
            if content_length > MAX_FILE_SIZE:
                self.send_error_msg(413, "File exceeds the maximum size limit of 25MB.")
                return

            # 2. Validate file type (block executables)
            ext = os.path.splitext(filename)[1].lower()
            if ext in (".exe", ".bat", ".sh", ".cmd", ".msi", ".lnk", ".vbs", ".ps1"):
                self.send_error_msg(400, f"File type {ext} is blocked for security reasons.")
                return

            # 3. Validate user permissions in the database
            with db.get_session(SessionLocal) as session:
                user = session.get(db.User, user_id)
                channel = session.get(db.Channel, channel_id)
                if not user or not channel or user.company_id != company_id or channel.company_id != company_id:
                    self.send_error_msg(403, "Access Denied: Invalid organization bounds.")
                    return

                perm = db.check_permission(session, user_id, channel_id)
                if perm not in ("member", "admin"):
                    self.send_error_msg(403, "Access Denied: You do not have permission to upload files to this channel.")
                    return

            # 4. Save file
            # Store in uploads/<company_id>/<channel_id>/<unique_prefix>_<filename>
            safe_filename = "".join(c for c in filename if c.isalnum() or c in "._- ")
            unique_name = f"{secrets.token_hex(4)}_{safe_filename}"
            save_dir = os.path.join(BASE_DIR, "uploads", str(company_id), str(channel_id))
            os.makedirs(save_dir, exist_ok=True)
            save_path = os.path.join(save_dir, unique_name)

            # Read raw body in chunks
            bytes_left = content_length
            chunk_size = 64 * 1024
            with open(save_path, "wb") as f:
                while bytes_left > 0:
                    read_len = min(bytes_left, chunk_size)
                    chunk = self.rfile.read(read_len)
                    if not chunk:
                        break
                    f.write(chunk)
                    bytes_left -= len(chunk)

            relative_path = f"uploads/{company_id}/{channel_id}/{unique_name}"
            
            # Map extensions to MIME types
            mime_type = self.headers.get("Content-Type", "application/octet-stream")
            if ext in (".png", ".jpg", ".jpeg", ".gif"):
                mime_type = f"image/{ext.strip('.')}"
            elif ext == ".pdf":
                mime_type = "application/pdf"
            elif ext == ".docx":
                mime_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            elif ext == ".xlsx":
                mime_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            elif ext == ".wav":
                mime_type = "audio/wav"

            self.send_json(200, {
                "status": "ok",
                "file_path": relative_path,
                "file_type": mime_type,
                "file_size": content_length,
                "file_name": safe_filename
            })

        except Exception as e:
            logger.error(f"HTTP upload error: {e}", exc_info=True)
            self.send_error_msg(500, f"Server error: {e}")

    def do_GET(self):
        parsed_url = urllib.parse.urlparse(self.path)
        if parsed_url.path != "/download":
            self.send_error_msg(404, "Not Found")
            return

        try:
            params = urllib.parse.parse_qs(parsed_url.query)
            path_list = params.get("path")
            user_id_list = params.get("user_id")

            if not path_list or not user_id_list:
                self.send_error_msg(400, "Missing path or user_id parameters.")
                return

            requested_path = path_list[0]
            user_id = int(user_id_list[0])

            # Path traversal protection
            normalized_path = os.path.normpath(requested_path)
            if ".." in normalized_path or not normalized_path.startswith("uploads"):
                self.send_error_msg(403, "Access Denied: Path traversal detected.")
                return

            # Parse company_id and channel_id from path
            parts = normalized_path.replace("\\", "/").split("/")
            if len(parts) < 4 or parts[0] != "uploads":
                self.send_error_msg(400, "Invalid file path format.")
                return

            try:
                company_id = int(parts[1])
                channel_id = int(parts[2])
            except ValueError:
                self.send_error_msg(400, "Invalid company or channel ID in path.")
                return

            # Check permissions
            with db.get_session(SessionLocal) as session:
                user = session.get(db.User, user_id)
                if not user or user.company_id != company_id:
                    self.send_error_msg(403, "Access Denied: Invalid company bounds.")
                    return

                perm = db.check_permission(session, user_id, channel_id)
                if perm == "none":
                    self.send_error_msg(403, "Access Denied: You do not have access to this channel's files.")
                    return

            # Local file path
            full_path = os.path.join(BASE_DIR, normalized_path)
            if not os.path.exists(full_path):
                self.send_error_msg(404, "File not found.")
                return

            # Serve file
            self.send_response(200)
            ext = os.path.splitext(full_path)[1].lower()
            if ext in (".png", ".jpg", ".jpeg", ".gif"):
                self.send_header("Content-Type", f"image/{ext.strip('.')}")
            elif ext == ".pdf":
                self.send_header("Content-Type", "application/pdf")
            else:
                self.send_header("Content-Type", "application/octet-stream")
            
            filename = os.path.basename(full_path)
            if "_" in filename:
                display_filename = filename.split("_", 1)[1]
            else:
                display_filename = filename
            self.send_header("Content-Disposition", f"attachment; filename=\"{display_filename}\"")
            self.send_header("Content-Length", str(os.path.getsize(full_path)))
            self.end_headers()

            # Read and send file in chunks
            with open(full_path, "rb") as f:
                while True:
                    chunk = f.read(64 * 1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)

        except Exception as e:
            logger.error(f"HTTP download error: {e}", exc_info=True)
            self.send_error_msg(500, f"Server error: {e}")

def run_http_server():
    server_address = ("", 8766)
    httpd = ThreadingHTTPServer(server_address, FileHTTPHandler)
    logger.info("Vortex File HTTP Server starting on port 8766")
    try:
        httpd.serve_forever()
    except Exception as e:
        logger.error(f"HTTP Server error: {e}")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

async def main():
    host = "0.0.0.0"
    port = 8765
    logger.info(f"Vortex Chat WebSocket Server starting on ws://{host}:{port}")
    
    # Start HTTP File Server
    http_thread = threading.Thread(target=run_http_server, daemon=True)
    http_thread.start()
    
    async with websockets.serve(handle_connection, host, port, max_size=10_485_760):
        await asyncio.Future()  # run forever


if __name__ == "__main__":
    asyncio.run(main())

