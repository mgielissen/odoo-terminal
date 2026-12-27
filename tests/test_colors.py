"""The colour schemes; needs no server."""

from __future__ import annotations

import pytest

from odooterm.ui.terminal import RAISED, THEMES


@pytest.mark.parametrize("scheme", [*THEMES.values(), *RAISED.values()], ids=[*THEMES, *(f"{name} dialogs" for name in RAISED)])
def test_scheme_has_every_style(scheme):
    assert scheme.keys() == THEMES["green"].keys()
    for style, (full, basic, _, *background) in scheme.items():
        assert [full, basic] != background, f"{style} is invisible"
        if len(background) == 2:
            assert full != background[0] and basic != background[1], f"{style} is invisible"
