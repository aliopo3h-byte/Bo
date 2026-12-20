"""Exercise the actual UI Automation backend against a disposable WinForms window."""
import os
import subprocess
import time
from pathlib import Path

import winput
from activation import Sequence
import activation

FORM = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms,System.Drawing
$win = New-Object Windows.Forms.Form
$win.Text = 'Activation TEST 20759'
$win.StartPosition = 'Manual'
$win.Location = [Drawing.Point]::new(30,50)
$win.ClientSize = [Drawing.Size]::new(400,280)
function Add-Widget($kind, $title, $y) {
    $widget = New-Object "Windows.Forms.$kind"
    $widget.Text = $title
    $widget.AccessibleName = $title
    $widget.SetBounds(30, $y, 300, 35)
    $win.Controls.Add($widget)
    return $widget
}
$name = Add-Widget Label 'kat-13' 5
$activate = Add-Widget Button 'تفعيل الاشتراك' 50
$enter = Add-Widget Button 'دخول لصفحة التفعيل' 95
$enter.Visible = $false
$method = Add-Widget ComboBox 'Active Method' 140
$method.DropDownStyle = 'DropDownList'
[void]$method.Items.Add('Cash')
[void]$method.Items.Add('Paper Card')
$method.SelectedIndex = 0
$method.Visible = $false
$card = Add-Widget Button 'بطاقة تفعيل' 195
$card.Visible = $false
$activate.Add_Click({ $activate.Visible = $false; $enter.Visible = $true })
$enter.Add_Click({ $enter.Visible = $false; $method.Visible = $true })
$method.Add_SelectedIndexChanged({ $card.Visible = $method.SelectedIndex -eq 1 })
$card.Add_Click({ [IO.File]::WriteAllText($env:TEST_RESULT, $method.SelectedItem) })
$win.Add_Shown({ [IO.File]::WriteAllText($env:TEST_HWND, $win.Handle.ToString()) })
[Windows.Forms.Application]::Run($win)
"""


def exercise(tmp):
    ready = Path(tmp) / "hwnd"
    result = Path(tmp) / "clicked"
    host = subprocess.Popen(["powershell.exe", "-NoProfile", "-STA", "-Command", FORM],
                            env=dict(os.environ, TEST_HWND=str(ready), TEST_RESULT=str(result)))
    seq = None
    observed = set()
    find_step = activation.find_step

    def trace(index, controls, item, aliases):
        if index not in observed and controls:
            observed.add(index)
            print("mock step", index + 1, ascii(controls)[:2400], flush=True)
        return find_step(index, controls, item, aliases)

    activation.find_step = trace
    try:
        for _ in range(100):
            if ready.exists() and ready.stat().st_size:
                break
            time.sleep(.1)
        hwnd = int(ready.read_text(encoding="utf-8-sig"))
        assert winput.window_pid(hwnd) == host.pid
        assert winput.force_foreground(hwnd)
        seq = Sequence(hwnd, {"name": "حيدر", "sub": "kat-13"}, [""] * 5)
        while True:
            step = seq.index
            if seq.tick():
                break
            if step != seq.index:
                print("completed mock step", step + 1, flush=True)
                time.sleep(.4)
            time.sleep(.1)
        time.sleep(.5)
        assert result.read_text(encoding="utf-8-sig") == "Paper Card"
        print("PASS mock activation sequence incl. Paper Card", flush=True)
    finally:
        activation.find_step = find_step
        if seq:
            if seq.reader.error:
                print("mock reader", ascii(seq.reader.error))
            seq.reader.close()
        host.kill()
        host.wait()
