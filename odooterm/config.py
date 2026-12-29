"""Connection profiles in ``~/.config/odooterm/config.ini``. Passwords are never stored."""

from __future__ import annotations

import configparser
import os
from dataclasses import dataclass, field
from pathlib import Path

from .rpc import normalize_url


#: Dutch names in files written by earlier versions
OLD_NAMES = {"scherm": "screen", "thema": "theme", "laatste": "last", "profiel": "profile", "gebruiker": "user",
             "groen": "green", "wit": "white"}


def default_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or "~/.config"
    return Path(base).expanduser() / "odooterm" / "config.ini"


def _minutes(text: str) -> int:
    """Someone who wrote something unreadable here does want a lock."""
    try:
        return max(0, int(text))
    except ValueError:
        return 15


@dataclass
class Profile:
    name: str
    url: str = ""
    db: str = ""
    user: str = ""
    api: bool = False  #: log in with an API key instead of a password
    key: str = ""  #: where the key is in the keyring, as service/account; never the key itself


@dataclass
class Config:
    path: Path
    theme: str = "green"
    last: str = ""
    printer: str = ""
    lock_minutes: int = 0  #: lock after this long without a key; 0: never
    secret_widgets: set[str] = field(default_factory=set)  #: widgets of other modules for passwords and keys
    profiles: dict[str, Profile] = field(default_factory=dict)
    damaged: bool = False  #: there is a file, but it cannot be read

    @classmethod
    def load(cls, path: Path | None = None) -> "Config":
        path = path or default_path()
        parser = configparser.ConfigParser(interpolation=None)
        config = cls(path)
        try:
            config.damaged = not parser.read(path, encoding="utf-8") and path.exists()
        except (configparser.Error, OSError, UnicodeDecodeError):
            parser = configparser.ConfigParser(interpolation=None)
            config.damaged = True
        for section in parser.sections():
            values = {OLD_NAMES.get(key, key): value for key, value in parser[section].items()}
            kind, _, name = section.partition(" ")
            kind = OLD_NAMES.get(kind, kind)
            if kind == "screen" and not name:
                theme = values.get("theme", config.theme)
                config.theme = OLD_NAMES.get(theme, theme)
                config.last = values.get("last", "")
                config.printer = values.get("printer", "")
                config.lock_minutes = _minutes(values.get("lock_minutes", "0"))
                config.secret_widgets = set(values.get("secret_widgets", "").replace(",", " ").split())
            elif kind == "profile" and name:
                config.profiles[name] = Profile(name, values.get("url", ""), values.get("database", ""),
                                                values.get("user", ""), values.get("method") == "api", values.get("key", ""))
        return config

    def save(self) -> None:
        parser = configparser.ConfigParser(interpolation=None)
        parser["screen"] = {"theme": self.theme, "last": self.last}
        if self.printer:
            parser["screen"]["printer"] = self.printer
        if self.lock_minutes:
            parser["screen"]["lock_minutes"] = str(self.lock_minutes)
        if self.secret_widgets:
            parser["screen"]["secret_widgets"] = " ".join(sorted(self.secret_widgets))
        for profile in self.profiles.values():
            parser[f"profile {profile.name}"] = {"url": profile.url, "database": profile.db,
                                                 "user": profile.user, **({"method": "api"} if profile.api else {}),
                                                 **({"key": profile.key} if profile.key else {})}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            parser.write(f)
        if self.damaged:  # the profiles in it may still be saved by hand
            self.path.replace(self.spare_path())
            self.damaged = False
        temporary.replace(self.path)

    def spare_path(self) -> Path:
        """Where a file that cannot be read is kept."""
        number, path = 2, self.path.with_name(self.path.name + ".damaged")
        while path.exists():
            number, path = number + 1, self.path.with_name(f"{self.path.name}.damaged-{number}")
        return path

    def find(self, url: str = "") -> Profile | None:
        """The profile used last or, given an address, the profile of that server."""
        last = self.profiles.get(self.last)
        if not url:
            return last
        ordered = ([last] if last else []) + list(self.profiles.values())
        return next((p for p in ordered if normalize_url(p.url) == normalize_url(url)), None)

    def remember(self, url: str, db: str, user: str, api: bool = False) -> None:
        """Store the login used last as a profile."""
        for profile in self.profiles.values():
            if (profile.url, profile.db, profile.api) == (url, db, api):
                profile.user = user
                self.last = profile.name
                break
        else:
            name = "".join(c for c in db if c.isalnum() or c in "-_.") or "odoo"
            number = 2
            base = name
            while name in self.profiles:
                name, number = f"{base}-{number}", number + 1
            self.profiles[name] = Profile(name, url, db, user, api)
            self.last = name
        try:
            self.save()
        except OSError:
            pass
