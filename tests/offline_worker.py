"""Test-only worker entry: prohibit outbound sockets in this process and spawned children."""
import runpy
import socket
import sys
from pathlib import Path


def deny_network(*args, **kwargs):
    raise RuntimeError("Regression worker attempted a network connection")


socket.socket.connect = deny_network
socket.socket.connect_ex = deny_network
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).resolve().parents[1] / "worker_cli.py"), run_name="__main__")
