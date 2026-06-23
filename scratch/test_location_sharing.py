import subprocess
import time
import json
import os
import sys
import sqlite3
import asyncio
import bcrypt
import websockets

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server.database import get_session, init_database, create_company, create_user, Channel, ChannelMember, Base

# Setup database entities directly for testing
engine, SessionLocal = init_database()
Base.metadata.drop_all(bind=engine)
Base.metadata.create_all(bind=engine)

def setup_test_data():
    with get_session(SessionLocal) as session:
        # Create Company A
        comp_a, code_a = create_company(session, "Company A")
        user_a = create_user(
            session=session,
            company_id=comp_a.id,
            username="usera",
            display_name="User A",
            password_hash=bcrypt.hashpw(b"password123", bcrypt.gensalt()).decode(),
            email="usera@test.com",
            role="lead_admin",
            email_verified=True,
            two_factor_method="none"
        )
        comp_a.lead_admin_id = user_a.id
        
        # Create Channel in Company A
        chan_a = Channel(company_id=comp_a.id, name="general", description="General discussions")
        session.add(chan_a)
        session.flush()
        
        mem_a = ChannelMember(company_id=comp_a.id, channel_id=chan_a.id, user_id=user_a.id, role="admin", status="approved")
        session.add(mem_a)
        session.commit()
        
        return {
            "comp_a": comp_a.id,
            "user_a": user_a.id,
            "chan_a": chan_a.id,
            "username_a": "usera"
        }

async def run_ws_tests(ids):
    uri = "ws://localhost:8765"
    print("[test] Connecting to server at ws://localhost:8765...")
    
    # Connect client A
    async with websockets.connect(uri) as ws_a:
        # Login A
        await ws_a.send(json.dumps({
            "action": "login",
            "username": "usera",
            "password": "password123"
        }))
        res = json.loads(await ws_a.recv())
        assert res.get("status") == "ok", f"Login failed: {res}"
        print("PASSED: User A logged in successfully.")
        
        # Join Channel A
        await ws_a.send(json.dumps({
            "action": "join_channel",
            "channel_id": ids["chan_a"]
        }))
        # Consume responses
        while True:
            evt = json.loads(await ws_a.recv())
            if evt.get("action") == "joined_channel":
                break

        print("PASSED: User A joined channel.")

        # 1. Share live location for 15 minutes
        print("[test] Initiating location sharing for 15 min...")
        await ws_a.send(json.dumps({
            "action": "send_message",
            "channel_id": ids["chan_a"],
            "content": "📍 Shared live location",
            "message_type": "location",
            "duration_minutes": 15,
            "latitude": 6.9318,
            "longitude": 79.8863
        }))
        
        # Expect message broadcast
        evt = json.loads(await ws_a.recv())
        assert evt.get("action") == "new_message", f"Expected new_message, got {evt}"
        msg = evt["message"]
        assert msg["message_type"] == "location"
        assert msg["location_share"] is not None
        assert msg["location_share"]["latitude"] == 6.9318
        assert msg["location_share"]["is_active"] is True
        msg_id = msg["id"]
        print("PASSED: Location share message sent and broadcasted.")

        # Verify database record
        db_file = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "database", "chat.db")
        conn = sqlite3.connect(db_file)
        cursor = conn.cursor()
        cursor.execute("SELECT latitude, longitude, is_active FROM location_shares WHERE message_id=?", (msg_id,))
        row = cursor.fetchone()
        assert row is not None
        assert abs(row[0] - 6.9318) < 0.0001
        assert row[2] == 1
        conn.close()
        print("PASSED: Database record matches coordinates and active state.")

        # 2. Update coordinates
        print("[test] Sending location coordinate update...")
        await ws_a.send(json.dumps({
            "action": "update_location",
            "latitude": 6.9320,
            "longitude": 79.8865
        }))
        
        # Expect location_updated broadcast
        evt = json.loads(await ws_a.recv())
        assert evt.get("action") == "location_updated", f"Expected location_updated, got {evt}"
        assert evt["message_id"] == msg_id
        assert evt["latitude"] == 6.9320
        assert evt["longitude"] == 79.8865
        print("PASSED: Location coordinate update broadcasted successfully.")

        # Verify database coordinates updated
        conn = sqlite3.connect(db_file)
        cursor = conn.cursor()
        cursor.execute("SELECT latitude, longitude FROM location_shares WHERE message_id=?", (msg_id,))
        row = cursor.fetchone()
        assert abs(row[0] - 6.9320) < 0.0001
        conn.close()
        print("PASSED: Coordinates successfully updated in DB.")

        # 3. Stop location sharing
        print("[test] Stopping location sharing...")
        await ws_a.send(json.dumps({
            "action": "stop_location_sharing",
            "channel_id": ids["chan_a"]
        }))
        
        # Expect location_stopped broadcast
        evt = json.loads(await ws_a.recv())
        assert evt.get("action") == "location_stopped", f"Expected location_stopped, got {evt}"
        assert evt["user_id"] == ids["user_a"]
        print("PASSED: Location stop broadcasted successfully.")

        # Verify database record is inactive
        conn = sqlite3.connect(db_file)
        cursor = conn.cursor()
        cursor.execute("SELECT is_active FROM location_shares WHERE message_id=?", (msg_id,))
        row = cursor.fetchone()
        assert row[0] == 0
        conn.close()
        print("PASSED: Location share flagged inactive in DB.")

        # 4. Verify expiration behavior
        print("[test] Initiating already-expired location share (-1 min)...")
        await ws_a.send(json.dumps({
            "action": "send_message",
            "channel_id": ids["chan_a"],
            "content": "📍 Shared live location",
            "message_type": "location",
            "duration_minutes": -1, # expired
            "latitude": 6.9000,
            "longitude": 79.8000
        }))
        
        # Consume new_message
        evt = json.loads(await ws_a.recv())
        expired_msg_id = evt["message"]["id"]
        
        # Send coordinate update (should reject/stop updates)
        print("[test] Attempting coordinate update on expired share...")
        await ws_a.send(json.dumps({
            "action": "update_location",
            "latitude": 6.9010,
            "longitude": 79.8010
        }))
        
        # Expect stop_location_updates reply
        evt = json.loads(await ws_a.recv())
        assert evt.get("action") == "stop_location_updates", f"Expected stop_location_updates, got {evt}"
        print("PASSED: Expired update rejected and returned stop_location_updates event.")

        # Verify database record is inactive
        conn = sqlite3.connect(db_file)
        cursor = conn.cursor()
        cursor.execute("SELECT is_active FROM location_shares WHERE message_id=?", (expired_msg_id,))
        row = cursor.fetchone()
        assert row[0] == 0
        conn.close()
        print("PASSED: Expired share correctly flagged inactive in DB.")

def main_test():
    ids = setup_test_data()
    
    # Start server
    print("[test] Starting Vortex server...")
    server_proc = subprocess.Popen([sys.executable, "run_server.py"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(2)  # Wait for server to start
    
    try:
        asyncio.run(run_ws_tests(ids))
        print("\nALL LOCATION SHARING TESTS PASSED SUCCESSFULLY!\n")
    finally:
        server_proc.terminate()
        server_proc.wait()

if __name__ == "__main__":
    main_test()
