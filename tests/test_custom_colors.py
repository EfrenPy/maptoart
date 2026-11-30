"""Custom colours: background, streets and text chosen by the customer.

The web form offers three colours and the render server forwards them as
``--bg-color``/``--street-color``/``--text-color``. Until November 2026 the
CLI did not know those flags, so a paid poster either came out with the
default palette (the flags were never sent) or failed outright with
"unrecognized arguments" (once they were). These tests pin the whole chain:
the flags parse, the options validate, and the colours reach the theme.
"""

from __future__ import annotations

import argparse

import pytest

import maptoart.core as core
from maptoart import cli
from maptoart.core import PosterGenerationOptions, apply_color_overrides

BASE_THEME = {
    "name": "Ocean",
    "description": "Blues",
    "bg": "#F0F8FA",
    "text": "#1A5F7A",
    "gradient_color": "#F0F8FA",
    "water": "#B8D8E8",
    "parks": "#D8EAE8",
    "road_motorway": "#1A5F7A",
    "road_primary": "#2A7A9A",
    "road_secondary": "#4A9AB8",
    "road_tertiary": "#70B8D0",
    "road_residential": "#A0D0E0",
    "road_default": "#4A9AB8",
}

ROAD_KEYS = [k for k in BASE_THEME if k.startswith("road_")]


def _parse(argv: list[str]) -> PosterGenerationOptions:
    parser = cli._build_parser()
    cli._add_arguments(parser)
    args: argparse.Namespace = parser.parse_args(argv)
    return cli._build_options_from_sources(parser, args)


class TestApplyColorOverrides:
    def test_no_overrides_returns_an_equal_copy(self) -> None:
        out = apply_color_overrides(BASE_THEME)
        assert out == BASE_THEME
        assert out is not BASE_THEME

    def test_never_mutates_the_input(self) -> None:
        """load_theme returns a cached dict: mutating it would leak one
        customer's colours into every later poster with that theme."""
        snapshot = dict(BASE_THEME)
        apply_color_overrides(
            BASE_THEME, bg_color="#FFFFFF", street_color="#333333", text_color="#222222"
        )
        assert BASE_THEME == snapshot

    def test_background_sets_bg_and_gradient(self) -> None:
        out = apply_color_overrides(BASE_THEME, bg_color="#FFFFFF")
        assert out["bg"] == "#FFFFFF"
        assert out["gradient_color"] == "#FFFFFF"

    def test_streets_paint_every_road_class(self) -> None:
        out = apply_color_overrides(BASE_THEME, street_color="#333333")
        for key in ROAD_KEYS:
            assert out[key] == "#333333", key

    def test_text_sets_text(self) -> None:
        assert (
            apply_color_overrides(BASE_THEME, text_color="#222222")["text"] == "#222222"
        )

    def test_water_and_parks_follow_a_new_background(self) -> None:
        """A blue bay on a white-and-grey poster is not what anyone picked:
        with a new background, water and parks become faint tints of the
        street colour over it, so the bay still reads."""
        out = apply_color_overrides(
            BASE_THEME, bg_color="#FFFFFF", street_color="#333333"
        )
        assert out["water"] == "#E7E7E7"
        assert out["parks"] == "#F3F3F3"

    def test_water_and_parks_stay_when_only_streets_change(self) -> None:
        out = apply_color_overrides(BASE_THEME, street_color="#333333")
        assert out["water"] == BASE_THEME["water"]
        assert out["parks"] == BASE_THEME["parks"]

    def test_lowercase_hex_is_accepted_and_normalised(self) -> None:
        out = apply_color_overrides(BASE_THEME, bg_color="#ffffff")
        assert out["bg"] == "#FFFFFF"

    @pytest.mark.parametrize(
        "bad", ["white", "#FFF", "#GGGGGG", "FFFFFF", "#FFFFFF; x"]
    )
    def test_rejects_anything_but_six_digit_hex(self, bad: str) -> None:
        with pytest.raises(ValueError):
            apply_color_overrides(BASE_THEME, bg_color=bad)


class TestOptions:
    def test_options_accept_the_three_colours(self) -> None:
        opts = PosterGenerationOptions(
            city="Yokohama",
            country="Japan",
            bg_color="#FFFFFF",
            street_color="#333333",
            text_color="#222222",
        )
        assert (opts.bg_color, opts.street_color, opts.text_color) == (
            "#FFFFFF",
            "#333333",
            "#222222",
        )

    def test_options_reject_an_invalid_colour(self) -> None:
        with pytest.raises(ValueError):
            PosterGenerationOptions(
                city="Yokohama", country="Japan", street_color="grey"
            )


class TestCli:
    def test_the_flags_the_render_server_sends_are_accepted(self) -> None:
        """Exactly what cloudrun_server.py appends to the command line."""
        opts = _parse(
            [
                "--city",
                "Yokohama",
                "--country",
                "Japan",
                "--bg-color",
                "#ffffff",
                "--street-color",
                "#333333",
                "--text-color",
                "#222222",
            ]
        )
        assert opts.bg_color == "#ffffff"
        assert opts.street_color == "#333333"
        assert opts.text_color == "#222222"

    def test_without_flags_nothing_changes(self) -> None:
        opts = _parse(["--city", "Yokohama", "--country", "Japan"])
        assert opts.bg_color is None
        assert opts.street_color is None
        assert opts.text_color is None


def test_the_rendered_theme_carries_the_colours(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End to end through create_poster_from_options, with the drawing mocked:
    what reaches create_poster is the customer's palette, not the theme's."""
    captured: dict[str, dict[str, str]] = {}

    monkeypatch.setattr(core, "load_theme", lambda *_a, **_k: dict(BASE_THEME))
    monkeypatch.setattr(
        core, "_resolve_coordinates", lambda *_a, **_k: (35.381, 139.649)
    )
    monkeypatch.setattr(core, "_load_custom_fonts", lambda *_a, **_k: None)
    monkeypatch.setattr(core, "_write_metadata", lambda *_a, **_k: None)
    monkeypatch.setattr(core, "_build_poster_metadata", lambda *_a, **_k: {})

    def fake_create_poster(*_a: object, theme: dict[str, str], **_k: object) -> None:
        captured["theme"] = theme

    monkeypatch.setattr(core, "create_poster", fake_create_poster)

    opts = PosterGenerationOptions(
        city="Yokohama",
        country="Japan",
        theme="ocean",
        bg_color="#FFFFFF",
        street_color="#333333",
        text_color="#222222",
        output_dir="/tmp",
    )
    core.create_poster_from_options(
        opts, "ocean", status_reporter=core.StatusReporter()
    )
    theme = captured["theme"]
    assert theme["bg"] == "#FFFFFF"
    assert theme["text"] == "#222222"
    assert theme["road_motorway"] == "#333333"
