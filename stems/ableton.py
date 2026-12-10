from __future__ import annotations

from collections.abc import Callable, Iterable

from .models import ExportRange, normalize_track_color
from .osc import OSCGateway


COLOR_FETCH_TIMEOUT = 1.5
TRACK_DATA_TIMEOUT = 1.0
TRACK_DATA_CHUNK_SIZE = 64

_CLIP_START_ADDR = "/live/track/get/arrangement_clips/start_time"
_CLIP_LENGTH_ADDR = "/live/track/get/arrangement_clips/length"
_NUM_TRACKS_ADDR = "/live/song/get/num_tracks"
_SIG_NUM_ADDR = "/live/song/get/signature_numerator"
_SIG_DEN_ADDR = "/live/song/get/signature_denominator"
_TEMPO_ADDR = "/live/song/get/tempo"
_TRACK_DATA_ADDR = "/live/song/get/track_data"
_NAME_ADDR = "/live/track/get/name"
_COLOR_ADDR = "/live/track/get/color"
_SOLO_ADDR = "/live/track/get/solo"
_FOLDABLE_ADDR = "/live/track/get/is_foldable"
SONG_QUERY_TIMEOUT = 3.0
CLIP_FETCH_TIMEOUT = 2.0
NAME_FETCH_TIMEOUT = 6.0
# How long to keep waiting for track_data once every reply sent after it has
# arrived. One extra AbletonOSC tick; older AbletonOSC never answers at all.
TRACK_DATA_GRACE = 0.1
# Rescans guess which tracks are groups; a wrong guess costs AbletonOSC one
# tick per error, so allow a few ticks before re-asking the stragglers.
CLIP_GUESS_GRACE = 0.3


def _parse_bpm(result: object) -> int | float | None:
    """Format a tempo OSC reply matching AbletonClient.get_bpm()."""
    if result and len(result) >= 1:
        bpm = float(result[0])
        return int(bpm) if bpm == int(bpm) else round(bpm, 1)
    return None


def _update_extent(
    min_start: float | None,
    max_end: float | None,
    starts: Iterable[object],
    lengths: Iterable[object],
) -> tuple[float | None, float | None]:
    """Fold valid (start, length) clip pairs into running arrangement bounds."""
    for start_raw, length_raw in zip(starts, lengths):
        try:
            start = float(start_raw)
            length = float(length_raw)
        except (TypeError, ValueError):
            continue
        if length <= 0:
            continue
        end = start + length
        if min_start is None or start < min_start:
            min_start = start
        if max_end is None or end > max_end:
            max_end = end
    return min_start, max_end


