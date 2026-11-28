import numpy as np
import pandas as pd
import bot.data as data
from bot.contracts import PRICE_COLS


def _fake(ticker, start=None, end=None, **kw):
    assert kw.get("auto_adjust") is True
    idx = pd.bdate_range("2020-01-01", pd.Timestamp.today().normalize(), tz="America/New_York")[::-1]
    n = len(idx)
    df = pd.DataFrame({"Close": np.arange(n) + 1.0, "High": np.arange(n) + 2.0, "Low": np.arange(n) + 0.5,
                       "Open": np.arange(n) + 1.0, "Volume": np.full(n, 1e6)}, index=idx)
    df.iloc[3, 0] = np.nan
    df.columns = pd.MultiIndex.from_product([df.columns, [ticker]], names=["Price", "Ticker"])
    _fake.calls += 1
    return df


def test_parse_and_cache(monkeypatch, tmp_path):
    _fake.calls = 0
    monkeypatch.setattr(data.yf, "download", _fake)
    df = data.load_prices(["GLD"], "2020-01-01", cache_dir=str(tmp_path))["GLD"]
    assert list(df.columns) == PRICE_COLS
    assert df.index.tz is None and df.index.is_monotonic_increasing
    assert df.close.notna().all()
    assert (tmp_path / "GLD.csv").exists()
    again = data.load_prices(["GLD"], "2020-01-01", cache_dir=str(tmp_path))["GLD"]
    assert _fake.calls == 1
    pd.testing.assert_frame_equal(df, again, check_freq=False, check_dtype=False)


def test_failure_skipped(monkeypatch, tmp_path, capsys):
    def boom(*a, **k):
        raise RuntimeError("no network")
    monkeypatch.setattr(data.yf, "download", boom)
    assert data.load_prices(["XXX"], "2020-01-01", cache_dir=str(tmp_path)) == {}
    assert "XXX" in capsys.readouterr().out
