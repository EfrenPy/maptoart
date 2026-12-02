"""A poster that cannot be drawn must fail before downloading anything.

Until December 2026 ``create_poster`` fetched the street graph, water and
parks from Overpass and only then noticed that the requested size could not
fit in memory even at 72 DPI. The render failed anyway, after spending the
download (minutes, on a cold city) and a slot on a shared mirror.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from maptoart import core


@patch("maptoart.core._fetch_map_data")
def test_impossible_dimensions_fail_without_downloading(mock_fetch, sample_theme) -> None:
    with pytest.raises(ValueError, match="even at DPI 72"):
        core.create_poster(
            "Paris", "France", (48.8566, 2.3522), 10000, "/tmp/out.png", "png",
            theme=sample_theme, width=2000, height=2000, dpi=300,
        )
    mock_fetch.assert_not_called()


@patch("maptoart.core._fetch_map_data")
def test_auto_reduced_dpi_is_announced_before_the_download(
    mock_fetch, sample_theme
) -> None:
    """The reduction still happens; it is just decided before fetching."""
    events: list[str] = []

    class _Rec(core.StatusReporter):
        def __init__(self) -> None:
            super().__init__(json_mode=True)

        def emit(self, event: str, message: str | None = None, **extra) -> None:
            events.append(event)

    mock_fetch.side_effect = RuntimeError("stop after fetch")
    with pytest.raises(RuntimeError, match="stop after fetch"):
        core.create_poster(
            "Paris", "France", (48.8566, 2.3522), 10000, "/tmp/out.png", "png",
            theme=sample_theme, width=40, height=50, dpi=1200,
            status_reporter=_Rec(),
        )
    assert "dpi.auto_reduce" in events
