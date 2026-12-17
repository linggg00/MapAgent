from __future__ import annotations

import getpass
import logging
import select
import socket
import socketserver
import sys
import threading
from pathlib import Path


RUNTIME = Path(__file__).resolve().parents[1] / "runtime"
DEPENDENCIES = RUNTIME / "tunnel_dependencies"
KNOWN_HOSTS = RUNTIME / "autodl_known_hosts"
SSH_HOST = "connect.bjb3.seetacloud.com"
SSH_PORT = 34463
LOCAL_HOST = "127.0.0.1"
MODEL_PORT = 8008
MODEL_ADDRESS = (LOCAL_HOST, MODEL_PORT)
CHANNEL_TIMEOUT = 5.0
logger = logging.getLogger("model_tunnel")

if DEPENDENCIES.is_dir():
    sys.path.insert(0, str(DEPENDENCIES))

import paramiko


def connect_ssh(password: str) -> paramiko.SSHClient:
    client = paramiko.SSHClient()
    try:
        client.load_host_keys(str(KNOWN_HOSTS))
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
        client.connect(
            hostname=SSH_HOST,
            port=SSH_PORT,
            username="root",
            password=password,
            allow_agent=False,
            look_for_keys=False,
            timeout=8.0,
            banner_timeout=8.0,
            auth_timeout=8.0,
        )
        transport = client.get_transport()
        if transport is None:
            raise paramiko.SSHException("SSH transport was not established")
        transport.set_keepalive(15)
        logger.info("Connected to AutoDL over SSH")
        return client
    except Exception:
        client.close()
        raise


class ModelTunnel:
    def __init__(self, password: str) -> None:
        self._password = password
        self._client: paramiko.SSHClient | None = None
        self._lock = threading.Lock()

    def connect(self) -> tuple[paramiko.SSHClient, paramiko.Transport]:
        with self._lock:
            if self._client is not None:
                transport = self._client.get_transport()
                if transport is not None and transport.is_active():
                    return self._client, transport
                self._client.close()
                self._client = None
            self._client = connect_ssh(self._password)
            return self._client, self._client.get_transport()

    def open_channel(self, local_peer: tuple[str, int]) -> paramiko.Channel:
        for attempt in range(2):
            client, transport = self.connect()
            try:
                return transport.open_channel("direct-tcpip", MODEL_ADDRESS, local_peer, timeout=CHANNEL_TIMEOUT)
            except paramiko.ChannelException:
                raise
            except (EOFError, OSError, paramiko.SSHException):
                with self._lock:
                    if self._client is client:
                        client.close()
                        self._client = None
                if attempt:
                    raise
                logger.info("SSH session interrupted. Reconnecting for this request.")

    def close(self) -> None:
        with self._lock:
            if self._client is not None:
                self._client.close()
                self._client = None
            self._password = ""


class ForwardHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        try:
            channel = self.server.tunnel.open_channel(self.client_address)
        except (EOFError, OSError, paramiko.SSHException) as error:
            logger.warning("Could not open the model connection (%s)", type(error).__name__)
            try:
                self.request.sendall(
                    b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                )
            except OSError:
                pass
            return

        with channel:
            channel.settimeout(30.0)
            local = self.request
            readers = [local, channel]
            try:
                while readers:
                    ready, _, _ = select.select(readers, [], [])
                    for source in ready:
                        data = source.recv(65536)
                        if source is local:
                            if data:
                                channel.sendall(data)
                            else:
                                channel.shutdown_write()
                                readers.remove(source)
                        elif data:
                            local.sendall(data)
                        else:
                            local.shutdown(socket.SHUT_WR)
                            readers.remove(source)
            except (EOFError, OSError, paramiko.SSHException):
                return


class ForwardServer(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, tunnel: ModelTunnel, port: int = MODEL_PORT) -> None:
        self.tunnel = tunnel
        super().__init__((LOCAL_HOST, port), ForwardHandler)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if not sys.stdin.isatty():
        logger.error("Open this helper in a terminal to enter your AutoDL password.")
        return 1
    if not KNOWN_HOSTS.is_file():
        logger.error("The project's verified AutoDL host key file is missing.")
        return 1
    tunnel = ModelTunnel(getpass.getpass("AutoDL SSH password: "))
    try:
        with ForwardServer(tunnel) as server:
            tunnel.connect()
            logger.info("Model tunnel ready at http://127.0.0.1:8008/v1. Keep this window open.")
            server.serve_forever()
    except KeyboardInterrupt:
        return 0
    except (EOFError, OSError, paramiko.SSHException) as error:
        logger.error("Could not start the model tunnel (%s).", type(error).__name__)
        return 1
    finally:
        tunnel.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
