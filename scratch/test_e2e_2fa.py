import asyncio
import json
import sqlite3
import sys
import os
import pyotp
import websockets

# Ensure project root is in path
WORKSPACE_PATH = r"c:\Users\vidura\Desktop\real-time-chat-app"
sys.path.insert(0, WORKSPACE_PATH)

from dotenv import load_dotenv
load_dotenv(os.path.join(WORKSPACE_PATH, ".env"))

from server.crypto_utils import decrypt_secret

DB_PATH = os.path.join(WORKSPACE_PATH, "database", "chat.db")

def query_db(query, params=()):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(query, params)
    res = cursor.fetchall()
    conn.close()
    return res

async def main():
    uri = "ws://localhost:8765"
    print(f"Connecting to server at {uri}...")
    
    # Reset DB before starting to avoid duplicate key issues
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM users WHERE username='testadmin'")
    cursor.execute("DELETE FROM companies WHERE company_name='Test Company'")
    conn.commit()
    conn.close()
    
    # ----------------------------------------------------
    # 1. ADMIN REGISTRATION
    # ----------------------------------------------------
    async with websockets.connect(uri) as ws:
        register_payload = {
            "action": "register_admin",
            "username": "testadmin",
            "display_name": "Test Admin",
            "company_name": "Test Company",
            "email": "testadmin@example.com",
            "password": "password123"
        }
        print("Sending register_admin payload...")
        await ws.send(json.dumps(register_payload))
        
        response = json.loads(await ws.recv())
        print(f"Registration response: {response}")
        assert response.get("status") == "ok"
        assert response.get("action") == "registered_unverified"
        
    # Query database for verification token
    rows = query_db("SELECT verification_token, email_verified FROM users WHERE username='testadmin'")
    assert len(rows) == 1, "User not found in DB!"
    verification_token, email_verified = rows[0]
    print(f"Retrieved verification token from DB: {verification_token} (verified: {email_verified})")
    assert email_verified == 0
    assert verification_token is not None
    
    # ----------------------------------------------------
    # 2. EMAIL VERIFICATION
    # ----------------------------------------------------
    async with websockets.connect(uri) as ws:
        verify_email_payload = {
            "action": "verify_email",
            "username": "testadmin",
            "code": verification_token
        }
        print("Sending verify_email payload...")
        await ws.send(json.dumps(verify_email_payload))
        
        response = json.loads(await ws.recv())
        print(f"Email verification response: {response}")
        assert response.get("status") == "ok"
        assert response.get("action") == "registered_admin"
        
    # Check DB again
    rows = query_db("SELECT email_verified FROM users WHERE username='testadmin'")
    assert rows[0][0] == 1, "Email not marked as verified!"
    print("Email successfully marked verified in DB.")
    
    # ----------------------------------------------------
    # 3. LOGIN & EMAIL 2FA OTP
    # ----------------------------------------------------
    async with websockets.connect(uri) as ws:
        login_payload = {
            "action": "login",
            "username": "testadmin",
            "password": "password123"
        }
        print("Sending login payload (should request 2FA)...")
        await ws.send(json.dumps(login_payload))
        
        response = json.loads(await ws.recv())
        print(f"Login response: {response}")
        assert response.get("status") == "ok"
        assert response.get("action") == "login_2fa_required"
        assert response.get("method") == "email"
        
    # Query database for login OTP
    rows = query_db("SELECT otp_code FROM users WHERE username='testadmin'")
    otp_code = rows[0][0]
    print(f"Retrieved login OTP from DB: {otp_code}")
    assert otp_code is not None
    
    # ----------------------------------------------------
    # 4. VERIFY LOGIN OTP (SUCCESS)
    # ----------------------------------------------------
    async with websockets.connect(uri) as ws:
        verify_2fa_payload = {
            "action": "verify_2fa",
            "username": "testadmin",
            "code": otp_code
        }
        print("Sending verify_2fa (email OTP) payload...")
        await ws.send(json.dumps(verify_2fa_payload))
        
        response = json.loads(await ws.recv())
        print(f"Verify 2FA login response: {response}")
        assert response.get("status") == "ok"
        assert response.get("action") == "logged_in"
        
        # ----------------------------------------------------
        # 5. REQUEST TOTP SETUP
        # ----------------------------------------------------
        totp_setup_payload = {
            "action": "request_totp_setup"
        }
        print("Sending request_totp_setup payload...")
        await ws.send(json.dumps(totp_setup_payload))
        
        response = json.loads(await ws.recv())
        print(f"TOTP Setup Response: {response}")
        assert response.get("status") == "ok"
        assert response.get("action") == "totp_setup_requested"
        totp_secret = response.get("secret")
        assert totp_secret is not None
        
        # Generate TOTP code
        totp = pyotp.TOTP(totp_secret)
        totp_code = totp.now()
        print(f"Generated TOTP Code: {totp_code}")
        
        # ----------------------------------------------------
        # 6. CONFIRM TOTP SETUP
        # ----------------------------------------------------
        confirm_totp_payload = {
            "action": "confirm_totp_setup",
            "secret": totp_secret,
            "code": totp_code
        }
        print("Sending confirm_totp_setup...")
        await ws.send(json.dumps(confirm_totp_payload))
        
        response = json.loads(await ws.recv())
        print(f"Confirm TOTP response: {response}")
        assert response.get("status") == "ok"
        assert response.get("action") == "totp_setup_confirmed"
        
    # Check user model has updated TOTP state
    rows = query_db("SELECT two_factor_method, two_factor_secret FROM users WHERE username='testadmin'")
    method, encrypted_secret = rows[0]
    print(f"User 2FA Method after setup: {method}")
    assert method == "totp"
    assert encrypted_secret is not None
    decrypted_secret = decrypt_secret(encrypted_secret)
    assert decrypted_secret == totp_secret
    print("TOTP secret correctly encrypted and stored in DB.")
    
    # ----------------------------------------------------
    # 7. LOGIN WITH TOTP (SUCCESS)
    # ----------------------------------------------------
    async with websockets.connect(uri) as ws:
        login_payload = {
            "action": "login",
            "username": "testadmin",
            "password": "password123"
        }
        print("Sending login payload (should request TOTP)...")
        await ws.send(json.dumps(login_payload))
        
        response = json.loads(await ws.recv())
        print(f"Login response (TOTP mode): {response}")
        assert response.get("status") == "ok"
        assert response.get("action") == "login_2fa_required"
        assert response.get("method") == "totp"
        
        # Generate current TOTP code
        totp = pyotp.TOTP(totp_secret)
        current_totp_code = totp.now()
        
        verify_totp_payload = {
            "action": "verify_2fa",
            "username": "testadmin",
            "code": current_totp_code
        }
        print(f"Sending verify_2fa (TOTP code: {current_totp_code})...")
        await ws.send(json.dumps(verify_totp_payload))
        
        response = json.loads(await ws.recv())
        print(f"Verify 2FA TOTP response: {response}")
        assert response.get("status") == "ok"
        assert response.get("action") == "logged_in"

    # ----------------------------------------------------
    # 8. TEST 2FA LOCKOUT (3 FAILED ATTEMPTS)
    # ----------------------------------------------------
    print("Testing 2FA lockout rate limiting...")
    async with websockets.connect(uri) as ws:
        login_payload = {
            "action": "login",
            "username": "testadmin",
            "password": "password123"
        }
        await ws.send(json.dumps(login_payload))
        response = json.loads(await ws.recv())
        assert response.get("action") == "login_2fa_required"
        
        # Attempt 1 (wrong code)
        await ws.send(json.dumps({"action": "verify_2fa", "username": "testadmin", "code": "000000"}))
        response1 = json.loads(await ws.recv())
        print(f"Attempt 1: {response1}")
        assert response1.get("status") == "error"
        assert "attempts remaining" in response1.get("message")
        
        # Attempt 2 (wrong code)
        await ws.send(json.dumps({"action": "verify_2fa", "username": "testadmin", "code": "000000"}))
        response2 = json.loads(await ws.recv())
        print(f"Attempt 2: {response2}")
        assert response2.get("status") == "error"
        assert "attempts remaining" in response2.get("message")
        
        # Attempt 3 (wrong code -> lockout)
        await ws.send(json.dumps({"action": "verify_2fa", "username": "testadmin", "code": "000000"}))
        response3 = json.loads(await ws.recv())
        print(f"Attempt 3: {response3}")
        assert response3.get("status") == "error"
        assert "locked" in response3.get("message")
        
        # Attempt 4 (locked out)
        await ws.send(json.dumps({"action": "verify_2fa", "username": "testadmin", "code": "000000"}))
        response4 = json.loads(await ws.recv())
        print(f"Attempt 4 (should be locked out): {response4}")
        assert response4.get("status") == "error"
        assert "locked out" in response4.get("message")

    print("\nALL E2E 2FA TESTS PASSED SUCCESSFULLY! (OK)")

if __name__ == "__main__":
    asyncio.run(main())
