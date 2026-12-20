"""معايرة الخطوات: يسجّل المستخدم مواضع الأزرار الخمسة مرة واحدة (F8 فوق كل زر)،
ثم يكرر المساعد النقرات بالترتيب بعد كل بحث. لا يعتمد على أسماء الأزرار إطلاقاً،
لذلك يعمل مع صفحات الويب المدمجة والواجهات التي لا تكشف عناصرها لويندوز."""
import re
import time

import winput
from activation import Stopped

VK_F8, VK_ESCAPE = 0x77, 0x1B

STEP_TITLES = ("تفعيل الاشتراك", "دخول لصفحة التفعيل", "Active Method", "Paper Card", "بطاقة تفعيل")
HINTS = (
    "ضع المؤشر فوق «تفعيل الاشتراك» ثم اضغط F8، بعدها اضغط الزر بنفسك",
    "ضع المؤشر فوق «دخول لصفحة التفعيل» ثم اضغط F8، بعدها اضغط الزر بنفسك",
    "ضع المؤشر فوق قائمة Active Method ثم اضغط F8، بعدها افتح القائمة بنفسك",
    "ضع المؤشر فوق خيار Paper Card ثم اضغط F8، بعدها اخترها بنفسك",
    "ضع المؤشر فوق «بطاقة تفعيل» ثم اضغط F8 (لا تضغطها)",
)
# الانتظار بالثواني بعد كل نقرة (الصفحة تحتاج وقتاً أطول لتُحمَّل)
WAITS = (1.2, 3.0, 0.9, 0.9, 0.0)
START_DELAY = 1.0
SPEEDS = {"سريع": 0.6, "عادي": 1.0, "بطيء": 1.8}


def norm_class(cls):
    """أصناف WinForms تنتهي بلاحقة تتغير بين التشغيلات (_r6_ad1)."""
    return re.sub(r"_r\d+_ad\d+$", "", cls or "")


def capture_point(api=winput):
    """يلتقط موضع المؤشر الحالي. يرجع (نقطة, pid, رسالة_خطأ)."""
    x, y = api.get_cursor()
    hwnd = api.root_at(x, y)
    if not hwnd:
        return None, None, "لم أجد نافذة تحت المؤشر."
    pid = api.window_pid(hwnd)
    if pid == api.own_pid():
        return None, None, "المؤشر فوق نافذة المساعد. ضعه فوق برنامج الاشتراكات."
    anchor = api.owner_root(hwnd)
    l, t, r, b = api.window_rect(anchor)
    w, h = max(1, r - l), max(1, b - t)
    point = {"title": api.window_title(anchor), "cls": api.window_class(anchor),
             "size": [w, h], "rel": [x - l, y - t], "frac": [(x - l) / w, (y - t) / h]}
    return point, pid, None


def resolve_point(api, point, pid):
    """يحوّل النقطة المسجلة إلى (hwnd, x, y) على الشاشة الآن، أو None."""
    wins = api.top_windows(pid)
    want = norm_class(point.get("cls"))
    same_class = [h for h in wins if norm_class(api.window_class(h)) == want]
    same_title = [h for h in same_class if api.window_title(h) == point.get("title")]
    pool = same_title or same_class or (wins[:1] if len(wins) == 1 else [])
    if not pool:
        return None
    hwnd = pool[0]
    l, t, r, b = api.window_rect(hwnd)
    w, h = max(1, r - l), max(1, b - t)
    if [w, h] == list(point.get("size", [])):
        x, y = l + point["rel"][0], t + point["rel"][1]
    else:  # تغيّر حجم النافذة: نستعمل النسبة
        x, y = l + point["frac"][0] * w, t + point["frac"][1] * h
    return hwnd, int(x), int(y)


def valid_points(points):
    if not isinstance(points, list) or len(points) != len(STEP_TITLES):
        return False
    return all(isinstance(p, dict) and {"title", "cls", "size", "rel", "frac"} <= set(p)
               and len(p["size"]) == 2 and len(p["rel"]) == 2 and len(p["frac"]) == 2
               for p in points)


class Recorder:
    """يُستدعى poll() كل 50 ملّي ثانية. F8 يلتقط الموضع، وتجاهل الضغط المستمر."""
    def __init__(self, api=winput):
        self.api = api
        self.points = []
        self.pid = None
        self.held = False

    @property
    def index(self):
        return len(self.points)

    def poll(self):
        """يرجع None أو ('error', نص) أو ('point', رقم) أو ('done', None)."""
        if not self.api.key_down(VK_F8):
            self.held = False
            return None
        if self.held:
            return None
        self.held = True
        point, pid, err = capture_point(self.api)
        if err:
            return "error", err
        if self.pid is not None and pid != self.pid:
            return "error", "هذا الموضع من برنامج آخر. سجّل كل الأزرار من برنامج الاشتراكات."
        self.pid = pid
        self.points.append(point)
        if len(self.points) == len(STEP_TITLES):
            return "done", None
        return "point", len(self.points)


class _NoReader:
    def close(self):
        pass


class MacroSequence:
    """نفس واجهة Sequence: tick() يرجع True عند انتهاء الخطوات الخمس."""
    total = len(STEP_TITLES)

    def __init__(self, hwnd, points, speed=1.0, api=winput, clock=time.monotonic):
        self.api = api
        self.clock = clock
        self.pid = api.window_pid(hwnd)
        self.points = points
        self.speed = speed
        self.index = 0
        self.reader = _NoReader()
        self.ready_at = clock() + START_DELAY * speed

    def tick(self):
        if self.api.key_down(VK_ESCAPE):
            raise Stopped("أوقفت المتابعة.")
        if self.clock() < self.ready_at:
            return False
        fg = self.api.foreground()
        if not fg or self.api.window_pid(fg) != self.pid:
            raise Stopped("تغيّرت نافذة البرنامج.")
        target = resolve_point(self.api, self.points[self.index], self.pid)
        if not target:
            raise Stopped("لم أجد نافذة هذه الخطوة. أعد معايرة الخطوات.")
        _, x, y = target
        if not self.api.click_in_process(x, y, self.pid):
            raise Stopped("الموضع مغطى بنافذة أخرى أو تعذّر الضغط.")
        self.index += 1
        self.ready_at = self.clock() + WAITS[self.index - 1] * self.speed
        return self.index == self.total
