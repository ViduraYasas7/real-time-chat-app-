import asyncio
import json
import sqlite3
import sys
import os
import subprocess
import time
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

async def main_test():
    server_process = None
    try:
        # Reset DB before starting to avoid duplicate key issues
        print("[test] Resetting database...")
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("DELETE FROM users")
        cursor.execute("DELETE FROM companies")
        cursor.execute("DELETE FROM channels")
        conn.commit()
        conn.close()

        # Start Vortex server
        print("[test] Starting Vortex server...")
        server_process = subprocess.Popen(
            [sys.executable, os.path.join(WORKSPACE_PATH, "run_server.py")],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL
        )
        time.sleep(2)  # Wait for server to bind

        uri = "ws://localhost:8765"
        print(f"[test] Connecting to server at {uri}...")

        # ----------------------------------------------------
        # 1. REGISTER NEW WORKSPACE (LEAD ADMIN)
        # ----------------------------------------------------
        async with websockets.connect(uri) as ws:
            payload = {
                "action": "register_admin",
                "username": "founder",
                "display_name": "The Founder",
                "email": "founder@acme.com",
                "password": "password123",
                "company_code": "",  # Blank code -> new company
                "company_name": "Acme Corp"
            }
            print("[test] Sending register_admin (founder)...")
            await ws.send(json.dumps(payload))
            res = json.loads(await ws.recv())
            assert res.get("status") == "ok", f"Expected ok, got: {res}"
            assert res.get("action") == "registered_admin"
            company_code = res.get("company_code")
            print(f"PASSED: Lead Admin registered Acme Corp. Code is: {company_code}")

        # ----------------------------------------------------
        # 2. REGISTER MEMBER
        # ----------------------------------------------------
        async with websockets.connect(uri) as ws:
            payload = {
                "action": "register_member",
                "username": "member1",
                "display_name": "Member One",
                "email": "member1@acme.com",
                "password": "password123",
                "company_code": company_code
            }
            print("[test] Sending register_member...")
            await ws.send(json.dumps(payload))
            res = json.loads(await ws.recv())
            assert res.get("status") == "ok", f"Expected ok, got: {res}"
            assert res.get("action") == "registered_member"
            print("PASSED: Member One registered and logged in successfully.")

        # ----------------------------------------------------
        # 3. REGISTER PENDING CHANNEL ADMIN
        # ----------------------------------------------------
        async with websockets.connect(uri) as ws:
            payload = {
                "action": "register_admin",
                "username": "admin2",
                "display_name": "Admin Two",
                "email": "admin2@acme.com",
                "password": "password123",
                "company_code": company_code,
                "department": "Engineering",
                "job_title": "Manager"
            }
            print("[test] Sending register_admin (pending)...")
            await ws.send(json.dumps(payload))
            res = json.loads(await ws.recv())
            assert res.get("status") == "ok", f"Expected ok, got: {res}"
            assert res.get("action") == "registered_admin_pending"
            print("PASSED: Admin Two registered with role='channel_admin' and status='pending'.")

        # ----------------------------------------------------
        # 4. ATTEMPT LOGIN WITH PENDING ADMIN (SHOULD BE BLOCKED)
        # ----------------------------------------------------
        async with websockets.connect(uri) as ws:
            payload = {
                "action": "login",
                "username": "admin2",
                "password": "password123"
            }
            print("[test] Attempting login with pending admin...")
            await ws.send(json.dumps(payload))
            res = json.loads(await ws.recv())
            assert res.get("status") == "error"
            assert "pending approval" in res.get("message")
            print("PASSED: Login correctly blocked for pending admin.")

        # ----------------------------------------------------
        # 5. LEAD ADMIN RETRIEVES PENDING ADMINS list
        # ----------------------------------------------------
        async with websockets.connect(uri) as ws:
            # Login founder
            await ws.send(json.dumps({"action": "login", "username": "founder", "password": "password123"}))
            res = json.loads(await ws.recv())
            assert res.get("status") == "ok"
            channels = res.get("channels", [])
            chan_id = channels[0]["id"] if channels else 1

            # Request pending admins list
            await ws.send(json.dumps({"action": "get_pending_admins"}))
            res = json.loads(await ws.recv())
            assert res.get("status") == "ok"
            admins = res.get("admins", [])
            assert len(admins) == 1
            pending_adm = admins[0]
            assert pending_adm["username"] == "admin2"
            assert pending_adm["department"] == "Engineering"
            assert pending_adm["job_title"] == "Manager"
            print("PASSED: Lead admin retrieved correct pending admin list.")

            # ----------------------------------------------------
            # 6. APPROVE PENDING ADMIN WITH CHANNELS
            # ----------------------------------------------------
            payload = {
                "action": "approve_admin",
                "target_user_id": pending_adm["id"],
                "channel_ids": [chan_id]
            }
            print(f"[test] Approving Admin Two for channel {chan_id}...")
            await ws.send(json.dumps(payload))
            res = json.loads(await ws.recv())
            assert res.get("status") == "ok"
            print("PASSED: Admin Two approved by Lead Admin.")

        # ----------------------------------------------------
        # 7. ATTEMPT LOGIN WITH APPROVED ADMIN (SHOULD SUCCEED)
        # ----------------------------------------------------
        async with websockets.connect(uri) as ws:
            payload = {
                "action": "login",
                "username": "admin2",
                "password": "password123"
            }
            print("[test] Attempting login with approved admin...")
            await ws.send(json.dumps(payload))
            res = json.loads(await ws.recv())
            assert res.get("status") == "ok", f"Expected login success, got: {res}"
            assert res.get("action") == "logged_in"
            user = res.get("user", {})
            assert user.get("role") == "channel_admin"
            assert chan_id in user.get("admin_channel_ids", [])
            print("PASSED: Login succeeded for approved admin with assigned channels.")

        # ----------------------------------------------------
        # 8. REJECT PENDING ADMIN
        # ----------------------------------------------------
        # Register a third admin as pending
        async with websockets.connect(uri) as ws:
            payload = {
                "action": "register_admin",
                "username": "admin3",
                "display_name": "Admin Three",
                "email": "admin3@acme.com",
                "password": "password123",
                "company_code": company_code,
                "department": "Sales",
                "job_title": "Lead"
            }
            print("[test] Registering Admin Three (pending)...")
            await ws.send(json.dumps(payload))
            res = json.loads(await ws.recv())
            assert res.get("status") == "ok"

        # Founder rejects Admin Three
        async with websockets.connect(uri) as ws:
            await ws.send(json.dumps({"action": "login", "username": "founder", "password": "password123"}))
            await ws.recv() # logged_in

            await ws.send(json.dumps({"action": "get_pending_admins"}))
            res = json.loads(await ws.recv())
            admins = res.get("admins", [])
            pending_adm3 = [a for a in admins if a["username"] == "admin3"][0]

            payload = {
                "action": "reject_admin",
                "target_user_id": pending_adm3["id"],
                "reason": "Not authorized."
            }
            print("[test] Rejecting Admin Three...")
            await ws.send(json.dumps(payload))
            res = json.loads(await ws.recv())
            assert res.get("status") == "ok"
            print("PASSED: Admin Three rejected by Lead Admin.")

        # Attempt login as rejected admin
        async with websockets.connect(uri) as ws:
            payload = {
                "action": "login",
                "username": "admin3",
                "password": "password123"
            }
            print("[test] Attempting login with rejected admin...")
            await ws.send(json.dumps(payload))
            res = json.loads(await ws.recv())
            assert res.get("status") == "error"
            assert "rejected" in res.get("message")
            assert "Not authorized." in res.get("message")
            print("PASSED: Login blocked for rejected admin with explanation reason.")

        print("\nALL SIMPLIFIED AUTH & ADMIN APPROVAL TESTS PASSED SUCCESSFULLY! [OK]\n")

    except Exception as e:
        print(f"\nTEST FAILED: {e}\n")
        import traceback
        traceback.print_exc()
        sys.exit(1)
    finally:
        if server_process:
            server_process.terminate()
            server_process.wait()
            print("[test] Server terminated.")

if __name__ == "__main__":
    asyncio.run(main_test())
