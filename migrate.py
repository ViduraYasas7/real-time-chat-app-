"""
migrate.py - Database migration helper for Vortex Chat.

IMPORTANT: This is a DESTRUCTIVE migration. It will delete chat.db and
recreate all tables with the new multi-tenant, company-scoped schema.

Run from project root:
    python migrate.py

After running, restart the server. All users must re-register.
"""

import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from server.database import init_database

if __name__ == "__main__":
    db_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "database", "chat.db")

    # Delete old database
    if os.path.exists(db_file):
        try:
            os.remove(db_file)
            print(f"[migrate] Deleted old database: {db_file}")
        except Exception as e:
            print(f"[migrate] WARNING: Could not delete old database: {e}")
            print("         If the server is running, stop it first and re-run.")
            sys.exit(1)

    # Create all tables
    print("[migrate] Initialising database with new multi-tenant schema...")
    engine, SessionLocal = init_database()
    print(f"[migrate] Database created at: {engine.url}")

    # Verify tables
    from sqlalchemy import inspect
    inspector = inspect(engine)
    tables = inspector.get_table_names()
    print(f"[migrate] Tables created: {', '.join(sorted(tables))}")
    print()
    print("[migrate] DONE! Database is ready.")
    print()
    print("  Next steps:")
    print("  1. Start the server:  python run_server.py")
    print("  2. Start the client:  python run_client.py")
    print("  3. Click 'New Workspace' to create an Admin account.")
    print("  4. Share your 4-digit company code with team members.")
    print("  5. Team members use 'Join Workspace' with that code.")
