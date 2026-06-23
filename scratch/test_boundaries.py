import asyncio
import json
import sqlite3
import sys
import os
import websockets

WORKSPACE_PATH = r"c:\Users\vidura\Desktop\real-time-chat-app"
sys.path.insert(0, WORKSPACE_PATH)

DB_PATH = os.path.join(WORKSPACE_PATH, "database", "chat.db")

def query_db(query, params=()):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(query, params)
    res = cursor.fetchall()
    conn.close()
    return res

def execute_db(query, params=()):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(query, params)
    conn.commit()
    conn.close()

async def register_and_verify(uri, username, display_name, email, password, is_admin=False, company_name=None, company_code=None):
    async with websockets.connect(uri) as ws:
        if is_admin:
            payload = {
                "action": "register_admin",
                "username": username,
                "display_name": display_name,
                "company_name": company_name,
                "email": email,
                "password": password
            }
        else:
            payload = {
                "action": "register_member",
                "username": username,
                "display_name": display_name,
                "company_code": company_code,
                "email": email,
                "password": password
            }
        await ws.send(json.dumps(payload))
        response = json.loads(await ws.recv())
        assert response.get("status") == "ok", f"Registration failed: {response}"
        
    # Get verification token from DB
    rows = query_db("SELECT verification_token FROM users WHERE username=?", (username,))
    token = rows[0][0]
    
    # Verify email
    async with websockets.connect(uri) as ws:
        payload = {
            "action": "verify_email",
            "username": username,
            "code": token
        }
        await ws.send(json.dumps(payload))
        response = json.loads(await ws.recv())
        assert response.get("status") == "ok", f"Verification failed: {response}"

async def connect_and_login(uri, username, password):
    ws = await websockets.connect(uri)
    try:
        # Send login
        await ws.send(json.dumps({
            "action": "login",
            "username": username,
            "password": password
        }))
        response = json.loads(await ws.recv())
        assert response.get("status") == "ok", f"Login stage 1 failed for {username}: {response}"
        
        # Get OTP from DB
        rows = query_db("SELECT otp_code FROM users WHERE username=?", (username,))
        otp = rows[0][0]
        
        # Verify 2FA
        await ws.send(json.dumps({
            "action": "verify_2fa",
            "username": username,
            "code": otp
        }))
        response = json.loads(await ws.recv())
        assert response.get("status") == "ok", f"Login 2FA failed for {username}: {response}"
        return ws
    except Exception as e:
        await ws.close()
        raise e

