from __future__ import annotations

from collections.abc import Iterable
import threading
import time

from .errors import AbletonConnectionError
from .errors import DependencyError


ABLETON_OSC_HOST = "127.0.0.1"
ABLETON_OSC_PORT = 11000
LISTEN_PORT = 11001
SEND_DELAY = 0.0005
# ask_batch sends back to back (0.5 ms pacing x 170 messages took ~115 ms and
# pushed replies into a second Ableton tick). Ableton drains its socket once
# per 100 ms tick, so very large batches pause one tick per BURST_LIMIT
# messages to stay far inside the 768 KB loopback receive buffer.
BURST_LIMIT = 256
BURST_PAUSE = 0.1


class OSCGateway:
    def __init__(
        self,
        host: str = ABLETON_OSC_HOST,
        port: int = ABLETON_OSC_PORT,
        listen_port: int = LISTEN_PORT,
    ) -> None:
        self.host = host
        self.port = port
        self.listen_port = listen_port
        self.osc_responses: dict[object, tuple[object, ...]] = {}
        self.response_events: dict[object, threading.Event] = {}
        self.osc_lock = threading.Lock()
        self._server = None
        self._server_thread: threading.Thread | None = None
        # Set by abort_waits(): batched waits return early (e.g. Live isn't running).
        self._abort = threading.Event()

        try:
            from pythonosc import dispatcher, osc_server, udp_client
        except ImportError as exc:
            raise DependencyError("python-osc not installed. Run: pip install python-osc") from exc

        self._dispatcher = dispatcher
        self._osc_server = osc_server
        self._client = udp_client.SimpleUDPClient(self.host, self.port)

    def osc_handler(self, address: str, *args: object) -> None:
        with self.osc_lock:
            self.osc_responses[address] = args
            if address in self.response_events:
                self.response_events[address].set()
            key: tuple[str, int] | None = None
            if len(args) >= 2:
                try:
                    key = (address, int(args[0]))
                except (ValueError, TypeError):
                    return
            elif len(args) == 1 and type(args[0]) is int:
                # AbletonOSC replies (track_index,) when a track has no clips; exclude bool (subclass of int).
                key = (address, args[0])
            if key is not None:
                self.osc_responses[key] = args
                if key in self.response_events:
                    self.response_events[key].set()

    def make_event(self, key: object) -> threading.Event:
        with self.osc_lock:
            event = threading.Event()
            self.response_events[key] = event
            self.osc_responses.pop(key, None)
        return event

    def start_listener(self):
        if self._server is not None:
            return self._server
        dispatcher = self._dispatcher.Dispatcher()
        dispatcher.set_default_handler(self.osc_handler)
        try:
            server = self._osc_server.ThreadingOSCUDPServer((self.host, self.listen_port), dispatcher)
        except OSError as exc:
            raise AbletonConnectionError(
                f"Could not bind AbletonOSC listener on {self.host}:{self.listen_port}. "
                "Another Stems instance may already be running."
            ) from exc
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self._server = server
        self._server_thread = thread
        return server

    def stop_listener(self) -> None:
        if self._server is None:
            return
        self._server.shutdown()
        self._server.server_close()
        if self._server_thread is not None:
            self._server_thread.join(timeout=1)
        self._server = None
        self._server_thread = None

    def send(self, address: str, *args: object) -> None:
        self._client.send_message(address, list(args) if args else [])

    def ask(self, address: str, *args: object, timeout: float = 3.0):
        event = self.make_event(address)
        self.send(address, *args)
        event.wait(timeout=timeout)
        with self.osc_lock:
            return self.osc_responses.get(address)

    def _wait_all(self, events: Iterable[threading.Event], timeout: float) -> None:
        """Wait for all events against a single shared timeout deadline."""
        deadline = time.monotonic() + timeout
        for event in events:
            remaining = max(0.0, deadline - time.monotonic())
            event.wait(timeout=remaining)

    def ask_many(
        self,
        requests: list[tuple[str, tuple]],
        timeout: float = 3.0,
    ) -> dict[str, tuple | None]:
        """Send multiple address queries and wait for all replies against one shared deadline."""
        if not requests:
            return {}
        events: dict[str, threading.Event] = {}
        for address, _args in requests:
            if address not in events:
                events[address] = self.make_event(address)
        for address, args in requests:
            self.send(address, *args)
            time.sleep(SEND_DELAY)
        self._wait_all(events.values(), timeout)
        with self.osc_lock:
            return {address: self.osc_responses.get(address) for address in events}

    def abort_waits(self) -> None:
        """Make in-flight and later ask_batch() calls stop waiting for replies."""
        self._abort.set()

    def reset_abort(self) -> None:
        self._abort.clear()

    def _wait_event(self, event: threading.Event, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while not event.is_set() and not self._abort.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            event.wait(timeout=min(remaining, 0.05))

    def ask_batch(
        self,
        requests: list[tuple[object, str, tuple, float]],
        *,
        optional: Iterable[object] = (),
        grace: float = 0.0,
    ) -> dict[object, tuple | None]:
        """Send many queries at once and wait for their replies in one round trip.

        Each request is (key, address, args, timeout). key is the address for
        song-level queries or (address, index) for per-track ones. Every
        timeout counts from the moment the batch is sent. Keys in `optional`
        are waited for only `grace` seconds past the last required reply:
        AbletonOSC answers a batch in send order within one tick, so a reply
        still missing after its later neighbours arrived is not coming.
        """
        if not requests:
            return {}
        optional_keys = set(optional)
        events: dict[object, threading.Event] = {}
        deadlines: dict[object, float] = {}
        for key, _address, _args, _timeout in requests:
            if key not in events:
                events[key] = self.make_event(key)
        started = time.monotonic()
        for key, address, args, timeout in requests:
            deadlines[key] = max(deadlines.get(key, 0.0), started + timeout)
        for sent, (_key, address, args, _timeout) in enumerate(requests, start=1):
            self.send(address, *args)
            if sent % BURST_LIMIT == 0 and sent < len(requests):
                time.sleep(BURST_PAUSE)
        for key, event in events.items():
            if key not in optional_keys:
                self._wait_event(event, max(0.0, deadlines[key] - time.monotonic()))
        required_done = time.monotonic()
        for key in optional_keys:
            event = events.get(key)
            if event is None:
                continue
            limit = min(deadlines[key], required_done + grace)
            self._wait_event(event, max(0.0, limit - time.monotonic()))
        with self.osc_lock:
            return {key: self.osc_responses.get(key) for key in events}

    def fetch_all_parallel(self, address: str, count: int, timeout: float = 6.0) -> dict[int, object]:
        events = {index: self.make_event((address, index)) for index in range(count)}
        for index in range(count):
            self.send(address, index)
            time.sleep(SEND_DELAY)
        self._wait_all(events.values(), timeout)

        results: dict[int, object] = {}
        with self.osc_lock:
            for index in range(count):
                value = self.osc_responses.get((address, index))
                if value and len(value) >= 2:
                    if int(value[0]) != index:
                        raise ValueError(f"{address}: expected index {index}, got {value[0]}")
                    results[index] = value[1]
        return results

    def fetch_many_parallel(
        self,
        addresses: list[str],
        count: int,
        timeout: float = 2.0,
    ) -> dict[str, dict[int, tuple]]:
        """Query per-track values across multiple addresses in one parallel batch."""
        results: dict[str, dict[int, tuple]] = {address: {} for address in addresses}
        if count <= 0 or not addresses:
            return results
        events: dict[tuple[str, int], threading.Event] = {}
        for address in results:
            for index in range(count):
                key = (address, index)
                events[key] = self.make_event(key)
        for address in addresses:
            for index in range(count):
                self.send(address, index)
                time.sleep(SEND_DELAY)
        self._wait_all(events.values(), timeout)

        with self.osc_lock:
            for address, address_results in results.items():
                for index in range(count):
                    value = self.osc_responses.get((address, index))
                    if not value:
                        continue
                    if int(value[0]) != index:
                        raise ValueError(f"{address}: expected index {index}, got {value[0]}")
                    address_results[index] = value[1:]
        return results
