"""Dual-stack (IPv4 + IPv6) Uvicorn entrypoint for container/private-network environments."""

import os
import socket

import uvicorn


def _bind_socket(family: int, address: str, port: int) -> socket.socket:
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if family == socket.AF_INET6:
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
    sock.bind((address, port))
    return sock


def main() -> None:
    port = int(os.environ.get("API_PORT", "8000"))
    sockets = [_bind_socket(socket.AF_INET, "0.0.0.0", port)]
    try:
        sockets.append(_bind_socket(socket.AF_INET6, "::", port))
    except OSError:
        # IPv6 may be disabled in local IPv4-only Docker environments.
        pass

    config = uvicorn.Config("main:app", host="0.0.0.0", port=port)
    uvicorn.Server(config).run(sockets=sockets)


if __name__ == "__main__":
    main()