async def main():
    uri = "ws://localhost:8765"
    print(f"Connecting to server at {uri}...")
    
    # Cleanup previous test data to prevent unique constraints or leftover channel conflicts
    execute_db("DELETE FROM users WHERE username LIKE 'b_%'")
    execute_db("DELETE FROM channel_members WHERE channel_id IN (SELECT id FROM channels WHERE name LIKE 'b-%')")
    execute_db("DELETE FROM channels WHERE name LIKE 'b-%'")
    execute_db("DELETE FROM companies WHERE company_name='Boundary Company'")
    
    # 1. Register lead admin
    print("Registering Lead Admin...")
    await register_and_verify(
        uri, "b_admin", "Boundary Admin", "b_admin@example.com", "password123",
        is_admin=True, company_name="Boundary Company"
    )
    
    # Retrieve the company code generated for Boundary Company
    rows = query_db("SELECT company_code, id FROM companies WHERE company_name='Boundary Company'")
    comp_code, company_id = rows[0]
    print(f"Company created. Code: {comp_code}, ID: {company_id}")
    
    # Register member 1, 2, 3
    print("Registering Member 1, 2, and 3...")
    await register_and_verify(uri, "b_mem1", "Member One", "b_mem1@example.com", "password123", company_code=comp_code)
    await register_and_verify(uri, "b_mem2", "Member Two", "b_mem2@example.com", "password123", company_code=comp_code)
    await register_and_verify(uri, "b_mem3", "Member Three", "b_mem3@example.com", "password123", company_code=comp_code)
    
    # Register a channel admin
    print("Registering Channel Admin...")
    await register_and_verify(uri, "b_chadmin", "Channel Admin User", "b_chadmin@example.com", "password123", company_code=comp_code)
    
    # Update b_chadmin role to 'channel_admin' in DB manually to simulate proper setup
    execute_db("UPDATE users SET role='channel_admin' WHERE username='b_chadmin'")
    
    # Connect and log in the Admin user to create channels
    ws_admin = await connect_and_login(uri, "b_admin", "password123")
    print("Lead Admin logged in.")
    
    # Get user IDs
    users_dict = {row[0]: row[1] for row in query_db("SELECT username, id FROM users WHERE username LIKE 'b_%'")}
    id_admin = users_dict["b_admin"]
    id_mem1 = users_dict["b_mem1"]
    id_mem2 = users_dict["b_mem2"]
    id_mem3 = users_dict["b_mem3"]
    id_chadmin = users_dict["b_chadmin"]
    
    # ----------------------------------------------------
    # 2. CREATE CHANNELS & MEMBERSHIPS
    # ----------------------------------------------------
    # Create Channel A
    await ws_admin.send(json.dumps({"action": "create_channel", "name": "b-channel-a", "description": "Channel A", "is_private": False}))
    ch_a_id = None
    while True:
        resp = json.loads(await ws_admin.recv())
        if resp.get("status") == "error":
            raise RuntimeError(f"Server error creating Channel A: {resp.get('message')}")
        if resp.get("action") == "channel_created" and resp.get("channel", {}).get("name") == "b-channel-a":
            ch_a_id = resp["channel"]["id"]
            break
    
    # Create Channel B
    await ws_admin.send(json.dumps({"action": "create_channel", "name": "b-channel-b", "description": "Channel B", "is_private": False}))
    ch_b_id = None
    while True:
        resp = json.loads(await ws_admin.recv())
        if resp.get("status") == "error":
            raise RuntimeError(f"Server error creating Channel B: {resp.get('message')}")
        if resp.get("action") == "channel_created" and resp.get("channel", {}).get("name") == "b-channel-b":
            ch_b_id = resp["channel"]["id"]
            break
        
    print(f"Created Channel A (ID: {ch_a_id}) and Channel B (ID: {ch_b_id}).")
    
    # De-associate Lead Admin (b_admin) from the created channels so they do not share any channels with members
    execute_db("DELETE FROM channel_members WHERE user_id = ?", (id_admin,))
    
    # Associate chadmin as admin for Channel A and Channel B
    # Let's insert into the JSON field of user b_chadmin: admin_channel_ids = [ch_a_id, ch_b_id]
    execute_db("UPDATE users SET admin_channel_ids=? WHERE id=?", (json.dumps([ch_a_id, ch_b_id]), id_chadmin))
    
    # Add memberships:
    # member1 and member2 are approved in Channel A
    # member3 is approved in Channel B
    # Let's do this directly in DB to guarantee approved state
    execute_db("INSERT INTO channel_members (channel_id, user_id, status, role, company_id) VALUES (?, ?, 'approved', 'member', ?)", (ch_a_id, id_mem1, company_id))
    execute_db("INSERT INTO channel_members (channel_id, user_id, status, role, company_id) VALUES (?, ?, 'approved', 'member', ?)", (ch_a_id, id_mem2, company_id))
    execute_db("INSERT INTO channel_members (channel_id, user_id, status, role, company_id) VALUES (?, ?, 'approved', 'member', ?)", (ch_b_id, id_mem3, company_id))
    
    # Connect and log in all other users
    ws_mem1 = await connect_and_login(uri, "b_mem1", "password123")
    ws_mem2 = await connect_and_login(uri, "b_mem2", "password123")
    ws_mem3 = await connect_and_login(uri, "b_mem3", "password123")
    ws_chadmin = await connect_and_login(uri, "b_chadmin", "password123")
    print("All other users logged in and connections maintained.")
    
    # ----------------------------------------------------
    # 3. VERIFY messaging boundaries
    # ----------------------------------------------------
    print("\n--- Verifying Channel Messaging Boundaries ---")
    
    # Join the channel first to subscribe to broadcasts
    await ws_mem1.send(json.dumps({"action": "join_channel", "channel_id": ch_a_id}))
    while True:
        msg = json.loads(await ws_mem1.recv())
        if msg.get("status") == "error":
            raise RuntimeError(f"Server error joining Channel A: {msg.get('message')}")
        if msg.get("action") == "joined_channel" and msg.get("channel", {}).get("id") == ch_a_id:
            break

    # member1 tries to message in Channel A (approved -> should succeed)
    await ws_mem1.send(json.dumps({"action": "send_message", "channel_id": ch_a_id, "content": "Hello A"}))
    resp = None
    while True:
        msg = json.loads(await ws_mem1.recv())
        if msg.get("status") == "error":
            raise RuntimeError(f"Server error sending to Channel A: {msg.get('message')}")
        if msg.get("action") == "new_message" and msg.get("message", {}).get("channel_id") == ch_a_id:
            resp = msg
            break
    print(f"Member 1 send in Channel A response: {resp}")
    assert resp is not None
        
    # member1 tries to message in Channel B (not approved -> should fail / submit access request)
    await ws_mem1.send(json.dumps({"action": "send_message", "channel_id": ch_b_id, "content": "Hello B"}))
    resp = json.loads(await ws_mem1.recv())
    print(f"Member 1 send in Channel B response: {resp}")
    assert resp.get("status") == "error", "Expected failure sending to unapproved channel!"
    assert "access" in resp.get("message").lower(), f"Unexpected error message: {resp}"
    
    # ----------------------------------------------------
    # 4. VERIFY DM eligibility lists (get_dm_eligible_users)
    # ----------------------------------------------------
    print("\n--- Verifying DM Eligibility List ---")
    
    # Member 1 should see Member 2 (shared channel) and Channel Admin (admin of their channel)
    # Member 1 should NOT see Member 3 or Lead Admin (since Lead Admin shares no channels with them now)
    await ws_mem1.send(json.dumps({"action": "get_dm_eligible_users"}))
    resp = None
    while True:
        msg = json.loads(await ws_mem1.recv())
        if msg.get("status") == "error":
            raise RuntimeError(f"Server error get_dm_eligible_users for member 1: {msg.get('message')}")
        if msg.get("action") == "dm_eligible_users":
            resp = msg
            break
    print(f"Member 1 DM eligible users response: {resp}")
    assert resp is not None
    users_list = resp.get("users", [])
    usernames = {u["username"] for u in users_list}
    print(f"Member 1 eligible usernames: {usernames}")
    assert "b_mem2" in usernames, "Member 2 should be eligible (shares Channel A)"
    assert "b_chadmin" in usernames, "Channel Admin should be eligible (admin of Channel A)"
    assert "b_mem3" not in usernames, "Member 3 should NOT be eligible (no shared channel)"
    assert "b_admin" not in usernames, "Lead Admin should NOT be eligible (no shared channel)"

    # Channel Admin should see ALL other users in the company (except themselves)
    await ws_chadmin.send(json.dumps({"action": "get_dm_eligible_users"}))
    resp = None
    while True:
        msg = json.loads(await ws_chadmin.recv())
        if msg.get("status") == "error":
            raise RuntimeError(f"Server error get_dm_eligible_users for chadmin: {msg.get('message')}")
        if msg.get("action") == "dm_eligible_users":
            resp = msg
            break
    users_list = resp.get("users", [])
    usernames = {u["username"] for u in users_list}
    print(f"Channel Admin eligible usernames: {usernames}")
    assert "b_admin" in usernames
    assert "b_mem1" in usernames
    assert "b_mem2" in usernames
    assert "b_mem3" in usernames
    assert "b_chadmin" not in usernames
        
    # Lead Admin should see ALL other users in the company (except themselves)
    await ws_admin.send(json.dumps({"action": "get_dm_eligible_users"}))
    resp = None
    while True:
        msg = json.loads(await ws_admin.recv())
        if msg.get("status") == "error":
            raise RuntimeError(f"Server error get_dm_eligible_users for admin: {msg.get('message')}")
        if msg.get("action") == "dm_eligible_users":
            resp = msg
            break
    users_list = resp.get("users", [])
    usernames = {u["username"] for u in users_list}
    print(f"Lead Admin eligible usernames: {usernames}")
    assert "b_chadmin" in usernames
    assert "b_mem1" in usernames
    assert "b_mem2" in usernames
    assert "b_mem3" in usernames
    assert "b_admin" not in usernames

    # ----------------------------------------------------
    # 5. VERIFY DM start restrictions (start_dm server-side checks)
    # ----------------------------------------------------
    print("\n--- Verifying DM Start Server Restrictions ---")
    
    # Member 1 starts DM with Member 2 (eligible -> should succeed)
    await ws_mem1.send(json.dumps({"action": "start_dm", "target_user_id": id_mem2}))
    resp = None
    while True:
        msg = json.loads(await ws_mem1.recv())
        if msg.get("action") == "dm_started" or msg.get("status") == "error":
            resp = msg
            break
    print(f"Member 1 DM start with Member 2 response: {resp}")
    assert resp.get("action") == "dm_started" or resp.get("status") == "ok", f"Expected success: {resp}"
    
    # Member 1 starts DM with Member 3 (ineligible -> should fail)
    await ws_mem1.send(json.dumps({"action": "start_dm", "target_user_id": id_mem3}))
    resp = None
    while True:
        msg = json.loads(await ws_mem1.recv())
        if msg.get("action") == "dm_started" or msg.get("status") == "error":
            resp = msg
            break
    print(f"Member 1 DM start with Member 3 response: {resp}")
    assert resp.get("status") == "error"
    assert "denied" in resp.get("message").lower(), f"Unexpected error message: {resp}"
    
    # Lead Admin starts DM with Member 3 (admin bypass -> should succeed)
    await ws_admin.send(json.dumps({"action": "start_dm", "target_user_id": id_mem3}))
    resp = None
    while True:
        msg = json.loads(await ws_admin.recv())
        if msg.get("action") == "dm_started" or msg.get("status") == "error":
            resp = msg
            break
    print(f"Lead Admin DM start with Member 3 response: {resp}")
    assert resp.get("action") == "dm_started" or resp.get("status") == "ok", f"Expected success: {resp}"

    # Cleanup open connections
    await ws_admin.close()
    await ws_mem1.close()
    await ws_mem2.close()
    await ws_mem3.close()
    await ws_chadmin.close()
    print("\nALL BOUNDARY SCAFFOLDING TESTS PASSED SUCCESSFULLY! [OK]")

if __name__ == "__main__":
    asyncio.run(main())
