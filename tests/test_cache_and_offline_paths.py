"""Paths that used to be covered only by whatever sat in the developer's cache.

Until December 2026 the suite read ``./cache`` (1.4 GB of real OSM data), so
these branches were exercised or not depending on what had been rendered on
that machine, and coverage moved with it. Now every test starts on an empty
cache without network (``conftest._hermetic``), so each path needs a test
that reaches it on purpose.
"""

from __future__ import annotations

import pickle
from pathlib import Path
from unittest.mock import MagicMock, patch

import geopandas as gpd
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import networkx as nx  # noqa: E402
import pytest  # noqa: E402
from shapely.geometry import Polygon  # noqa: E402

from maptoart import core  # noqa: E402
from maptoart import _util  # noqa: E402
from maptoart._util import CacheError  # noqa: E402
from maptoart.rendering import (  # noqa: E402
    _project_and_plot_layer,
    _truncate_graph_to_bbox,
)


# --- Overpass mirror from the environment (what Cloud Run sets per attempt) ---


class TestOverpassEnv:
    @pytest.fixture(autouse=True)
    def _restore_settings(self):
        s = core.ox.settings
        saved = (s.overpass_url, s.overpass_rate_limit, s.requests_timeout)
        yield
        s.overpass_url, s.overpass_rate_limit, s.requests_timeout = saved

    def test_mirror_url_turns_off_the_status_polling(self) -> None:
        core._apply_overpass_env(
            {"MAPTOART_OVERPASS_URL": "https://mirror.example/api"}
        )
        assert core.ox.settings.overpass_url == "https://mirror.example/api"
        assert core.ox.settings.overpass_rate_limit is False

    def test_timeout_has_a_floor_of_30_seconds(self) -> None:
        core._apply_overpass_env({"MAPTOART_OVERPASS_TIMEOUT": "5"})
        assert core.ox.settings.requests_timeout == 30
        core._apply_overpass_env({"MAPTOART_OVERPASS_TIMEOUT": "400"})
        assert core.ox.settings.requests_timeout == 400

    def test_a_garbage_timeout_is_ignored(self) -> None:
        before = core.ox.settings.requests_timeout
        core._apply_overpass_env({"MAPTOART_OVERPASS_TIMEOUT": "soon"})
        assert core.ox.settings.requests_timeout == before

    def test_nothing_set_changes_nothing(self) -> None:
        before = core.ox.settings.overpass_url
        core._apply_overpass_env({})
        assert core.ox.settings.overpass_url == before


# --- Larger cached radius reused for a smaller render ---


@pytest.mark.parametrize("kind", ["graph", "features"])
def test_a_larger_cached_radius_is_reused(kind: str) -> None:
    sentinel = object()

    def cache_get(key, **_):
        return sentinel if "20000" in key else None

    with (
        patch("maptoart.core.cache_get", side_effect=cache_get),
        patch("maptoart.core.ox.graph_from_point") as g,
        patch("maptoart.core.ox.features_from_point") as f,
    ):
        if kind == "graph":
            out = core.fetch_graph((1.0, 2.0), 10000, try_radii=(20000,))
        else:
            out = core.fetch_features(
                (1.0, 2.0), 10000, {"natural": "water"}, "water", try_radii=(20000,)
            )
    assert out is sentinel
    g.assert_not_called()
    f.assert_not_called()


@pytest.mark.parametrize("kind", ["graph", "features"])
def test_an_unreadable_cache_entry_falls_through_to_download(kind: str) -> None:
    def cache_get(key, **_):
        if "20000" in key:
            raise CacheError("corrupt")

    downloaded = object()
    with (
        patch("maptoart.core.cache_get", side_effect=cache_get),
        patch("maptoart.core.cache_set"),
        patch("maptoart.core.ox.graph_from_point", return_value=downloaded),
        patch("maptoart.core.ox.features_from_point", return_value=downloaded),
    ):
        if kind == "graph":
            out = core.fetch_graph((1.0, 2.0), 10000, try_radii=(20000,))
        else:
            out = core.fetch_features(
                (1.0, 2.0), 10000, {"natural": "water"}, "water", try_radii=(20000,)
            )
    assert out is downloaded


def test_a_smaller_cached_radius_is_never_probed() -> None:
    with (
        patch("maptoart.core.cache_get", return_value=None) as get,
        patch("maptoart.core.cache_set"),
        patch("maptoart.core.ox.graph_from_point", return_value=object()),
    ):
        core.fetch_graph((1.0, 2.0), 10000, try_radii=(5000,))
    assert all("5000" not in c.args[0] for c in get.call_args_list)


# --- The projected-graph cache failing must not fail the poster ---


def _graph() -> nx.MultiDiGraph:
    g = nx.MultiDiGraph()
    g.add_edge("a", "b")
    return g


