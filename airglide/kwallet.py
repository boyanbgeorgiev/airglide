"""The keys in KWallet, asked for directly.

The keyring library is not enough on KDE. It looks only once which keyrings there are, and KWallet
counts if it is already running. After a login it is not, until somebody asks for it: Airglide had
no keys until its next start. Asked by its name, as here, D-Bus starts it.

A locked KWallet asks the person for its password and answers nobody until then. So it has a
connection of its own (the shared one also carries the shortcuts and the windows), and it is
never asked in the interface thread. The keys are where the library keeps them.
"""
from __future__ import annotations

import sys
import threading
import time

WAIT = 180.0          # s for one answer: the password may have to be typed first
PAUSE = 20.0          # s after a "no" without another question (there are several keys)


class Closed(Exception):
    """KWallet is there, but it stays closed."""


class Missing(Exception):
    """There is no KWallet, or it is switched off."""


def _nobody(e: Exception) -> bool:
    name = getattr(e, "get_dbus_name", str)() or ""
    return name.removeprefix("org.freedesktop.DBus.Error.").startswith(("ServiceUnknown", "NameHasNoOwner", "Spawn."))


class KWallet:
    def __init__(self):
        self.bus = None
        self.version = 0                    # of the service that answered: 6 or 5
        self.handle = -1
        self.refused = -PAUSE               # when it last stayed closed
        self.lock = threading.RLock()
        self.app = sys.argv[0] or "Airglide"    # as the library names it: what they allowed stays allowed

    def _ask(self, method: str, signature: str = "", *args, wait: float = WAIT):
        if self.bus is None:
            try:
                import dbus
                from dbus.mainloop import NULL_MAIN_LOOP
                self.bus = dbus.SessionBus(private=True, mainloop=NULL_MAIN_LOOP)
            except Exception as e:           # no dbus for Python, no session
                raise Missing from e
        for v in (self.version,) if self.version else (6, 5):
            try:
                out = self.bus.call_blocking(f"org.kde.kwalletd{v}", f"/modules/kwalletd{v}", "org.kde.KWallet",
                                             method, signature, args, timeout=wait)
            except Exception as e:
                if _nobody(e):
                    continue
                raise Closed(str(e)) from e
            self.version = v
            return out
        self.version = 0
        raise Missing

    def is_open(self) -> bool:
        """Would the keys come without a question to the person? Asks them nothing itself."""
        if not self.lock.acquire(blocking=False):
            return False                     # somebody is waiting for it to open
        try:
            if self._ask("isOpen", "s", self._ask("networkWallet", wait=2), wait=2):
                return True
            # Opened by an app that knows only the Secret Service: KWallet does not count that.
            secrets = "org.freedesktop.secrets"
            path = self.bus.call_blocking(secrets, "/org/freedesktop/secrets", "org.freedesktop.Secret.Service",
                                          "ReadAlias", "s", ("default",), timeout=2)
            return str(path) != "/" and not self.bus.call_blocking(
                secrets, path, "org.freedesktop.DBus.Properties", "Get", "ss",
                ("org.freedesktop.Secret.Collection", "Locked"), timeout=2)
        except Missing:
            return True
        except Exception:
            return False
        finally:
            self.lock.release()

    def open(self) -> bool:
        """Open it; it may ask for its password. False where there is none, Closed when it stays closed."""
        with self.lock:
            try:
                if self.handle >= 0 and self._ask("isOpen", "i", self.handle):
                    return True
                if time.monotonic() - self.refused < PAUSE and not self.is_open():
                    raise Closed("asked a moment ago")
                if not self._ask("isEnabled"):
                    return False
                self.handle = int(self._ask("open", "sxs", self._ask("networkWallet"), 0, self.app))
                if self.handle < 0:
                    raise Closed("the answer was no")
                self.refused = -PAUSE
                return True
            except Missing:
                return False
            except Closed as e:
                if str(e) != "asked a moment ago":
                    self.refused = time.monotonic()
                raise

    # what a keyring of the library has
    def get_password(self, service: str, user: str) -> str | None:
        with self.lock:
            where = (self.handle, service, user, self.app)
            return str(self._ask("readPassword", "isss", *where)) if self._ask("hasEntry", "isss", *where) else None

    def set_password(self, service: str, user: str, value: str) -> None:
        with self.lock:
            self._ask("writePassword", "issss", self.handle, service, user, value, self.app)

    def delete_password(self, service: str, user: str) -> None:
        with self.lock:
            self._ask("removeEntry", "isss", self.handle, service, user, self.app)
