import subprocess
import time
import urllib.request
import urllib.parse
import json
import os
import sys

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server.database import get_session, init_database, create_company, create_user, Channel, ChannelMember, Base
import bcrypt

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
            email_verified=True
        )
        comp_a.lead_admin_id = user_a.id
        
        # Create Channel in Company A
        chan_a = Channel(company_id=comp_a.id, name="testchan", description="Test Channel")
        session.add(chan_a)
        session.flush()
        
        mem_a = ChannelMember(company_id=comp_a.id, channel_id=chan_a.id, user_id=user_a.id, role="admin", status="approved")
        session.add(mem_a)
        
        # Create Company B
        comp_b, code_b = create_company(session, "Company B")
        user_b = create_user(
            session=session,
            company_id=comp_b.id,
            username="userb",
            display_name="User B",
            password_hash=bcrypt.hashpw(b"password123", bcrypt.gensalt()).decode(),
            email="userb@test.com",
            role="lead_admin",
            email_verified=True
        )
        comp_b.lead_admin_id = user_b.id
        
        session.commit()
        
        return {
            "comp_a": comp_a.id,
            "user_a": user_a.id,
            "chan_a": chan_a.id,
            "comp_b": comp_b.id,
            "user_b": user_b.id
        }

def run_tests(ids):
    # Start server
    print("[test] Starting Vortex server...")
    server_proc = subprocess.Popen([sys.executable, "run_server.py"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    time.sleep(2)  # Wait for server to start
    
    try:
        # 1. Test upload executable (should fail)
        print("[test] Testing executable block...")
        try:
            req = urllib.request.Request(
                "http://localhost:8766/upload",
                data=b"dummy executable bytes",
                headers={
                    "X-User-ID": str(ids["user_a"]),
                    "X-Company-ID": str(ids["comp_a"]),
                    "X-Channel-ID": str(ids["chan_a"]),
                    "X-File-Name": "malicious.exe",
                    "Content-Type": "application/octet-stream"
                },
                method="POST"
            )
            with urllib.request.urlopen(req) as res:
                json.loads(res.read().decode("utf-8"))
            print("FAILED: Uploading executable succeeded, but should have been blocked.")
            sys.exit(1)
        except urllib.error.HTTPError as e:
            assert e.code == 400, f"Expected status 400, got {e.code}"
            print("PASSED: Executable upload blocked successfully with status 400.")
            
        # 2. Test upload size limit (should fail)
        print("[test] Testing size limit block...")
        try:
            req = urllib.request.Request(
                "http://localhost:8766/upload",
                data=b"dummy bytes",
                headers={
                    "X-User-ID": str(ids["user_a"]),
                    "X-Company-ID": str(ids["comp_a"]),
                    "X-Channel-ID": str(ids["chan_a"]),
                    "X-File-Name": "bigfile.txt",
                    "Content-Type": "text/plain",
                    "Content-Length": str(30 * 1024 * 1024) # lie about content length
                },
                method="POST"
            )
            with urllib.request.urlopen(req) as res:
                pass
            print("FAILED: Uploading >25MB file succeeded, but should have been blocked.")
            sys.exit(1)
        except urllib.error.HTTPError as e:
            assert e.code == 413, f"Expected status 413, got {e.code}"
            print("PASSED: Size limit blocked successfully with status 413.")
            
        # 3. Test successful upload
        print("[test] Testing successful file upload...")
        req = urllib.request.Request(
            "http://localhost:8766/upload",
            data=b"Hello, this is a test text file.",
            headers={
                "X-User-ID": str(ids["user_a"]),
                "X-Company-ID": str(ids["comp_a"]),
                "X-Channel-ID": str(ids["chan_a"]),
                "X-File-Name": "testfile.txt",
                "Content-Type": "text/plain"
            },
            method="POST"
        )
        with urllib.request.urlopen(req) as res:
            res_data = json.loads(res.read().decode("utf-8"))
            assert res_data.get("status") == "ok", "Expected status ok"
            uploaded_path = res_data.get("file_path")
            print(f"PASSED: File uploaded successfully. Saved path: {uploaded_path}")
            
        # 4. Test download isolation check (should fail for User B)
        print("[test] Testing cross-company download isolation...")
        try:
            url = f"http://localhost:8766/download?path={urllib.parse.quote(uploaded_path)}&user_id={ids['user_b']}"
            with urllib.request.urlopen(url) as res:
                pass
            print("FAILED: User B downloaded User A's file, but should have been blocked.")
            sys.exit(1)
        except urllib.error.HTTPError as e:
            assert e.code == 403, f"Expected status 403, got {e.code}"
            print("PASSED: Cross-company download blocked successfully with status 403.")
            
        # 5. Test successful download for User A
        print("[test] Testing successful download...")
        url = f"http://localhost:8766/download?path={urllib.parse.quote(uploaded_path)}&user_id={ids['user_a']}"
        with urllib.request.urlopen(url) as res:
            downloaded_bytes = res.read()
            assert downloaded_bytes == b"Hello, this is a test text file.", "File contents mismatched"
            print("PASSED: File downloaded successfully with matching contents.")
            
        # 6. Test directory traversal path check (should fail)
        print("[test] Testing path traversal block...")
        try:
            url = f"http://localhost:8766/download?path=uploads/../../run_server.py&user_id={ids['user_a']}"
            with urllib.request.urlopen(url) as res:
                pass
            print("FAILED: Path traversal succeeded, but should have been blocked.")
            sys.exit(1)
        except urllib.error.HTTPError as e:
            assert e.code == 403, f"Expected status 403, got {e.code}"
            print("PASSED: Path traversal blocked successfully with status 403.")

        print("\nALL HTTP TESTS PASSED SUCCESSFULLY!\n")
        
    finally:
        server_proc.terminate()
        server_proc.wait()

if __name__ == "__main__":
    # Remove old database first to clear state
    db_file = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "database", "chat.db")
    if os.path.exists(db_file):
        try:
            os.remove(db_file)
        except Exception:
            pass
            
    ids = setup_test_data()
    run_tests(ids)
