"""Incremental statistics for the project's PCAP Frame objects."""
from collections import Counter
from dataclasses import dataclass, replace
from math import floor, nan
from typing import Optional


@dataclass
class AccessPointStats:
    bssid: str
    ssid: Optional[str] = None
    channel: Optional[int] = None
    channel_source: Optional[str] = None
    beacon_interval_tu: Optional[int] = None
    beacons: int = 0
    probe_responses: int = 0
    snr_sum: float = 0.0
    snr_count: int = 0
    last: Optional[float] = None

    @property
    def average_snr(self):
        count = self.snr_count
        return self.snr_sum / count if count else None

    def add(self, frame):
        info = frame.access_point
        if frame.subtype == 'Beacon':
            self.beacons += 1
        elif frame.subtype == 'Probe Response':
            self.probe_responses += 1
        if frame.snr_db is not None:
            self.snr_sum += frame.snr_db
            self.snr_count += 1
        if self.last is None or frame.timestamp >= self.last:
            if info.ssid or (info.ssid is not None and self.ssid is None):
                self.ssid = info.ssid
            if info.channel is not None or info.channel_source:
                self.channel, self.channel_source = info.channel, info.channel_source
            self.beacon_interval_tu = info.beacon_interval_tu or None
            self.last = frame.timestamp


class ReceiverStats:
    def __init__(self, history_seconds=60, equalizer=None):
        if history_seconds < 1:
            raise ValueError('history_seconds must be positive')
        self.history_seconds = history_seconds
        self.equalizer = equalizer
        self.count = self.total_bytes = self.snr_sum = self.snr_count = 0
        self.first: Optional[float] = None
        self.last: Optional[float] = None
        self.snr_min = self.snr_max = None
        self.categories = Counter()
        self.subtypes = Counter()
        self.rates = Counter()
        self.modulations = Counter()
        self.access_points = {}
        # Bins of one second: [frame count, sum of SNR estimates].
        self._bins = {}

    def add(self, frames):
        for f in frames:
            # COMB::get_snr() returns the constant 42, not an estimate.
            if self.equalizer == "COMB" and f.snr_db is not None:
                f = replace(f, snr_db=None)
            if self.first is None:
                self.first = self.last = f.timestamp
            self.last = max(self.last, f.timestamp)
            self.count += 1
            self.total_bytes += f.captured_length
            if f.snr_db is not None:
                self.snr_count += 1
                self.snr_sum += f.snr_db
                self.snr_min = f.snr_db if self.snr_min is None else min(self.snr_min, f.snr_db)
                self.snr_max = f.snr_db if self.snr_max is None else max(self.snr_max, f.snr_db)
            self.categories[f.frame_type] += 1
            self.subtypes[f.subtype] += 1
            self.rates[f.rate_mbps] += 1
            self.modulations[f.modulation] += 1
            info = getattr(f, 'access_point', None)
            if info is not None:
                ap = self.access_points.setdefault(info.bssid, AccessPointStats(info.bssid))
                ap.add(f)
            b = floor(f.timestamp - self.first)
            cutoff = max(0, floor(self.last - self.first) - self.history_seconds + 1)
            if b >= cutoff:
                entry = self._bins.setdefault(b, [0, 0, 0])
                entry[0] += 1
                if f.snr_db is not None:
                    entry[1] += f.snr_db
                    entry[2] += 1
        if self.first is not None:
            cutoff = max(0, floor(self.last - self.first) - self.history_seconds + 1)
            for b in list(self._bins):
                if b < cutoff:
                    del self._bins[b]

    @property
    def duration(self):
        return 0.0 if self.first is None else self.last - self.first

    @property
    def average_rate(self):
        return self.count / self.duration if self.duration > 0 else None

    @property
    def average_snr(self):
        return self.snr_sum / self.snr_count if self.snr_count else None

    def series(self, now=None):
        """Return recent seconds, counts and mean SNR per bin.

        now is an optional host epoch timestamp in live mode; offline ends at
        the last frame. Empty seconds have zero frames and no SNR (NaN).
        """
        if self.first is None:
            return [], [], []
        end = floor(max(self.last, now if now is not None else self.last) - self.first)
        seconds = list(range(max(0, end - self.history_seconds + 1), end + 1))
        counts, snrs = [], []
        for b in seconds:
            count, total, snr_count = self._bins.get(b, (0, 0, 0))
            counts.append(count)
            snrs.append(total / snr_count if snr_count else nan)
        return seconds, counts, snrs
