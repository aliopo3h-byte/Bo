"""Read visible controls from the selected Windows application. Only the UI thread clicks."""
import json
import os
import queue
import re
import subprocess
import threading
import time

from excel_reader import normalize_ar
import winput

STEPS = (
    ("تفعيل الاشتراك", "تفعيل اشتراك", "Activate subscription"),
    ("دخول لصفحة التفعيل", "دخول لصفحة تفعيل", "دخول لصفحه تفعيل", "الدخول لصفحة التفعيل",
     "دخول إلى صفحة التفعيل", "الدخول إلى صفحة التفعيل", "دخول", "Enter activation page"),
    ("Active Method", "Activate Method", "Activation Method", "طريقة التفعيل", "اكتف ميثود"),
    ("Paper Card", "PaperCard", "بيبر كارد", "بطاقة ورقية", "كارت ورقي"),
    ("بطاقة تفعيل", "بطاقة التفعيل", "Activation Card"),
)


class Stopped(Exception):
    pass


def label(s):
    return re.sub(r"[\W_]+", "", normalize_ar(s))


def identity(s):
    return " ".join(s.casefold().split())


def find_step(index, controls, item, aliases=None):
    """Never match a substring, a disabled control, an edit echo or a hidden row."""
    names = {label(x) for x in STEPS[index]}
    if aliases and aliases[index].strip():
        names.add(label(aliases[index]))
    visible = [c for c in controls if c["enabled"] and c["w"] > 0 and c["h"] > 0]
    allowed = {"Button", "Hyperlink", "MenuItem", "Text", "Custom", "SplitButton",
               "RadioButton", "TabItem", "ListItem", "CheckBox", "Image"}
    if index == 2:
        allowed.add("ComboBox")
    hits = [c for c in visible if c["kind"] in allowed and label(c["name"]) in names]
    if index == 2:
        # A separate caption immediately beside a dropdown is common in WinForms.
        combos = [c for c in visible if c["kind"] == "ComboBox"]
        direct = [c for c in hits if c["kind"] == "ComboBox"]
        if direct:
            hits = direct
        elif not hits:
            hits = [c for c in combos if c.get("offers_paper")]
        elif len(hits) == 1 and hits[0]["kind"] == "Text":
            h = hits[0]
            hits = [c for c in combos if abs(c["y"] - h["y"]) < max(c["h"], h["h"])
                    and abs(c["x"] - h["x"]) < (c["w"] + h["w"]) / 2 + 100]
    elif index == 3:
        # Some dropdowns appear both in the app subtree and in an owned popup.
        hits = list({(c["x"], c["y"], c["kind"]): c for c in hits}.values())
        choices = [c for c in hits if c["kind"] in ("ListItem", "MenuItem", "RadioButton")]
        if choices:
            hits = choices
    # A label inside its button represents a single target.
    hits = [c for c in hits if c["kind"] != "Text" or not any(
        b["kind"] != "Text" and abs(b["x"] - c["x"]) <= b["w"]/2
        and abs(b["y"] - c["y"]) <= b["h"]/2 for b in hits)]
    if len(hits) > 1:
        raise Stopped("أكثر من نتيجة أو زر مطابق. راجع المشترك.")
    if not hits:
        return None
    hit = hits[0]
    if index == 0:
        # Match a result, not the text we have just typed into the search box.
        ids = [identity(s) for s in (item["sub"], item["name"]) if s]
        for key in ids:
            matches = [c for c in visible if c["kind"] in
                       ("Text", "DataItem", "ListItem", "Custom", "Hyperlink")
                       and key in (identity(c["name"]), identity(c["value"]))]
            if len(matches) > 1:
                raise Stopped("تكررت بيانات المشترك في النتائج.")
            if matches:
                break
        else:
            return None
    if index == 4:
        paper = {label(x) for x in STEPS[3]}
        if aliases and aliases[3].strip():
            paper.add(label(aliases[3]))
        if any(c["kind"] == "ListItem" and label(c["name"]) in paper and not c["selected"]
               for c in visible):
            return None
        if not any((label(c["value"]) in paper or label(c["name"]) in paper)
                   and (c["kind"] in ("ComboBox", "Text", "Edit", "Button") or c["selected"])
                   for c in visible):
            return None
    return hit


