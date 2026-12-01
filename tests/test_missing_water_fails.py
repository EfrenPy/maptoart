"""A poster whose water or parks could not be downloaded must not ship.

Until December 2026 a transient Overpass error on the water or parks query
(502 Bad Gateway, 504, a dropped connection) was logged and swallowed:
``_fetch_map_data`` returned ``None`` for that layer, the poster was drawn
without its bay or river, and the CLI exited 0. The render server only
switches to the next Overpass mirror when the CLI *fails*, so it delivered
that poster as a success. Reproduced on 2026-11-30 rendering a customer's
Yokohama poster: the bay came out blank and nothing said so.

What must still work: an area that genuinely has no parks or water (the
server answered, there is nothing there) renders normally.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import networkx as nx
import pytest
import requests
from osmnx._errors import InsufficientResponseError, ResponseStatusCodeError

import maptoart.core as core
from maptoart._util import TransientFetchError


def _graph() -> nx.MultiDiGraph:
    g = nx.MultiDiGraph()
    for i in range(15):
        g.add_edge(i, i + 1)
    return g


def _features_failing(layer: str, exc: Exception):
    def fake(point, dist, tags, name, **kwargs):
        if name == layer:
            # Go through the real error handling, not around it.
            return core._cached_fetch(
                f"test_{name}",
                lambda: (_ for _ in ()).throw(exc),
                name,
                strict=kwargs.get("strict", False),
            )
        return MagicMock(name=f"{name}-gdf")

    return fake


@pytest.fixture(autouse=True)
def _no_cache():
    with (
        patch("maptoart.core.cache_get", return_value=None),
        patch("maptoart.core.cache_set"),
    ):
        yield


@pytest.mark.parametrize("layer", ["water", "parks"])
def test_overpass_502_on_a_layer_fails_the_render(layer: str) -> None:
    with (
        patch("maptoart.core.fetch_graph", return_value=_graph()),
        patch(
            "maptoart.core.fetch_features",
            side_effect=_features_failing(
                layer, ResponseStatusCodeError("502 Bad Gateway")
            ),
        ),
    ):
        with pytest.raises(TransientFetchError) as info:
            core._fetch_map_data((35.381, 139.649), 10000, 8.3, 11.7)
    # The render server retries the next mirror on this exact signature.
    assert "Failed to retrieve" in str(info.value)
    assert layer in str(info.value)


def test_a_requests_timeout_on_water_fails_the_render_too() -> None:
    """requests' exceptions are not the builtin ConnectionError, so they
    escape ``_cached_fetch`` entirely and used to be swallowed one level up."""

    def fake(point, dist, tags, name, **kwargs):
        if name == "water":
            raise requests.exceptions.ReadTimeout("read timed out")
        return MagicMock()

    with (
        patch("maptoart.core.fetch_graph", return_value=_graph()),
        patch("maptoart.core.fetch_features", side_effect=fake),
    ):
        with pytest.raises(TransientFetchError, match="Failed to retrieve water data"):
            core._fetch_map_data((35.381, 139.649), 10000, 8.3, 11.7)


def test_an_area_with_no_parks_still_renders() -> None:
    """InsufficientResponseError means the server answered with nothing:
    the poster without parks is the correct poster."""
    with (
        patch("maptoart.core.fetch_graph", return_value=_graph()),
        patch(
            "maptoart.core.fetch_features",
            side_effect=_features_failing(
                "parks", InsufficientResponseError("no data")
            ),
        ),
    ):
        g, water, parks, _ = core._fetch_map_data((35.381, 139.649), 10000, 8.3, 11.7)
    assert parks is None
    assert water is not None


def test_water_and_parks_are_fetched_strictly() -> None:
    with (
        patch("maptoart.core.fetch_graph", return_value=_graph()),
        patch("maptoart.core.fetch_features", return_value=MagicMock()) as feats,
    ):
        core._fetch_map_data((35.381, 139.649), 10000, 8.3, 11.7)
    assert {c.kwargs["name"]: c.kwargs.get("strict") for c in feats.call_args_list} == {
        "water": True,
        "parks": True,
    }


def test_non_strict_callers_keep_getting_none() -> None:
    """fetch_features is public API: without strict it still returns None."""
    with patch(
        "maptoart.core.ox.features_from_point",
        side_effect=ResponseStatusCodeError("502 Bad Gateway"),
    ):
        assert (
            core.fetch_features((1.0, 2.0), 1000, {"natural": "water"}, "water") is None
        )