class AbletonClient:
    def __init__(self, gateway: OSCGateway) -> None:
        self.gateway = gateway
        self._track_data_supported = True

    def get_track_count(self) -> int:
        result = self.gateway.ask(_NUM_TRACKS_ADDR)
        return int(result[0]) if result else 0

    def get_bpm(self) -> int | float | None:
        return _parse_bpm(self.gateway.ask(_TEMPO_ADDR))

    def get_track_solo(self, track_index: int) -> bool:
        result = self.gateway.ask("/live/track/get/solo", track_index)
        if result and len(result) >= 2:
            return bool(result[1])
        return False

    def get_track_solos(self, track_indices: Iterable[int]) -> dict[int, bool]:
        """Solo state of several tracks in one round trip (one Ableton tick)."""
        indices = list(dict.fromkeys(int(i) for i in track_indices))
        if not hasattr(self.gateway, "ask_batch"):
            return {index: self.get_track_solo(index) for index in indices}
        replies = self.gateway.ask_batch(
            [((_SOLO_ADDR, index), _SOLO_ADDR, (index,), SONG_QUERY_TIMEOUT) for index in indices]
        )
        solos = {}
        for index in indices:
            reply = replies.get((_SOLO_ADDR, index))
            solos[index] = bool(reply[1]) if reply and len(reply) >= 2 else False
        return solos

    def set_track_solo(self, track_index: int, soloed: bool) -> None:
        self.gateway.send("/live/track/set/solo", track_index, int(soloed))

    def _try_get_tracks_batched(self, count: int, start_at: int = 0) -> list[dict[str, object]] | None:
        """Fetch track names and colors via /live/song/get/track_data, or None to fall back."""
        if not getattr(self, "_track_data_supported", True) or not hasattr(self.gateway, "ask"):
            return None
        tracks: list[dict[str, object]] = []
        try:
            for start in range(start_at, count, TRACK_DATA_CHUNK_SIZE):
                end = min(start + TRACK_DATA_CHUNK_SIZE, count)
                reply = self.gateway.ask(
                    "/live/song/get/track_data",
                    start,
                    end,
                    "track.name",
                    "track.color",
                    timeout=TRACK_DATA_TIMEOUT,
                )
                if reply is None:
                    # Cache lack of support so later scans avoid waiting for TRACK_DATA_TIMEOUT.
                    self._track_data_supported = False
                    return None
                if not isinstance(reply, (list, tuple)) or len(reply) != 2 * (end - start):
                    return None
                for offset, index in enumerate(range(start, end)):
                    tracks.append(
                        {
                            "index": index,
                            "name": str(reply[2 * offset]),
                            "color": normalize_track_color(reply[2 * offset + 1]),
                        }
                    )
        except Exception:
            return None
        return tracks

    def get_all_tracks(self, count: int) -> list[dict[str, object]]:
        batched = self._try_get_tracks_batched(count)
        if batched is not None:
            return batched
        names = self.gateway.fetch_all_parallel("/live/track/get/name", count)
        try:
            colors = self.gateway.fetch_all_parallel(
                "/live/track/get/color",
                count,
                timeout=COLOR_FETCH_TIMEOUT,
            )
        except Exception:
            colors = {}
        if not isinstance(colors, dict):
            colors = {}
        return [
            {
                "index": index,
                "name": str(names.get(index, "")),
                "color": normalize_track_color(colors.get(index)),
            }
            for index in range(count)
        ]

    def get_song_tempo(self):
        return self.gateway.ask(_TEMPO_ADDR)

    def get_signature_numerator(self):
        return self.gateway.ask(_SIG_NUM_ADDR)

    def get_signature_denominator(self):
        return self.gateway.ask(_SIG_DEN_ADDR)

    def get_song_length(self):
        return self.gateway.ask("/live/song/get/song_length")

    def get_arrangement_extent(self, count: int) -> tuple[float, float] | None:
        if count <= 0:
            return None
        min_start: float | None = None
        max_end: float | None = None
        if hasattr(self.gateway, "fetch_many_parallel"):
            replies = self.gateway.fetch_many_parallel(
                [_CLIP_START_ADDR, _CLIP_LENGTH_ADDR],
                count,
                timeout=2.0,
            )
            starts_by_index = replies.get(_CLIP_START_ADDR, {})
            lengths_by_index = replies.get(_CLIP_LENGTH_ADDR, {})
            for index in range(count):
                starts = starts_by_index.get(index)
                lengths = lengths_by_index.get(index)
                if not starts or not lengths:
                    continue
                min_start, max_end = _update_extent(min_start, max_end, starts, lengths)
        else:
            for index in range(count):
                starts_reply = self.gateway.ask(_CLIP_START_ADDR, index, timeout=0.5)
                if not starts_reply or len(starts_reply) <= 1:
                    continue
                lengths_reply = self.gateway.ask(_CLIP_LENGTH_ADDR, index, timeout=0.5)
                if not lengths_reply or len(lengths_reply) <= 1:
                    continue
                min_start, max_end = _update_extent(
                    min_start,
                    max_end,
                    starts_reply[1:],
                    lengths_reply[1:],
                )
        if min_start is None or max_end is None or max_end <= min_start:
            return None
        return min_start, max_end

    def get_export_range(self, count: int | None = None) -> ExportRange | None:
        if count is not None and count <= 0:
            return None
        use_ask_many = hasattr(self.gateway, "ask_many")
        if use_ask_many:
            requests: list[tuple[str, tuple]] = [
                (_SIG_NUM_ADDR, ()),
                (_SIG_DEN_ADDR, ()),
                (_TEMPO_ADDR, ()),
            ]
            if count is None:
                requests.insert(0, (_NUM_TRACKS_ADDR, ()))
            replies = self.gateway.ask_many(requests)
            if count is None:
                num_tracks_reply = replies.get(_NUM_TRACKS_ADDR)
                count = int(num_tracks_reply[0]) if num_tracks_reply else 0
            extent = self.get_arrangement_extent(count)
            if extent is None:
                return None
            num_reply = replies.get(_SIG_NUM_ADDR)
            den_reply = replies.get(_SIG_DEN_ADDR)
            bpm_reply = replies.get(_TEMPO_ADDR)
        else:
            if count is None:
                count = self.get_track_count()
            extent = self.get_arrangement_extent(count)
            if extent is None:
                return None
            num_reply = self.get_signature_numerator()
            den_reply = self.get_signature_denominator()
            bpm_reply = None

        bpm_getter = (lambda: _parse_bpm(bpm_reply)) if use_ask_many else self.get_bpm
        return _build_export_range(extent, num_reply, den_reply, bpm_getter)

    def scan_snapshot(
        self,
        on_tracks: Callable[[list[dict[str, object]]], object] | None = None,
    ) -> tuple[int, int | float | None, list[dict[str, object]], ExportRange | None] | None:
        """Everything a scan needs in two or three Ableton ticks instead of 5-25.

        Tick 1: track count, tempo, time signature.
        Tick 2: names+colors (track_data) and which tracks are groups.
        Tick 3: clip positions of the non-group tracks.

        Group tracks have no arrangement clips; asking anyway makes AbletonOSC
        answer with an error *and stop for that tick*, so 12 groups cost 12
        ticks plus a 2 s wait for replies that never come (seen on a real
        57-track set). Rescans reuse the group map from the last scan and ask
        for clips in tick 2, re-asking in tick 3 only where the guess was off.
        Older AbletonOSC without track_data gets names/colors in tick 3.
        on_tracks fires as soon as names are known, before the clip tick.
        Returns None when the gateway can't batch (callers then fall back).
        """
        gateway = self.gateway
        if not hasattr(gateway, "ask_batch"):
            return None
        song = gateway.ask_batch([
            (_NUM_TRACKS_ADDR, _NUM_TRACKS_ADDR, (), SONG_QUERY_TIMEOUT),
            (_TEMPO_ADDR, _TEMPO_ADDR, (), SONG_QUERY_TIMEOUT),
            (_SIG_NUM_ADDR, _SIG_NUM_ADDR, (), SONG_QUERY_TIMEOUT),
            (_SIG_DEN_ADDR, _SIG_DEN_ADDR, (), SONG_QUERY_TIMEOUT),
        ])
        count_reply = song.get(_NUM_TRACKS_ADDR)
        count = int(count_reply[0]) if count_reply else 0
        bpm = _parse_bpm(song.get(_TEMPO_ADDR))
        if count <= 0:
            if on_tracks is not None:
                on_tracks([])
            return count, bpm, [], None

        first_end = min(TRACK_DATA_CHUNK_SIZE, count)
        use_track_data = getattr(self, "_track_data_supported", True)
        guessed_groups = getattr(self, "_last_group_map", None)
        if guessed_groups is not None and len(guessed_groups) != count:
            guessed_groups = None

        requests: list[tuple[object, str, tuple, float]] = []
        if use_track_data:
            # Sent first so Ableton answers it before everything else.
            requests.append(
                (_TRACK_DATA_ADDR, _TRACK_DATA_ADDR, (0, first_end, "track.name", "track.color"), TRACK_DATA_TIMEOUT)
            )
        else:
            requests += self._name_color_requests(count)
        requests += [((_FOLDABLE_ADDR, i), _FOLDABLE_ADDR, (i,), COLOR_FETCH_TIMEOUT) for i in range(count)]
        optional: list[object] = [_TRACK_DATA_ADDR] if use_track_data else []
        if guessed_groups is not None:
            clip_keys = self._clip_requests(i for i in range(count) if guessed_groups[i] is not True)
            requests += clip_keys
            optional += [key for key, *_rest in clip_keys]
        replies = gateway.ask_batch(requests, optional=optional, grace=CLIP_GUESS_GRACE if guessed_groups else TRACK_DATA_GRACE)

        group_map: list[bool | None] = []
        for index in range(count):
            reply = replies.get((_FOLDABLE_ADDR, index))
            group_map.append(bool(reply[1]) if reply and len(reply) >= 2 else None)

        tracks: list[dict[str, object]] | None = None
        if use_track_data:
            reply = replies.get(_TRACK_DATA_ADDR)
            if reply is None:
                self._track_data_supported = False
            else:
                tracks = self._tracks_from_track_data(reply, 0, first_end)
                if tracks is not None and first_end < count:
                    rest = self._try_get_tracks_batched(count, start_at=first_end)
                    tracks = None if rest is None else tracks + rest
        else:
            tracks = self._tracks_from_name_color(replies, count)

        def clips_missing(index: int) -> bool:
            return replies.get((_CLIP_START_ADDR, index)) is None or replies.get((_CLIP_LENGTH_ADDR, index)) is None

        # Non-group tracks (or unknown: old behaviour) still lacking clip replies.
        need_clips = [i for i in range(count) if group_map[i] is not True and clips_missing(i)]
        if tracks is not None and on_tracks is not None:
            on_tracks(tracks)
        last_requests = self._clip_requests(need_clips)
        if tracks is None:
            last_requests = self._name_color_requests(count) + last_requests
        if last_requests:
            replies.update(gateway.ask_batch(last_requests))
        if tracks is None:
            tracks = self._tracks_from_name_color(replies, count)
            if on_tracks is not None:
                on_tracks(tracks)
        self._last_group_map = group_map

        try:
            min_start: float | None = None
            max_end: float | None = None
            for index in range(count):
                if group_map[index] is True:
                    continue
                starts = replies.get((_CLIP_START_ADDR, index))
                lengths = replies.get((_CLIP_LENGTH_ADDR, index))
                if not starts or not lengths or len(starts) <= 1 or len(lengths) <= 1:
                    continue
                min_start, max_end = _update_extent(min_start, max_end, starts[1:], lengths[1:])
            extent = None if min_start is None or max_end is None or max_end <= min_start else (min_start, max_end)
            export_range = (
                None if extent is None
                else _build_export_range(extent, song.get(_SIG_NUM_ADDR), song.get(_SIG_DEN_ADDR), lambda: bpm)
            )
        except Exception:
            export_range = None
        return count, bpm, tracks, export_range

    @staticmethod
    def _clip_requests(indices: Iterable[int]) -> list[tuple[object, str, tuple, float]]:
        indices = list(indices)
        return [
            ((address, i), address, (i,), CLIP_FETCH_TIMEOUT)
            for address in (_CLIP_START_ADDR, _CLIP_LENGTH_ADDR)
            for i in indices
        ]

    @staticmethod
    def _name_color_requests(count: int) -> list[tuple[object, str, tuple, float]]:
        return [((_NAME_ADDR, i), _NAME_ADDR, (i,), NAME_FETCH_TIMEOUT) for i in range(count)] + [
            ((_COLOR_ADDR, i), _COLOR_ADDR, (i,), COLOR_FETCH_TIMEOUT) for i in range(count)
        ]

    @staticmethod
    def _tracks_from_name_color(replies: dict, count: int) -> list[dict[str, object]]:
        tracks = []
        for index in range(count):
            name = replies.get((_NAME_ADDR, index))
            color = replies.get((_COLOR_ADDR, index))
            tracks.append({
                "index": index,
                "name": str(name[1]) if name and len(name) >= 2 else "",
                "color": normalize_track_color(color[1] if color and len(color) >= 2 else None),
            })
        return tracks

    @staticmethod
    def _tracks_from_track_data(reply: object, start: int, end: int) -> list[dict[str, object]] | None:
        if not isinstance(reply, (list, tuple)) or len(reply) != 2 * (end - start):
            return None
        return [
            {
                "index": index,
                "name": str(reply[2 * offset]),
                "color": normalize_track_color(reply[2 * offset + 1]),
            }
            for offset, index in enumerate(range(start, end))
        ]


def _build_export_range(extent, num_reply, den_reply, bpm_getter) -> ExportRange | None:
    min_start, max_end = extent
    length_beats = max_end - min_start
    if length_beats <= 0:
        return None
    if not num_reply or not den_reply:
        return None
    try:
        numerator = int(num_reply[0])
        denominator = int(den_reply[0])
    except (TypeError, ValueError):
        return None
    if denominator <= 0 or numerator <= 0:
        return None
    bpm = bpm_getter()
    return ExportRange(
        start_beats=min_start,
        length_beats=length_beats,
        numerator=numerator,
        denominator=denominator,
        bpm=float(bpm) if bpm is not None else None,
    )
