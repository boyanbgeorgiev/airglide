"""The keys in KWallet: also right after a login, when KWallet has not started yet."""
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import keyring
from keyring.errors import PasswordDeleteError

from airglide import config, kwallet

GROQ = ("airglide", config.GROQ_USER)
ERROR = "org.freedesktop.DBus.Error."


class BusError(Exception):
    def __init__(self, name):
        super().__init__(name)
        self.name = ERROR + name

    def get_dbus_name(self):
        return self.name


class Daemon:
    """The session bus with KWallet on it, as KWallet 6.31 answers."""

    def __init__(self):
        self.versions, self.error = (6, 5), "ServiceUnknown"      # no such version: this error
        self.enabled, self.locked, self.elsewhere = True, False, False
        self.handles, self.asked, self.items = set(), 0, {GROQ: "gsk_saved"}
        self.answer = threading.Event()        # the person has answered the question for the password
        self.answer.set()

    def call_blocking(self, name, path, interface, method, signature, args, timeout):
        if name == "org.freedesktop.secrets":
            return "/default" if method == "ReadAlias" else self.locked
        if not any(name.endswith(f"kwalletd{v}") and path.endswith(f"kwalletd{v}") for v in self.versions):
            raise BusError(self.error)
        return getattr(self, method)(*args)

    def networkWallet(self):
        return "kdewallet"

    def isEnabled(self):
        return self.enabled

    def isOpen(self, which):
        return which in self.handles if isinstance(which, int) else bool(self.handles)

    def open(self, wallet, window, app):
        self.asked += self.locked
        self.answer.wait(5)
        if self.locked:
            return -1
        self.handles.add(len(self.handles) + 1)
        return len(self.handles)

    def hasEntry(self, handle, folder, key, app):
        return handle in self.handles and (folder, key) in self.items

    def readPassword(self, handle, folder, key, app):
        return self.items[folder, key]

    def writePassword(self, handle, folder, key, value, app):
        self.items[folder, key] = value

    def removeEntry(self, handle, folder, key, app):
        self.items.pop((folder, key), None)


class Ring:
    """Another keyring the library knows."""
    def __init__(self):
        self.items = {}

    def get_password(self, *k):
        return self.items.get(k)

    def set_password(self, service, user, value):
        self.items[service, user] = value

    def delete_password(self, *k):
        if self.items.pop(k, None) is None:
            raise PasswordDeleteError


class LibraryKWallet(Ring):
    """The library's own KWallet, which would ask a second time."""
    __module__ = "keyring.backends.kwallet"

    def get_password(self, *k):
        raise AssertionError("KWallet was asked already")

    delete_password = set_password = get_password