@patch("maptoart.core._save_output")
@patch("maptoart.core._apply_typography")
@patch("maptoart.core._render_layers")
@patch("maptoart.core._setup_figure", return_value=(MagicMock(), MagicMock()))
@patch("maptoart.core._fetch_map_data")
def test_create_poster_survives_an_unreadable_projection_cache(
    mock_fetch, _setup, _layers, _typo, _save, sample_theme
) -> None:
    mock_fetch.return_value = (_graph(), None, None, 5000.0)
    projected = _graph()
    with (
        patch("maptoart.core.cache_get", side_effect=CacheError("bad")),
        patch("maptoart.core.cache_set", side_effect=CacheError("disk full")),
        patch("maptoart.core.ox.project_graph", return_value=projected) as proj,
    ):
        core.create_poster(
            "Paris",
            "France",
            (48.8566, 2.3522),
            10000,
            "/tmp/out.png",
            "png",
            theme=sample_theme,
            width=8,
            height=10,
            dpi=72,
        )
    proj.assert_called_once()


@pytest.mark.usefixtures("offline_map_data")
@patch("maptoart.core._write_metadata", return_value="/tmp/out.json")
@patch("maptoart.core.create_poster")
@patch("maptoart.core._resolve_coordinates", return_value=(48.8566, 2.3522))
@patch("maptoart.core._load_custom_fonts", return_value=None)
def test_generate_posters_survives_an_unreadable_projection_cache(
    _fonts,
    _coords,
    mock_create,
    _meta,
    sample_theme_dir: Path,
    sample_theme_data,
    silent_reporter,
) -> None:
    import json

    (sample_theme_dir / "alpha.json").write_text(
        json.dumps(dict(sample_theme_data, name="alpha"))
    )
    with (
        patch("maptoart.core.cache_get", side_effect=CacheError("bad")),
        patch("maptoart.core.cache_set", side_effect=CacheError("disk full")),
    ):
        outputs = core.generate_posters(
            core.PosterGenerationOptions(
                city="Paris", country="France", themes=["alpha"]
            ),
            status_reporter=silent_reporter,
        )
    assert len(outputs) == 1
    mock_create.assert_called_once()


# --- The cache never unpickles arbitrary classes ---


class _NotAllowed:
    pass


def test_the_cache_refuses_to_unpickle_foreign_classes() -> None:
    data = pickle.dumps(_NotAllowed())
    with pytest.raises(pickle.UnpicklingError, match="Blocked unpickling"):
        _util._RestrictedUnpickler(__import__("io").BytesIO(data)).load()


# --- Rendering: simplified polygons and the off-screen crop ---


def test_polygons_are_simplified_when_asked() -> None:
    square = Polygon([(2.30, 48.85), (2.31, 48.85), (2.31, 48.86), (2.30, 48.86)])
    gdf = gpd.GeoDataFrame({"geometry": [square]}, crs="EPSG:4326")
    fig, ax = plt.subplots()
    try:
        _project_and_plot_layer(
            gdf, "EPSG:3857", ax, "#AABBCC", 1, "water", simplify_tolerance=5.0
        )
        assert ax.collections, "the simplified polygon was not drawn"
    finally:
        plt.close(fig)


def test_off_screen_nodes_are_cropped_and_crs_kept() -> None:
    g = nx.MultiDiGraph(crs="EPSG:3857")
    for i in range(30):
        g.add_node(i, x=float(i), y=float(i))
    for i in range(29):
        g.add_edge(i, i + 1)
    sub = _truncate_graph_to_bbox(g, (0.0, 15.0), (0.0, 15.0), margin=0.0)
    assert sub.number_of_nodes() == 16
    assert sub.graph["crs"] == "EPSG:3857"


def test_the_cache_round_trips_allowed_classes() -> None:
    """The other half of the restriction: a graph or a timestamp, which is what
    the cache actually stores, comes back intact."""
    import datetime

    value = {"when": datetime.datetime(2026, 12, 2, 10, 0), "graph": nx.path_graph(3)}
    core.cache_set("roundtrip_test", value)
    back = core.cache_get("roundtrip_test")
    assert back["when"] == value["when"]
    assert list(back["graph"].edges) == [(0, 1), (1, 2)]


# --- Metadata sidecars: informative, never fatal ---


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (None, {}),  # no sidecar
        ("{not json", {}),  # corrupt
        ("[1, 2]", {}),  # valid JSON, but not an object
        ('{"city": "Paris"}', {"city": "Paris"}),
    ],
)
def test_read_json_sidecar(tmp_path: Path, content, expected) -> None:
    path = tmp_path / "poster.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    assert _util.read_json_sidecar(path) == expected
