import io
import json
import urllib.parse
from types import SimpleNamespace

import pandas as pd

from bot.intraday import download as dl

NY = "America/New_York"


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _bar(ts_utc, px=100.0):
    return {"t": ts_utc, "o": px, "h": px + 1, "l": px - 1, "c": px, "v": 10}


def test_alpaca_pagination_resume_and_session(tmp_path, monkeypatch):
    monkeypatch.setenv("ALPACA_API_KEY_ID", "k")
    monkeypatch.setenv("ALPACA_API_SECRET_KEY", "s")
    calls = []
    # 2024-03-04 (Mon): 14:30Z = 09:30 ET (in session); 13:00Z = 08:00 ET (pre-market, dropped)
    pages = {None: {"bars": [_bar("2024-03-04T13:00:00Z"), _bar("2024-03-04T14:30:00Z")], "next_page_token": "p2"},
             "p2": {"bars": [_bar("2024-03-04T14:31:00Z")], "next_page_token": None}}

    def urlopen(req, timeout=None):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(req.full_url).query)
        calls.append(q)
        assert req.headers["Apca-api-key-id"] == "k"
        return FakeResp(json.dumps(pages[q.get("page_token", [None])[0]]).encode())

    start, end = pd.Timestamp("2024-03-04", tz=NY), pd.Timestamp("2024-03-05", tz=NY)
    n = dl.download_alpaca("SPY", "1m", start, end, str(tmp_path), urlopen=urlopen, log=lambda *_: None)
    assert n == 2 and len(calls) == 2
    assert calls[0]["timeframe"] == ["1Min"] and calls[0]["adjustment"] == ["all"] and calls[0]["feed"] == ["iex"]
    path = tmp_path / "SPY_1m.csv"
    df = pd.read_csv(path)
    assert df["datetime"].iloc[0].startswith("2024-03-04 09:30:00-05:00")
    # resume: next call starts after last timestamp and dedups overlap
    calls.clear()
    pages[None] = {"bars": [_bar("2024-03-04T14:31:00Z"), _bar("2024-03-04T14:32:00Z")], "next_page_token": None}
    n2 = dl.download_alpaca("SPY", "1m", start, end, str(tmp_path), urlopen=urlopen, log=lambda *_: None)
    assert n2 == 1
    assert calls[0]["start"] == ["2024-03-04T14:32:00Z"]
    assert len(pd.read_csv(path)) == 3


def test_alpaca_retry_on_429(monkeypatch):
    import urllib.error
    seq = [urllib.error.HTTPError("u", 429, "x", {}, None), FakeResp(b'{"bars": []}')]
    sleeps = []

    def urlopen(req, timeout=None):
        r = seq.pop(0)
        if isinstance(r, Exception):
            raise r
        return r
    assert dl._get_json("http://x", {}, urlopen, sleep=sleeps.append) == {"bars": []}
    assert sleeps == [1]


def test_ib_chunk_plan():
    s, e = pd.Timestamp("2024-01-01", tz=NY), pd.Timestamp("2024-01-29", tz=NY)
    dur, ends = dl.plan_ib_chunks(s, e, "1m")
    assert dur == "1 W" and len(ends) == 4 and ends[0] == e
    dur, ends = dl.plan_ib_chunks(s, e, "5m")
    assert dur == "1 M" and len(ends) == 1


def test_pacer_wait_times():
    t = [0.0]
    p = dl.Pacer(max_req=3, window=600, identical_gap=15, clock=lambda: t[0], sleep=lambda w: t.__setitem__(0, t[0] + w))
    p.acquire("a")
    assert p.wait_time("a") == 15
    assert p.wait_time("b") == 0
    p.acquire("b"); p.acquire("c")
    assert p.wait_time("d") == 600
    t[0] = 100
    p.acquire("d")
    assert t[0] == 600


def test_download_ibkr_fake(tmp_path):
    class FakeIB:
        def __init__(self):
            self.reqs = []

        def reqHistoricalData(self, contract, endDateTime, durationStr, barSizeSetting, whatToShow, useRTH, formatDate):
            self.reqs.append((endDateTime, durationStr, barSizeSetting))
            assert whatToShow == "TRADES" and useRTH
            if len(self.reqs) > 1:
                return []
            t = pd.Timestamp("2024-03-04 14:30", tz="UTC")
            return [SimpleNamespace(date=t + pd.Timedelta(minutes=i), open=1, high=2, low=0.5, close=1.5, volume=3)
                    for i in range(5)]
    ib = FakeIB()
    pacer = dl.Pacer(sleep=lambda w: None)
    n = dl.download_ibkr("SPY", "1m", pd.Timestamp("2024-02-20", tz=NY), pd.Timestamp("2024-03-05", tz=NY),
                         str(tmp_path), ib=ib, pacer=pacer, log=lambda *_: None)
    assert n == 5 and ib.reqs[0][1:] == ("1 W", "1 min") and len(ib.reqs) == 2


def test_check_synthetic(tmp_path, capsys):
    rows = []
    for d in ["2024-03-04", "2024-03-06"]:  # 03-05 missing
        for t in pd.date_range(f"{d} 09:30", f"{d} 15:59", freq="1min", tz=NY):
            rows.append({"datetime": t.isoformat(), "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1})
    p = tmp_path / "SPY_1m.csv"
    pd.DataFrame(rows).to_csv(p, index=False)
    res = dl.check(p)
    assert res["sessions"] == 2 and res["expected"] == 3 and res["missing"] == 1
    assert res["bars_per_session"]["50%"] == 390
    assert "2024-03-05" in capsys.readouterr().out