class Keys(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.bus, self.other = Daemon(), Ring()
        self.wallet = kwallet.KWallet()
        self.wallet.bus = self.bus
        self.library = mock.Mock(backends=[LibraryKWallet(), self.other])
        env = {k: v for k, v in os.environ.items() if k not in ("GROQ_API_KEY", "CLOUDFLARE_AI_TOKEN",
                                                               "PYTHON_KEYRING_BACKEND")}
        for p in (mock.patch.dict(os.environ, {**env, "XDG_CURRENT_DESKTOP": "KDE"}, clear=True),
                  mock.patch.object(config.sys, "platform", "linux"),
                  mock.patch.object(keyring, "get_keyring", lambda: self.library),
                  mock.patch.multiple(config, CONFIG_DIR=self.dir, wallet=self.wallet, unread=set())):
            p.start()
            self.addCleanup(p.stop)

    def test_read_from_kwallet(self):
        self.assertEqual(config.get_groq_key(), "gsk_saved")
        self.assertFalse(config.unread)
        config.get_groq_key()
        self.assertEqual(len(self.bus.handles), 1)

    def test_plasma_5(self):
        self.bus.versions = (5,)
        self.assertEqual(config.get_groq_key(), "gsk_saved")

    def test_no_such_key(self):
        self.bus.items.clear()
        self.assertIsNone(config.get_groq_key())
        self.assertFalse(config.unread)
        self.other.items[GROQ] = "gsk_elsewhere"
        self.assertEqual(config.get_groq_key(), "gsk_elsewhere")

    def test_kwallet_was_restarted(self):
        config.get_groq_key()
        self.bus.handles.clear()
        self.assertEqual(config.get_groq_key(), "gsk_saved")

    def test_locked_and_opened_later(self):
        self.bus.locked = True
        self.assertIsNone(config.get_groq_key())
        self.assertIsNone(config.get_cloudflare_token())
        self.assertEqual(config.unread, {config.GROQ_USER, config.CLOUDFLARE_USER})
        self.assertEqual(self.bus.asked, 1, "one question for all the keys")
        self.assertFalse(self.wallet.is_open())
        self.bus.locked = False                       # by another app: KWallet itself does not count that
        self.assertTrue(self.wallet.is_open())
        self.assertEqual(config.get_groq_key(), "gsk_saved")
        self.assertEqual(config.unread, {config.CLOUDFLARE_USER})

    def test_asked_again_after_a_while(self):
        self.bus.locked = True
        config.get_groq_key()
        self.wallet.refused -= kwallet.PAUSE
        config.get_groq_key()
        self.assertEqual(self.bus.asked, 2)

    def test_a_password_typed_slowly(self):
        self.bus.answer.clear()
        got = []
        t = threading.Thread(target=lambda: got.append(config.get_groq_key()))
        t.start()
        time.sleep(.1)
        a = time.monotonic()
        self.assertFalse(self.wallet.is_open())       # does not wait behind the question
        self.assertLess(time.monotonic() - a, .5)
        self.bus.answer.set()
        t.join(5)
        self.assertEqual(got, ["gsk_saved"])

    def test_the_wait_is_long_enough_to_type(self):
        waits = {}
        ask = self.bus.call_blocking
        self.bus.call_blocking = lambda *a, timeout: (waits.__setitem__(a[3], timeout), ask(*a, timeout=timeout))[1]
        config.get_groq_key()
        self.assertGreaterEqual(min(waits["open"], waits["networkWallet"], waits["isEnabled"]), 120)
        self.wallet.is_open()
        self.assertLessEqual(max(waits["isOpen"], waits["networkWallet"]), 5)

    def test_no_answer(self):
        self.bus.versions, self.bus.error = (), "NoReply"
        self.assertIsNone(config.get_groq_key())
        self.assertIn(config.GROQ_USER, config.unread)

    def test_without_kwallet(self):
        for error in ("ServiceUnknown", "NameHasNoOwner", "Spawn.ChildExited"):
            with self.subTest(error):
                self.bus.versions, self.bus.error = (), error
                self.library.backends = [self.other]
                self.other.items.clear()
                self.assertIsNone(config.get_groq_key())
                self.assertFalse(config.unread)
                self.assertTrue(self.wallet.is_open())        # nothing to wait for
                self.assertEqual(config.set_groq_key("gsk_x"), "keyring")
                self.assertEqual((config.get_groq_key(), self.other.items[GROQ]), ("gsk_x", "gsk_x"))

    def test_switched_off(self):
        self.bus.enabled = False
        self.library.backends = [self.other]
        self.other.items[GROQ] = "gsk_elsewhere"
        self.assertEqual(config.get_groq_key(), "gsk_elsewhere")
        self.assertEqual(self.bus.asked, 0)

    def test_a_new_key_wins_over_the_old_one_in_a_locked_wallet(self):
        self.bus.locked = True
        self.assertEqual(config.set_groq_key("gsk_new"), "file")
        self.assertEqual(config.get_groq_key(), "gsk_new")
        self.bus.locked = False
        self.wallet.refused -= kwallet.PAUSE
        self.assertEqual(config.get_groq_key(), "gsk_new")
        self.assertEqual(config.set_groq_key("gsk_newer"), "keyring")
        self.assertFalse((self.dir / "groq_key").exists())
        self.assertEqual(config.get_groq_key(), "gsk_newer")

    def test_other_desktops_use_the_library(self):
        self.library.backends = [self.other]
        self.other.items[GROQ] = "gsk_library"
        self.bus.call_blocking = mock.Mock(side_effect=AssertionError)
        for desktop, platform in (("GNOME", "linux"), ("KDE", "darwin")):
            with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": desktop}), \
                    mock.patch.object(config.sys, "platform", platform):
                self.assertEqual(config.get_groq_key(), "gsk_library")

    def test_one_keyring_alone(self):
        self.library = self.other
        self.bus.items.clear()
        self.other.items[GROQ] = "gsk_library"
        self.assertEqual(config.get_groq_key(), "gsk_library")

    def test_removed_everywhere(self):
        for there in ({GROQ: "a"}, {}):
            self.bus.items, self.other.items = dict(there), {GROQ: "gsk_old"}
            file = self.dir / "groq_key"
            file.write_text("gsk_older")
            self.assertTrue(config.forget_secret(config.GROQ_USER, file))
            self.assertIsNone(config.get_groq_key())
            self.assertEqual((self.bus.items, self.other.items, file.exists()), ({}, {}, False))

    def test_not_removed_from_a_closed_wallet(self):
        self.bus.locked = True
        self.assertFalse(config.forget_secret(config.GROQ_USER, self.dir / "groq_key"))


if __name__ == "__main__":
    unittest.main()