# Windows' built-in UI Automation reader. No Excel or subscriber text is inserted into
# commands. Only numeric window handles go to stdin. The reader has no click capability.
_READER = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes,WindowsBase
$ae = [System.Windows.Automation.AutomationElement]
while ($null -ne ($line = [Console]::ReadLine())) {
    $rows = [Collections.Generic.List[object]]::new()
    try {
        foreach ($id in $line.Split(',')) {
            $root = $ae::FromHandle([IntPtr]::new([long]$id))
            if (!$root) { continue }
            $elements = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants,
                [System.Windows.Automation.Condition]::TrueCondition)
            foreach ($el in $elements) {
                $c = $el.Current
                $r = $c.BoundingRectangle
                if ($c.IsOffscreen -or $r.IsEmpty -or $r.Width -lt 1 -or $r.Height -lt 1) { continue }
                $kind = $c.ControlType.ProgrammaticName.Split('.')[-1]
                $value = ''
                $sel = $false
                if ($kind -in 'Custom','DataItem','ListItem') {
                    try { $value = $el.GetCurrentPropertyValue([System.Windows.Automation.ValuePattern]::ValueProperty) }
                    catch { $value = '' }
                }
                if ($kind -eq 'ComboBox') {
                    try { $value = $el.GetCurrentPropertyValue([System.Windows.Automation.ValuePattern]::ValueProperty) }
                    catch { $value = '' }
                    try {
                    $pat = $null
                    if ($el.TryGetCurrentPattern([System.Windows.Automation.SelectionPattern]::Pattern,[ref]$pat)) {
                        $selected = $pat.Current.GetSelection()
                        if ($selected.Length -eq 1) { $value = $selected[0].Current.Name }
                    }
                    } catch {}
                }
                if ($kind -in 'ListItem','RadioButton') {
                    $sel = $el.GetCurrentPropertyValue([System.Windows.Automation.SelectionItemPattern]::IsSelectedProperty)
                }
                $rows.Add(@{hwnd=[long]$c.NativeWindowHandle;name=[string]$c.Name;kind=$kind;enabled=$c.IsEnabled;value=[string]$value;
                    selected=[bool]$sel;x=[int]($r.X+$r.Width/2);y=[int]($r.Y+$r.Height/2);
                    w=[int]$r.Width;h=[int]$r.Height})
            }
        }
        $outputRows = $rows.ToArray()
        $json = ConvertTo-Json -InputObject $outputRows -Depth 3 -Compress
        [Console]::WriteLine([string]$json)
    } catch {
        $json = ConvertTo-Json -InputObject @{error=$_.Exception.Message;line=$_.InvocationInfo.ScriptLineNumber} -Compress
        [Console]::WriteLine([string]$json)
    }
}
"""


class Reader:
    def __init__(self):
        ps = os.path.join(os.environ["SystemRoot"], "System32", "WindowsPowerShell",
                          "v1.0", "powershell.exe")
        self.process = subprocess.Popen(
            [ps, "-NoProfile", "-NonInteractive", "-Command", _READER],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW)
        self.error = None
        self.results = queue.Queue()
        threading.Thread(target=self._collect, daemon=True).start()

    def _collect(self):
        try:
            for line in self.process.stdout:
                result = json.loads(line.lstrip("\ufeff"))
                if isinstance(result, dict) and "error" in result:
                    self.error = result
                    result = []
                self.results.put(result)
        finally:
            self.results.put(None)

    def request(self, handles):
        self.process.stdin.write(",".join(map(str, handles)) + "\n")
        self.process.stdin.flush()

    def close(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(timeout=2)
        self.process.stdin.close()


class Sequence:
    """One pending snapshot at a time. Check foreground, PID and coordinates before every click."""
    def __init__(self, hwnd, item, aliases):
        self.pid = winput.window_pid(hwnd)
        self.origin = hwnd
        self.item = item
        self.aliases = aliases
        self.reader = Reader()
        self.index = 0
        self.pending = None
        self.deadline = time.monotonic() + 15
        self.previous = None

    def windows(self):
        fg = winput.user32.GetForegroundWindow()
        if not fg or winput.window_pid(fg) != self.pid:
            raise Stopped("تغيّرت نافذة البرنامج.")
        if self.index == 0 and fg != self.origin:
            raise Stopped("تغيّرت نافذة البحث.")
        return (fg, *winput.popups(fg, self.pid))

    def enrich(self, controls, handles):
        native_rows = []
        allowed = list(handles)
        for c in controls:
            hwnd = c.get("hwnd")
            if not hwnd or winput.window_pid(hwnd) != self.pid:
                continue
            c["kind"] = winput.control_role(winput.window_class(hwnd), c["kind"])
            if c["kind"] == "ComboBox" and self.index == 2:
                c["offers_paper"] = winput.combo_has_option(hwnd, (*STEPS[3], self.aliases[3]))
            if c["kind"] == "ComboBox" and self.index >= 3:
                value, popup, rows = winput.native_combo(hwnd)
                if value:
                    c["value"] = value
                if popup and rows:
                    if popup not in allowed:
                        allowed.append(popup)
                    native_rows.extend(rows)
        if native_rows:
            controls = [c for c in controls if c["kind"] != "ListItem"] + native_rows
        return controls, tuple(allowed)

    def tick(self):
        if winput.user32.GetAsyncKeyState(0x1B) & 0x8000:
            raise Stopped("أوقفت المتابعة.")
        if time.monotonic() > self.deadline:
            reason = ("تأكد من تطابق الاسم أو الاشتراك وظهور زر التفعيل." if self.index == 0
                      else "تعذّر التحقق من اختيار البطاقة أو زرها." if self.index == 4
                      else "لم يظهر الزر المطلوب.")
            raise Stopped(reason)
        handles = self.windows()
        if not self.pending:
            self.pending = handles
            self.reader.request(handles)
            return False
        try:
            controls = self.reader.results.get_nowait()
        except queue.Empty:
            return False
        if controls is None:
            raise Stopped("تعذّرت قراءة عناصر ويندوز.")
        requested, self.pending = self.pending, None
        if requested != handles:
            self.previous = None
            return False
        controls, allowed = self.enrich(controls, handles)
        hit = find_step(self.index, controls, self.item, self.aliases)
        position = (allowed, hit["x"], hit["y"], hit["kind"]) if hit else None
        # Wait for the same control in two successive snapshots (page transitions).
        if not hit or position != self.previous:
            self.previous = position
            return False
        x, y = hit["x"], hit["y"]
        if hit["kind"] == "ComboBox":
            x += max(0, hit["w"] // 2 - 10)
        if self.windows() != handles or winput.root_at(x, y) not in allowed:
            raise Stopped("الزر مغطى بنافذة أخرى.")
        if not winput.click(x, y, allowed=allowed):
            raise Stopped("تعذّر الضغط على الزر.")
        self.index += 1
        self.previous = None
        self.deadline = time.monotonic() + 12
        return self.index == len(STEPS)
