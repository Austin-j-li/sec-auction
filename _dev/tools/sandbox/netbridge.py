"""The sandbox's one route out. It runs inside the sandbox, in front of the provider's command-line tool.

    python3 -I -S netbridge.py SOCKET PORT COMMAND...

The sandbox has no network. This listens on its loopback, passes each connection through a Unix
socket to the allowlist proxy in run_model.py, runs the command and exits with its exit code.
Standard library only: the sandbox runs it without site packages.
"""
import contextlib
import signal
import socket
import subprocess
import sys
import threading


def relay(source, sink):
    """Copy bytes one way until the source closes, then pass the close on."""
    with contextlib.suppress(OSError):
        while data := source.recv(65536):
            sink.sendall(data)
    with contextlib.suppress(OSError):
        sink.shutdown(socket.SHUT_WR)


def join(client, upstream):
    """Copy bytes both ways until both sides close."""
    back = threading.Thread(target=relay, args=(upstream, client), daemon=True)
    back.start()
    relay(client, upstream)
    back.join()


def bridge(client, path):
    with client, socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as upstream:
        upstream.connect(path)
        join(client, upstream)


def serve(server, handle, *args):
    """Handle each connection in its own thread until the server closes."""
    with contextlib.suppress(OSError):
        while True:
            client, _ = server.accept()
            threading.Thread(target=handle, args=(client, *args), daemon=True).start()


def main():
    path, port, command = sys.argv[1], int(sys.argv[2]), sys.argv[3:]
    server = socket.create_server(("127.0.0.1", port))
    threading.Thread(target=serve, args=(server, bridge, path), daemon=True).start()
    # close_fds=False passes on the descriptor that carries the Claude token.
    child = subprocess.Popen(command, close_fds=False)
    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(signum, lambda received, frame: child.send_signal(received))
    code = child.wait()
    sys.exit(128 - code if code < 0 else code)


if __name__ == "__main__":
    main()
