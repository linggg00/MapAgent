from __future__ import annotations

import socket
from unittest import TestCase, mock


class ModelTunnelTests(TestCase):
    def test_connect_requires_pinned_host_key_and_sets_keepalive(self):
        from server import model_tunnel

        with mock.patch.object(model_tunnel.paramiko, "SSHClient") as factory:
            client = factory.return_value
            self.assertIs(model_tunnel.connect_ssh("offline-test"), client)

        client.load_host_keys.assert_called_once_with(str(model_tunnel.KNOWN_HOSTS))
        policy = client.set_missing_host_key_policy.call_args.args[0]
        self.assertIsInstance(policy, model_tunnel.paramiko.RejectPolicy)
        settings = client.connect.call_args.kwargs
        self.assertEqual(settings["hostname"], "connect.bjb3.seetacloud.com")
        self.assertEqual(settings["port"], 34463)
        self.assertEqual(settings["username"], "root")
        self.assertFalse(settings["allow_agent"])
        self.assertFalse(settings["look_for_keys"])
        client.get_transport.return_value.set_keepalive.assert_called_once_with(15)

    def test_drop_between_requests_creates_a_new_session(self):
        from server import model_tunnel

        first, second = (mock.Mock(), mock.Mock())
        first_transport = first.get_transport.return_value
        second_transport = second.get_transport.return_value
        first_transport.is_active.return_value = True
        second_transport.is_active.return_value = True
        with mock.patch.object(model_tunnel, "connect_ssh", side_effect=[first, second]) as connect:
            tunnel = model_tunnel.ModelTunnel("offline-test")
            peer = ("127.0.0.1", 49141)
            self.assertIs(tunnel.open_channel(peer), first_transport.open_channel.return_value)
            first_transport.is_active.return_value = False
            self.assertIs(tunnel.open_channel(peer), second_transport.open_channel.return_value)

        self.assertEqual(connect.call_count, 2)
        first.close.assert_called_once()
        kind, remote, origin = second_transport.open_channel.call_args.args
        self.assertEqual((kind, remote, origin), ("direct-tcpip", ("127.0.0.1", 8008), peer))

    def test_reports_active_session_then_reconnects_after_reset(self):
        from server import model_tunnel

        first, second = mock.Mock(), mock.Mock()
        first.get_transport.return_value.is_active.return_value = True
        first.get_transport.return_value.open_channel.side_effect = EOFError
        with mock.patch.object(model_tunnel, "connect_ssh", side_effect=[first, second]) as connect:
            tunnel = model_tunnel.ModelTunnel("offline-test")
            channel = tunnel.open_channel(("127.0.0.1", 49142))

        self.assertIs(channel, second.get_transport.return_value.open_channel.return_value)
        self.assertEqual(connect.call_count, 2)
        first.close.assert_called_once()

    def test_forwarder_passes_only_loopback_to_socket_server(self):
        from server import model_tunnel

        tunnel = mock.Mock()
        with mock.patch.object(model_tunnel.socketserver.ThreadingTCPServer, "__init__") as initialize:
            server = model_tunnel.ForwardServer(tunnel)
        self.assertIs(server.tunnel, tunnel)
        initialize.assert_called_once_with(("127.0.0.1", 8008), model_tunnel.ForwardHandler)

    def test_forwarder_passes_bytes_and_eof_in_both_directions(self):
        from server import model_tunnel

        local = mock.Mock()
        local.recv.side_effect = [b"POST /v1/chat/completions", b""]
        server = mock.Mock()
        channel = server.tunnel.open_channel.return_value = mock.MagicMock()
        channel.__enter__.return_value = channel
        channel.recv.side_effect = [b"HTTP/1.1 200 OK", b""]
        ready_sockets = [([local], [], []), ([channel], [], []), ([local], [], []), ([channel], [], [])]

        with mock.patch.object(model_tunnel.select, "select", side_effect=ready_sockets):
            model_tunnel.ForwardHandler(local, ("127.0.0.1", 49142), server)

        channel.sendall.assert_called_once_with(b"POST /v1/chat/completions")
        channel.shutdown_write.assert_called_once_with()
        local.sendall.assert_called_once_with(b"HTTP/1.1 200 OK")
        local.shutdown.assert_called_once_with(socket.SHUT_WR)
