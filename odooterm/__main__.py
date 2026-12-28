"""Entry point: ``odoo-term``."""

from __future__ import annotations

import argparse
import getpass
import locale
import os
import sys
from pathlib import Path

from . import __version__, i18n
from .config import Config
from .i18n import tr
from .rpc import OdooError, Session, TotpRequired
from .values import clean


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="odoo-term", description=tr("Odoo 18, 19 en 20 CE bedienen vanuit de terminal, zoals een klassiek ERP."),
        epilog=tr("Omgevingsvariabelen: ODOO_URL, ODOO_DB, ODOO_USER en ODOO_PASSWORD."))
    parser.add_argument("profile", nargs="?", metavar="name", help=tr("naam van een bewaarde aanmelding"))
    parser.add_argument("--url", help=tr("adres van de server, bijvoorbeeld https://erp.voorbeeld.nl"))
    parser.add_argument("--db", help=tr("naam van de database; mag weg als de server er maar één heeft"))
    parser.add_argument("--user", help=tr("gebruikersnaam"))
    parser.add_argument("--action", help=tr("open meteen een actie, bijvoorbeeld sale.action_orders"))
    parser.add_argument("--color", choices=["green", "amber", "white", "ibm", "mc", "mono"], help=tr("kleurenschema"))
    parser.add_argument("--config", type=Path, help=tr("ander configuratiebestand"))
    parser.add_argument("--version", action="version", version=f"odoo-term {__version__}")
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        locale.setlocale(locale.LC_ALL, "")
    except locale.Error:  # SSH passes on the language of the user's own computer, which is not always installed here
        locale.setlocale(locale.LC_ALL, "C.UTF-8")
    i18n.use(i18n.FALLBACK)
    args = build_parser().parse_args(argv)
    config = Config.load(args.config)
    if args.color:
        config.theme = args.color
    if args.profile:
        if args.profile not in config.profiles:
            known = ", ".join(config.profiles) or "-"
            print(tr("Onbekend profiel '{profiel}'. Bekend: {known}", profiel=args.profile, known=known), file=sys.stderr)
            return 2
        config.last = args.profile
    url = args.url or os.environ.get("ODOO_URL") or ""
    profile = config.find(url)
    url = url or (profile.url if profile else "")
    db = args.db or os.environ.get("ODOO_DB") or (profile.db if profile else "")
    user = args.user or os.environ.get("ODOO_USER") or (profile.user if profile else "")
    password = os.environ.pop("ODOO_PASSWORD", "")
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print(tr("odoo-term heeft een terminal nodig."), file=sys.stderr)
        return 2

    session = None
    if url and user and password:
        session = Session(url, db)
        try:
            session.check()
            risks = session.risks() if not config.find(session.url) else []
            if risks:
                print(clean(" ".join(risks)), file=sys.stderr)
                if input(tr("Toch aanmelden?") + f" ({tr('Ja')}/{tr('Nee')}) ").strip().lower() not in ("y", "yes", tr("Ja").lower()):
                    return 1
            try:
                session.login(user, password)
            except TotpRequired:
                session.submit_totp(getpass.getpass(tr("Verificatiecode:") + " "))
        except OdooError as exc:
            print(clean(exc), file=sys.stderr)
            return 1

    from .ui.app import App
    app = App(config, session)
    app.preset = {"url": url, "db": db, "user": user}
    app.start_action = args.action
    try:
        app.run()
    except OdooError as exc:  # the server failed before there was a screen to show it on
        print(clean(exc), file=sys.stderr)
        return 1
    finally:
        if app.session:
            app.session.logout()
    return 0


if __name__ == "__main__":
    sys.exit(main())
