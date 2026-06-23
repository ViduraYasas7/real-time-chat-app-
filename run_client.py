"""
run_client.py - Convenience launcher for the Vortex Chat GUI client.
Run this script from the project root: python run_client.py
"""

import sys
import os

# Ensure project root is on the path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from client.app import main

if __name__ == "__main__":
    main()
