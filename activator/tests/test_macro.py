"""No real windows: a fake Win32 layer checks recording, resolving and the click order."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import macro
from activation import Stopped


class FakeApi:
    def __init__(self):
        self.cursor = (0, 0)
        self.keys = set()
        self.me = 1
        self.pid = 500
        # hwnd -> (pid, title, class, rect, owner)
        self.windows = {
            10: (500, "SAS Main", "WindowsForms10.Window.8.app.0.aa_r6_ad1", (100, 100, 1100, 700), 0),
            11: (500, "Form", "WindowsForms10.Window.8.app.0.aa_r6_ad1", (100, 100, 1100, 700), 10),
            12: (500, "", "ComboLBox", (500, 300, 700, 400), 10),
            99: (1, "helper", "TkTopLevel", (0, 0, 300, 50), 0),
        }
        self.under_cursor = 10
        self.fg = 10
        self.clicks = []
        self.block_click = False

    def get_cursor(self): return self.cursor
    def root_at(self, x, y): return self.under_cursor
    def own_pid(self): return self.me
    def window_pid(self, h): return self.windows[h][0]
    def window_title(self, h): return self.windows[h][1]
    def window_class(self, h): return self.windows[h][2]
    def window_rect(self, h): return self.windows[h][3]
    def owner_root(self, h):
        while self.windows[h][4]:
            h = self.windows[h][4]
        return h
    def top_windows(self, pid):
        return [h for h, w in self.windows.items() if w[0] == pid and not w[4]]
    def key_down(self, vk): return vk in self.keys
    def foreground(self): return self.fg
    def click_in_process(self, x, y, pid):
        if self.block_click:
            return False
        self.clicks.append((x, y))
        return True


def record_five(api):
    rec = macro.Recorder(api)
    for i in range(5):
        api.cursor = (200 + i * 10, 150)
        api.keys = {macro.VK_F8}
        result = rec.poll()
        api.keys = set()
        rec.poll()  # release
        assert result[0] == ("done" if i == 4 else "point")
    return rec.points


def test_record_and_replay_clicks_same_spots():
    api = FakeApi()
    points = record_five(api)
    assert macro.valid_points(points)
    clock = [0.0]
    seq = macro.MacroSequence(10, points, api=api, clock=lambda: clock[0])
    done = False
    for _ in range(100):
        clock[0] += 0.5
        done = seq.tick()
        if done:
            break
    assert done and seq.index == 5
    assert api.clicks == [(200 + i * 10, 150) for i in range(5)]


def test_popup_is_anchored_to_its_owner():
    api = FakeApi()
    api.under_cursor = 12  # the open dropdown list
    api.cursor = (550, 320)
    point, pid, err = macro.capture_point(api)
    assert err is None and point["title"] == "SAS Main"
    assert point["rel"] == [450, 220]


def test_follows_window_when_it_moves_or_resizes():
    api = FakeApi()
    point, _, _ = macro.capture_point(api)
    api.cursor = (300, 200)
    point, _, _ = macro.capture_point(api)
    api.windows[10] = (500, "SAS Main", point["cls"], (0, 0, 2000, 1400), 0)  # moved and doubled
    hwnd, x, y = macro.resolve_point(api, point, 500)
    assert (x, y) == (400, 233)


def test_class_suffix_change_still_matches():
    api = FakeApi()
    api.cursor = (300, 200)
    point, _, _ = macro.capture_point(api)
    api.windows[10] = (500, "SAS Main", "WindowsForms10.Window.8.app.0.aa_r9_ad2", (100, 100, 1100, 700), 0)
    assert macro.resolve_point(api, point, 500)[0] == 10


def test_rejects_own_window_and_other_program():
    api = FakeApi()
    api.under_cursor = 99
    rec = macro.Recorder(api)
    api.keys = {macro.VK_F8}
    assert rec.poll()[0] == "error" and not rec.points
    api.keys = set()
    rec.poll()
    api.under_cursor = 10
    api.keys = {macro.VK_F8}
    assert rec.poll()[0] == "point"
    api.keys = set()
    rec.poll()
    api.windows[50] = (777, "Other", "X", (0, 0, 10, 10), 0)
    api.under_cursor = 50
    api.keys = {macro.VK_F8}
    assert rec.poll()[0] == "error" and rec.index == 1


def test_holding_f8_records_once():
    api = FakeApi()
    rec = macro.Recorder(api)
    api.keys = {macro.VK_F8}
    assert rec.poll()[0] == "point"
    assert rec.poll() is None and rec.poll() is None
    assert rec.index == 1


def test_stops_on_foreground_change_esc_and_covered_click():
    api = FakeApi()
    points = record_five(api)
    clock = [10.0]
    seq = macro.MacroSequence(10, points, api=api, clock=lambda: clock[0])
    clock[0] = 20.0
    api.fg = 99
    with pytest.raises(Stopped):
        seq.tick()
    api.fg = 10
    api.keys = {macro.VK_ESCAPE}
    with pytest.raises(Stopped):
        seq.tick()
    api.keys = set()
    api.block_click = True
    with pytest.raises(Stopped):
        seq.tick()
    assert seq.index == 0 and api.clicks == []


def test_waits_before_each_click_and_scales_with_speed():
    api = FakeApi()
    points = record_five(api)
    clock = [0.0]
    seq = macro.MacroSequence(10, points, speed=2.0, api=api, clock=lambda: clock[0])
    assert seq.tick() is False and not api.clicks      # still in the start delay
    clock[0] = 2.0 * macro.START_DELAY
    seq.tick()
    assert len(api.clicks) == 1
    clock[0] += macro.WAITS[0] * 2.0 - 0.1
    seq.tick()
    assert len(api.clicks) == 1                        # page not ready yet
    clock[0] += 0.2
    seq.tick()
    assert len(api.clicks) == 2


def test_valid_points_rejects_garbage():
    assert not macro.valid_points(None)
    assert not macro.valid_points([{}] * 5)
    assert not macro.valid_points([{"title": "", "cls": "", "size": [1, 1], "rel": [1, 1], "frac": [0, 0]}] * 4)
