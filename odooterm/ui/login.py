"""Login screen."""

from __future__ import annotations

from ..i18n import Text, tr
from ..rpc import AuthFailed, DatabaseRequired, Session, TotpRequired
from ..values import leader, pad
from .screen import Screen, draw_logo
from .terminal import LineEdit

FIELDS = [("url", "Server"), ("db", "Database"), ("user", "Gebruiker"), ("password", "Wachtwoord")]


class LoginScreen(Screen):
    title = Text("Aanmelden")
    help = Text("Vul de gegevens in en druk op Enter. F4 toont eerder gebruikte servers of beschikbare "
                "databases. Laat Database leeg als u de naam niet weet.")

    def __init__(self, app, preset: dict | None = None) -> None:
        super().__init__(app)
        config = app.config
        given = {k: v for k, v in (preset or getattr(app, "preset", None) or {}).items() if v}
        profile = config.find(given.get("url", ""))
        if not profile and "url" not in given:
            profile = next(iter(config.profiles.values()), None)
        values = {"url": "http://localhost:8069"}
        if profile:
            values.update(url=profile.url, db=profile.db, user=profile.user)
        values.update(given)
        self.edits = {name: LineEdit(values.get(name, ""), secret=name == "password", select=name != "password")
                      for name, _ in FIELDS}
        self.current = next((i for i, (name, _) in enumerate(FIELDS) if not self.edits[name].text and name != "db"), 3)
        if not profile and "url" not in given:
            self.current = 0

    def keys(self):
        return [("Enter", tr("Aanmelden")), ("Tab", tr("Volgend veld")), ("F4", tr("Kiezen")),
                ("F3", tr("Stoppen"))]

    def draw(self, term, top, height):
        columns = term.size[1]
        size = min(columns - 2, 64)
        logo = min(height - len(FIELDS) - 3, 15)  # what fits above the input box
        y = top + max(0, (height - len(FIELDS) - 3 - max(0, logo)) // 2)
        if logo > 0:
            draw_logo(term, y, logo)
            y += logo + 1
        x = (columns - size) // 2
        term.panel = True
        term.box(y, x, len(FIELDS) + 2, size, self.title)
        for index, (name, label) in enumerate(FIELDS):
            y += 1
            start = term.put(y, x + 3, leader(tr(label), 16), "text") + 1
            edit, room = self.edits[name], x + size - 3 - start
            if index == self.current:
                edit.draw(term, y, start, room)
            else:
                shown = "*" * len(edit.text) if edit.secret else edit.text
                term.put(y, start, pad(shown, room), "field")
        term.panel = False

    def handle(self, key):
        name = FIELDS[self.current][0]
        if key in ("TAB", "DOWN"):
            self._move(1)
        elif key in ("BTAB", "UP"):
            self._move(-1)
        elif key == "F4":
            self._choose(name)
        elif key in ("F3", "F12", "ESC"):
            self.app.running = False
        elif key == "ENTER":
            empty = next((i for i, (n, _) in enumerate(FIELDS) if not self.edits[n].text and n != "db"), None)
            if empty is None:
                self._login()
            else:
                self.current = empty
        else:
            self.edits[name].handle(key)

    def _move(self, step):
        self.current = (self.current + step) % len(FIELDS)

    def _set(self, name, value):
        self.edits[name] = LineEdit(value, secret=name == "password", select=name != "password")

    def _choose(self, name):
        if name == "db":
            session = Session(self.edits["url"].text, timeout=15)
            databases = session.databases()
            if not databases:
                self.app.say(tr("De server geeft geen databaselijst. Laat Database leeg of typ de naam."), "warn")
                return
            choice = databases[0] if len(databases) == 1 else \
                self.app.choose(tr("Database"), [(d, d) for d in databases], self.edits["db"].text)
            if choice:
                self._set("db", choice)
                self.current = 2 if not self.edits["user"].text else 3
            return
        profiles = self.app.config.profiles
        if not profiles:
            self.app.say(tr("Er zijn nog geen bewaarde aanmeldingen."), "warn")
            return
        choice = self.app.choose(tr("Bewaarde aanmeldingen"), [
            (p.name, f"{p.name}  {p.user}@{p.url}") for p in profiles.values()], self.app.config.last)
        if choice:
            profile = profiles[choice]
            for field, value in (("url", profile.url), ("db", profile.db), ("user", profile.user)):
                self._set(field, value)
            self.current = 3

    def _login(self):
        values = {name: edit.text.strip() if name != "password" else edit.text for name, edit in self.edits.items()}
        session = Session(values["url"], values["db"])
        self.app.busy(tr("Verbinden"))
        session.check()
        # an address that was used before has been approved before
        risks = session.risks() if not self.app.config.find(session.url) else []
        if risks and not self.app.confirm("\n\n".join(risks) + "\n\n" + tr("Toch aanmelden?")):
            return
        self._set("url", session.url)
        self.app.busy(tr("Aanmelden"))
        try:
            session.login(values["user"], values["password"])
        except TotpRequired:
            code = self.app.ask(tr("Tweestapsverificatie"), tr("Code uit uw verificatie-app:"))
            if not code:
                return
            session.submit_totp(code)
        except DatabaseRequired as exc:
            self.current = 1
            self.app.say(str(exc), "warn")
            self._choose("db")
            return
        except AuthFailed as exc:
            self._set("password", "")
            self.current = 3
            self.app.say(str(exc), "error")
            return
        self.app.config.remember(session.url, session.db, values["user"])
        self.app.start_session(session)
