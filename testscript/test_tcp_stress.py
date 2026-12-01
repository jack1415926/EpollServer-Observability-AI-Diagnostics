"""Offline checks for the reproducible Ping load-test client."""

from contextlib import ExitStack
import select
import socket
import threading
import time
from types import SimpleNamespace
import unittest

from protocol import HEADER, recv_pkg, send_pkg
from tcp_stress_test import PING_PACKET, distribute_clients, percentile, run_client
from event_ping_load import run_event_group


class TcpStressTests(unittest.TestCase):
    def test_ramp_starts_later_connection_after_earlier_timeout(self):
        args = SimpleNamespace(timeout=0.025, validation_mode="strict", connection_ramp_ms=200)
        with ExitStack() as cleanup:
            pairs = [tuple(cleanup.enter_context(sock) for sock in socket.socketpair()) for _ in range(2)]
            for client, _ in pairs:
                client.setblocking(False)
            first, second = run_event_group([{'socket': client} for client, _ in pairs], 1, args, "off")
            self.assertGreaterEqual(second[0] - first[0], 0.08)
            self.assertEqual(first[1], (1, 0, [], {"timeout": 1}))
            self.assertEqual(second[1], first[1])

    def test_event_loop_advances_other_connections_and_waits_for_full_reply(self):
        args = SimpleNamespace(timeout=0.25, validation_mode="strict", latency_sample_every=2)
        with ExitStack() as cleanup:
            pairs = [tuple(cleanup.enter_context(sock) for sock in socket.socketpair()) for _ in range(2)]
            for client, peer in pairs:
                client.setblocking(False)
                peer.settimeout(1)
            errors = []
            def echo():
                try:
                    peer = pairs[0][1]
                    self.assertEqual(recv_pkg(peer), (0, b""))
                    peer.sendall(PING_PACKET[:3])
                    self.assertFalse(select.select([peer], [], [], 0.01)[0])
                    peer.sendall(PING_PACKET[3:])
                    self.assertEqual(recv_pkg(peer), (0, b""))
                    peer.sendall(PING_PACKET)
                except Exception as error:
                    errors.append(error)
            thread = threading.Thread(target=echo)
            thread.start()
            completed, stalled = run_event_group([{'socket': client} for client, _ in pairs], 2, args, "sampled")
            thread.join(2)
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])
            self.assertEqual(completed[1][:2], (2, 2))
            self.assertEqual(len(completed[1][2]), 1)
            self.assertEqual(completed[1][3], {})
            self.assertEqual(stalled[1], (1, 0, [], {"timeout": 1}))

    def run_server(
        self, response_code, request_count, response_size=8, response_crc=0,
        fragment_response=True,
    ):
        ready = threading.Event()
        errors = []
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]

        def serve():
            ready.set()
            try:
                with listener, listener.accept()[0] as conn:
                    for _ in range(request_count):
                        self.assertEqual(recv_pkg(conn), (0, b""))
                        packet = HEADER.pack(response_size, response_code, response_crc)
                        if fragment_response:
                            for byte in packet:
                                conn.sendall(bytes([byte]))
                        else:
                            conn.sendall(packet)
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=serve)
        thread.start()
        ready.wait(1)
        return port, thread, errors

    def test_fragmented_ping_responses_and_percentiles(self):
        for receive_mode in ("exact", "into"):
            port, thread, errors = self.run_server(0, 3)
            attempted, successful, latencies, classified = run_client(
                "127.0.0.1", port, 1, 3, receive_mode=receive_mode
            )
            thread.join(2)
            self.assertEqual(errors, [])
            self.assertEqual(attempted, 3)
            self.assertEqual(successful, 3)
            self.assertEqual(len(latencies), 3)
            self.assertEqual(classified, {})
        self.assertEqual(percentile([1, 2, 3], 95), 3)

        port, thread, errors = self.run_server(0, 1, fragment_response=False)
        attempted, successful, latencies, classified = run_client(
            "127.0.0.1", port, 1, 1, receive_mode="single", socket_mode="blocking"
        )
        thread.join(2)
        self.assertEqual(errors, [])
        self.assertEqual((attempted, successful), (1, 1))
        self.assertEqual(classified, {})

    def test_unexpected_command_is_classified(self):
        port, thread, errors = self.run_server(5, 1)
        attempted, successful, latencies, classified = run_client("127.0.0.1", port, 1, 2)
        thread.join(2)
        self.assertEqual(errors, [])
        self.assertEqual(attempted, 1)
        self.assertEqual(successful, 0)
        self.assertEqual(latencies, [])
        self.assertEqual(classified, {"protocol_error": 1})

        for response_size, response_crc in ((9, 0), (8, 1)):
            port, thread, errors = self.run_server(
                0, 1, response_size=response_size, response_crc=response_crc
            )
            attempted, successful, latencies, classified = run_client(
                "127.0.0.1", port, 1, 1
            )
            thread.join(2)
            self.assertEqual(errors, [])
            self.assertEqual((attempted, successful), (1, 0))
            self.assertEqual(latencies, [])
            self.assertEqual(classified, {"protocol_error": 1})

        port, thread, errors = self.run_server(5, 1, fragment_response=False)
        attempted, successful, latencies, classified = run_client(
            "127.0.0.1", port, 1, 1, receive_mode="single",
            validation_mode="length-only",
        )
        thread.join(2)
        self.assertEqual(errors, [])
        self.assertEqual((attempted, successful), (1, 1))
        self.assertEqual(classified, {})

    def test_sampled_and_off_modes_keep_full_validation(self):
        port, thread, errors = self.run_server(0, 5)
        attempted, successful, latencies, classified = run_client(
            "127.0.0.1", port, 1, 5, latency_mode="sampled",
            latency_sample_every=2,
        )
        thread.join(2)
        self.assertEqual(errors, [])
        self.assertEqual((attempted, successful), (5, 5))
        self.assertEqual(len(latencies), 3)
        self.assertEqual(classified, {})

        port, thread, errors = self.run_server(0, 2)
        attempted, successful, latencies, classified = run_client(
            "127.0.0.1", port, 1, 2, latency_mode="off",
        )
        thread.join(2)
        self.assertEqual(errors, [])
        self.assertEqual((attempted, successful), (2, 2))
        self.assertEqual(latencies, [])
        self.assertEqual(classified, {})

    def test_process_distribution_preserves_total_concurrency(self):
        self.assertEqual(distribute_clients(10, 3), [4, 3, 3])
        self.assertEqual(sum(distribute_clients(200, 4)), 200)

    def test_kernel_timeout_is_classified(self):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]

        def serve():
            with listener, listener.accept()[0] as conn:
                self.assertEqual(recv_pkg(conn), (0, b""))
                time.sleep(0.2)

        thread = threading.Thread(target=serve)
        thread.start()
        attempted, successful, latencies, classified = run_client(
            "127.0.0.1", port, 0.05, 1, socket_mode="kernel-timeout"
        )
        thread.join(1)
        self.assertEqual((attempted, successful), (1, 0))
        self.assertEqual(latencies, [])
        self.assertEqual(classified, {"timeout": 1})


if __name__ == "__main__":
    unittest.main()
