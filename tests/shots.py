"""Pictures of every window with made-up data, to look at a change (and for the README).

    python tests/shots.py <folder> [dark|light] [text size, 1.0-1.3]

Nothing of the person's is read or written: settings, history and keys are in a folder that is
thrown away, and nothing goes to the network.
"""
import datetime
import json
import math
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = tempfile.mkdtemp(prefix="airglide-shots-")
os.environ.update(XDG_CONFIG_HOME=f"{TMP}/config", XDG_DATA_HOME=f"{TMP}/data",
                  PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring")
for k in ("GROQ_API_KEY", "ANTHROPIC_API_KEY", "CLOUDFLARE_AI_TOKEN"):
    os.environ.pop(k, None)
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QObject  # noqa: E402
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from airglide import checks, claude_code, config, history, voice  # noqa: E402
from airglide.ui import icons  # noqa: E402
from airglide.ui.bar import Bar  # noqa: E402
from airglide.ui.theme import T  # noqa: E402
from airglide.ui.view import RowSpec, Shown, State, Work, compose  # noqa: E402

out, mode, scale = Path(sys.argv[1]), (sys.argv[2:] or ["dark"])[0], float((sys.argv[3:] or ["1"])[0])
out.mkdir(parents=True, exist_ok=True)
app = QApplication(sys.argv[:1])
T.start(mode, scale)
T.apply(app)
icons.load_apps()

# their data, all of it made up
for where, names in ((config, ("CONFIG_DIR", "DATA_DIR", "SETTINGS_FILE")), (history, ("FILE", "DATA_DIR")),
                     (voice, ("VOICE_DIR", "PROFILE_FILE", "CORRECTIONS_FILE", "SAMPLES_DIR", "MODEL_FILE"))):
    for name in names:
        p = getattr(where, name, None)
        if p is not None:
            setattr(where, name, Path(TMP) / Path(p).name)
config.get_groq_key = lambda: "gsk_abcdefghijklmnopqrstuvwx4Qz"
config.get_cloudflare_token = config.get_api_key = lambda: None
claude_code.logged_in, claude_code.claude_path = (lambda: True), (lambda: "/usr/bin/claude")
checks.have_model, checks.online = (lambda size: True), (lambda: True)
checks.ask_groq = checks.ask_anthropic = lambda key: .4
WIN = {"app": "zen", "desktopFile": "zen", "title": "Нова лента · Pull Request #42"}


class Listener:
    cloud, cloud_error, _model, model_size, language, closing = object(), "", object(), "small", "bg", None

    def engine_now(self):
        return "groq/whisper-large-v3"


class Host(QObject):
    """The controller, as far as the windows use it."""
    desktop_w, desktop_h, listening = 1920, 1080, False

    def __init__(self):
        super().__init__()
        self.settings = config.Settings(backend="subscription", my_words="T3 Code")
        self.listener, self.shortcuts_ok = Listener(), {"toggle": True, "talk": True}

    def busy(self):
        return False

    def __getattr__(self, name):
        if name.startswith("_") or name in ("read_keys", "bar"):
            raise AttributeError(name)
        return lambda *a, **k: None


def steps(t0, secs, *what):
    return [{"k": k, "text": x, "t": t0 + secs * (i + 1) / (len(what) + 1)} for i, (k, x) in enumerate(what)]


WORK = (("think", "Трябва да видя страницата с проверките."), ("tool", "Отварям «github.com»"),
        ("tool", "Натискам «#42 Нова лента»"), ("result", "read_text: All checks have passed. 4 successful checks."),
        ("say", "Проверките минаха, гледам и коментарите."), ("tool", "Чета текста «Коментари»"))
ANSWER = ("Всички проверки на **#42** минаха.\n\n- **tests**: 98 теста, 0 паднали\n- сглобяване за Mac: "
          "[доклад](https://github.com/)\n\nИма един отворен коментар в `bar.py`: предлага да се махне старият таймер.")


def diary():
    noon = datetime.datetime.now().replace(minute=0, second=0)
    rows = []

    def add(days, hour, ask, reply, secs=.4, app="zen", level="", did=(), **more):
        t = (noon - datetime.timedelta(days=days)).replace(hour=hour, minute=(hour * 17) % 60).timestamp()
        rows.append({"t": t, "ask": ask, "reply": reply, "did": [], "app": app, "secs": secs, "level": level,
                     **({"steps": steps(t - secs, secs, *did)} if did else {}), **more})
    add(3, 11, "🤖 Качи версия 1.4.1 във вътрешния тест", "Качена е. Няма предупреждения.", 1210, "T3 Code → Airglide", "run",
        WORK, run="20261222-110500-aaaa")
    add(1, 18, "намери влак до Пловдив за утре сутринта", "Има влак в 7:10 и в 8:40. Вторият е по-бърз: 2 ч 25 мин.", 140,
        "zen", "deep", WORK[:3])
    add(1, 19, "отвори Gmail", "Готово.")
    add(1, 20, "колко е 15% от 1240", "15% от 1240 = 186", .2, "")
    now = time.time()
    for ago, ask, reply, secs, where, level, did, more in (
            (9000, "подреди изтеглените файлове по вид", "Готово: 48 файла в 5 папки.", 95, "org.kde.dolphin", "deep", WORK[:3], {}),
            (6500, "напиши на Мария, че файлът е качен", "Изпратих: „Мария, файлът е в общата папка.“", 65, "viber", "quick",
             WORK[:2], {}),
            (4000, "🤖 Провери статуса на 1.4.2 в конзолата", "Версия 1.4.2 чака преглед.", 410, "T3 Code → Airglide", "run", WORK,
             {"run": "20261227-101500-abcd"}),
            (2500, "натисни Export в отчета", "За да продължа, трябва да влезеш в профила си.", 34, "zen", "quick", WORK[:2],
             {"status": "need"}),
            (900, "Провери дали минаха тестовете на последния pull request", ANSWER, 66, "zen", "deep", WORK, {}),
            (200, "скролни надолу", "Готово.", .3, "zen", "", (), {})):
        rows.append({"t": now - ago, "ask": ask, "reply": reply, "did": [], "app": where, "secs": secs, "level": level,
                     **({"steps": steps(now - ago - secs, secs, *did)} if did else {}), **more})
    history.FILE.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def settle(secs=.3, each=None):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        if each:
            each()
        time.sleep(.01)


def bars():
    now = time.time()
    t0 = now - 66
    done = steps(t0, 60, *WORK)
    base = dict(now=now, target="Zen", win=WIN, engine="Groq · large-v3")
    work = dict(ask="Провери дали минаха тестовете на последния pull request", started=t0, steps=done, app="Zen", win=WIN)
    recent = [("За Zen", [RowSpec("Обобщи тази страница", "page"), RowSpec("Провери дали минаха тестовете", "page")]),
              ("Последно поискано", [RowSpec("Намери влак до Пловдив утре сутринта", "history", "вчера"),
                                     RowSpec("отвори Gmail", "history", "10:44")])]
    left = [State(**base, typing=True, rows=recent),
            State(**base, listening=True, heard="Провери дали минаха тестовете на последния pull request.", closing=(1.6, 2.5, "quiet")),
            State(**base, work=Work(**work, status="Гледам екрана…"), details=False),
            State(**base, question="Да изпратя ли на Мария във Viber: „Ще закъснея с десет минути“?", work=Work(**work)),
            State(**base, shown=Shown("Готово.", "отвори YouTube", .4, [], 0, "Zen", WIN, model=False))]
    right = [State(**base, work=Work(**work, status="Чета текста…"), queue=[(5, "После го изпрати на Мария във Viber")]),
             State(**base, shown=Shown(ANSWER, work["ask"], 66, done, t0, "Zen", WIN)),
             State(**base, shown=Shown("Лимитът на абонамента е изчерпан засега: resets 6pm", work["ask"], 2, [], 0, "Zen", WIN))]
    cols = []
    for col in (left, right):
        pics = []
        for s in col:
            b = Bar()
            b.show_view(compose(s))
            b.show()
            b.reveal()
            listens = b.view.line in ("listen", "land", "follow")
            settle(1.8 if listens else .4, lambda b=b: b.line.set_level(.25 + .7 * abs(math.sin(time.time() * 5))))
            pics.append(b.grab())
            b.hide()
        cols.append(pics)
    k, gap = cols[0][0].devicePixelRatio(), 26         # the shadows may lie over each other
    w = cols[0][0].width() / k
    h = max(sum(p.height() / k - gap for p in c) for c in cols) + gap
    img = QImage(round(2 * w * k), round(h * k), QImage.Format_RGB32)
    img.setDevicePixelRatio(k)
    p = QPainter(img)
    g = QLinearGradient(0, 0, 2 * w, h)
    for at, c in ((0, "#6f93a3" if T.dark else "#dfeaee"), (1, "#8d7f86" if T.dark else "#f3e6df")):
        g.setColorAt(at, QColor(c))
    p.fillRect(0, 0, round(2 * w), round(h), g)
    for i, c in enumerate(cols):
        y = (h - sum(q.height() / k - gap for q in c) - gap) / 2
        for q in c:
            p.drawPixmap(round(i * w), round(y), q)
            y += q.height() / k - gap
    p.end()
    save("bar", img)


def save(name, pic):
    path = out / f"{name}-{mode}{'' if scale == 1 else f'-{scale}'}.png"
    pic.save(str(path))
    print(path, pic.width(), "×", pic.height(), flush=True)


def windows():
    from airglide.ui.help_win import HelpWindow
    from airglide.ui.history_win import HistoryWindow
    from airglide.ui.settings_win import KINDS, SettingsWindow
    from airglide.ui.voice_win import VoiceWindow
    from airglide.ui.welcome_win import WelcomeWindow
    host = Host()
    for name, make in (("history", HistoryWindow), ("voice", VoiceWindow), ("help", HelpWindow), ("welcome", WelcomeWindow)):
        w = make(host)
        w.open()
        settle(.9)
        if name == "history":
            w._pick(next(i for i in w.items if "pull request" in i.ask))
            settle()
        save(name, w.grab())
        w.close()
    w = SettingsWindow(host)
    w.open()
    for page in KINDS:
        w.show_page(page)
        settle(2.5 if page == "check" else .5)
        save(f"settings-{page}", w.grab())
    w.close()


diary()
bars()
windows()
os._exit(0)          # threads of the check-up may still wait for something
