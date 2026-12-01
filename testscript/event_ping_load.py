"""Closed-loop Ping exchanges over preconnected nonblocking sockets."""

from collections import Counter, OrderedDict, deque
from dataclasses import dataclass, field
from selectors import DefaultSelector, EVENT_READ, EVENT_WRITE
import time

from tcp_stress_test import PING_PACKET, classify_error, validate_ping_response


@dataclass(eq=False)
class Connection:
    socket: object
    response: memoryview = field(default_factory=lambda: memoryview(bytearray(len(PING_PACKET))))
    first_started: float = 0
    request_started: float = 0
    attempted: int = 0
    successful: int = 0
    sent: int = 0
    received: int = 0
    latencies: list = field(default_factory=list)
    errors: Counter = field(default_factory=Counter)


def run_event_group(items, request_count, args, latency_mode):
    states = [Connection(item['socket']) for item in items]
    request = memoryview(PING_PACKET)
    deadlines = OrderedDict()
    pending = deque()
    ramp_ms = getattr(args, 'connection_ramp_ms', 0)

    with DefaultSelector() as selector:
        def finish(state, error=None):
            selector.unregister(state.socket)
            del deadlines[state]
            if error:
                state.errors[classify_error(error)] += 1

        def send(state, events):
            try:
                count = state.socket.send(request[state.sent:])
            except BlockingIOError:
                count = None
            if count == 0:
                raise ConnectionError("socket closed during Ping send")
            if count is not None:
                state.sent += count
            wanted = EVENT_READ if state.sent == len(request) else EVENT_WRITE
            if wanted != events:
                selector.modify(state.socket, wanted, state)

        def begin(state, now):
            state.attempted += 1
            state.request_started = now
            if state.attempted == 1:
                state.first_started = now
            state.sent = state.received = 0
            deadlines[state] = now + args.timeout
            deadlines.move_to_end(state)

        def activate(state, now):
            selector.register(state.socket, EVENT_WRITE, state)
            begin(state, now)

        if request_count and ramp_ms and states:
            group_start = time.perf_counter()
            step = ramp_ms / (1000 * len(states))
            pending.extend((group_start + index * step, state) for index, state in enumerate(states))
        elif request_count:
            for state in states:
                activate(state, time.perf_counter())

        while deadlines or pending:
            now = time.perf_counter()
            while pending and pending[0][0] <= now:
                _, state = pending.popleft()
                activate(state, now)
            wake = next(iter(deadlines.values()), float('inf'))
            if pending:
                wake = min(wake, pending[0][0])
            ready = selector.select(max(0, wake - now))
            for key, _ in ready:
                state = key.data
                now = time.perf_counter()
                if now >= deadlines[state]:
                    finish(state, TimeoutError("Ping exchange timed out"))
                    continue
                try:
                    if key.events == EVENT_WRITE:
                        send(state, key.events)
                        continue
                    try:
                        count = state.socket.recv_into(state.response[state.received:])
                    except BlockingIOError:
                        continue
                    if count == 0:
                        raise ConnectionError("EOF before complete Ping response")
                    state.received += count
                    if state.received != len(state.response):
                        continue
                    validate_ping_response(state.response, args.validation_mode)
                    state.successful += 1
                    now = time.perf_counter()
                    if latency_mode == "all" or (
                        latency_mode == "sampled" and (state.attempted - 1) % args.latency_sample_every == 0
                    ):
                        state.latencies.append((now - state.request_started) * 1000)
                    if state.successful == request_count:
                        finish(state)
                    else:
                        begin(state, now)
                        send(state, key.events)
                except (OSError, ValueError) as error:
                    finish(state, error)

            now = time.perf_counter()
            while deadlines:
                state, deadline = next(iter(deadlines.items()))
                if now < deadline:
                    break
                finish(state, TimeoutError("Ping exchange timed out"))

    return [(state.first_started, (state.attempted, state.successful, state.latencies, state.errors))
            for state in states]
