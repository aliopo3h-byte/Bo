"""No live subscribers, windows or card data in these tests."""
from pathlib import Path
import sys
from types import SimpleNamespace
import queue

import openpyxl
import pytest
from openpyxl.comments import Comment

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import activation as flow
from excel_reader import load_subscribers

ITEM = {"name": "حيدر جبار", "sub": "kat-13"}
ALIASES = [""] * 5


def control(name, kind="Button", **kwargs):
    return dict(dict(kind=kind, name=name, enabled=True, selected=False, value="",
                     x=100, y=100, w=100, h=28), **kwargs)


@pytest.mark.parametrize("header", ["الملاحظات", "ملاحضات", "ملاحظة", "Notes", "Remarks"])
def test_notes(tmp_path, header):
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(["إسم المشترك", header, "تعليقات"])
    sheet.append(["حيدر", "اتصل غداً", "بعد العصر"])
    sheet["A2"].comment = Comment("راجع المندوب", "test")
    sheet["B2"].comment = Comment("بعد العصر", "test")
    sheet.append(["سعد"])
    file = tmp_path / "test.xlsx"
    book.save(file)
    first, second = load_subscribers(file)
    assert first["notes"] == "اتصل غداً • بعد العصر • راجع المندوب"
    assert second["notes"] == ""


def test_no_echo_or_ambiguous_result():
    go = control("تفعيل الإشتراك")
    name = control(ITEM["name"], "Text")
    for text in [control(ITEM["name"], "Edit"), control("حيدر", "Text"), control("kat-133", "DataItem")]:
        assert flow.find_step(0, [go, text], ITEM) is None
    with pytest.raises(flow.Stopped):
        flow.find_step(0, [go, name, name], ITEM)
    with pytest.raises(flow.Stopped):
        flow.find_step(0, [go, name, go], ITEM)
    assert flow.find_step(0, [go, name], ITEM) is go
    assert flow.find_step(0, [go, control("kat-13", "DataItem")], ITEM) is go


def test_steps_do_not_match_substrings():
    assert flow.find_step(1, [control("تسجيل دخول")], ITEM) is None
    assert flow.find_step(1, [control("دخول لصفحة تفعيل")], ITEM)
    assert flow.find_step(1, [control("دخول", enabled=False)], ITEM) is None
    assert flow.find_step(2, [control("Active Method:", "Text")], ITEM) is None
    combo = control("اختر", "ComboBox", x=210)
    assert flow.find_step(2, [control("Active Method:", "Text"), combo], ITEM) is combo
    assert flow.find_step(3, [control("Paper Card", "ComboBox")], ITEM) is None
    assert flow.find_step(3, [control("قسيمة")], ITEM, ["", "", "", "قسيمة", ""])
    last = control("بطاقة تفعيل")
    assert flow.find_step(4, [last, control("Paper Card", "ListItem")], ITEM) is None
    assert flow.find_step(4, [last, control("method", "ComboBox", value="Cash")], ITEM) is None
    assert flow.find_step(4, [last, control("method", "ComboBox", value="Paper Card")], ITEM)


@pytest.fixture
def mock_environment(monkeypatch):
    calls = []
    state = SimpleNamespace(hwnd=1, escape=0, cover=False)
    def mock_click(x, y, allowed):
        calls.append((x, y, allowed))
        return True
    fake = SimpleNamespace(window_pid=lambda h: 10 if h in (1, 2) else 99,
        user32=SimpleNamespace(GetForegroundWindow=lambda: state.hwnd, GetAsyncKeyState=lambda k: state.escape),
        popups=lambda *args: [], root_at=lambda x, y: 3 if state.cover else state.hwnd, click=mock_click)
    monkeypatch.setattr(flow, "winput", fake)
    monkeypatch.setattr(flow, "Reader", lambda: SimpleNamespace(results=queue.Queue(), request=lambda h: None))
    return state, calls, flow.Sequence(1, ITEM, ALIASES)


def snapshot(seq, controls):
    assert not seq.tick()
    seq.reader.results.put(controls)
    return seq.tick()


def test_all_five_in_order(mock_environment):
    state, calls, seq = mock_environment
    frames = [[control(ITEM["name"], "Text"), control("تفعيل الاشتراك")],
              [control("دخول لصفحة التفعيل")], [control("Active Method", "ComboBox")],
              [control("Paper Card", "ListItem")],
              [control("Active Method", "ComboBox", value="Paper Card"), control("بطاقة تفعيل")]]
    for index, controls in enumerate(frames):
        if index == 1:
            state.hwnd = 2
        assert not snapshot(seq, controls)
        assert len(calls) == index
        assert snapshot(seq, controls) == (index == 4)
        assert len(calls) == seq.index == index + 1


@pytest.mark.parametrize("reason", ["escape", "cover", "other_app", "deadline"])
def test_stop(mock_environment, reason):
    state, calls, seq = mock_environment
    controls = [control(ITEM["name"], "Text"), control("تفعيل الاشتراك")]
    snapshot(seq, controls)
    if reason == "escape":
        state.escape = 0x8000
    elif reason == "cover":
        state.cover = True
    elif reason == "deadline":
        seq.deadline = 0
    else:
        state.hwnd = 4
    with pytest.raises(flow.Stopped):
        snapshot(seq, controls)
    assert not calls


def test_classic_winforms_pane_roles():
    import winput
    assert winput.control_role("WindowsForms10.STATIC.app.0.234", "Pane") == "Text"
    assert winput.control_role("WindowsForms10.BUTTON.app.0.123", "Pane") == "Button"
    assert winput.control_role("WindowsForms10.COMBOBOX.app.0.555", "Pane") == "ComboBox"
    assert winput.control_role("WindowsForms10.EDIT.app.0.555", "Pane") == "Edit"
    assert winput.control_role("WindowsForms10.Window.0.234", "Pane") == "Pane"


def test_unnamed_method_requires_unique_exact_option():
    method = control("Cash", "ComboBox", offers_paper=True)
    unrelated = control("Cash", "ComboBox")
    assert flow.find_step(2, [unrelated], ITEM) is None
    assert flow.find_step(2, [method, unrelated], ITEM) is method
    with pytest.raises(flow.Stopped):
        flow.find_step(2, [method, method], ITEM)
