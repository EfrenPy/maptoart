"""Matplotlib rendering logic for the City Map Poster Generator."""

import logging
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.colors as mcolors
import matplotlib.pyplot as plt
import numpy as np
import osmnx as ox
from geopandas import GeoDataFrame
from matplotlib.font_manager import FontProperties
from matplotlib.path import Path as _MplPath
from matplotlib.transforms import ScaledTranslation as _ScaledTranslation
from networkx import MultiDiGraph
from shapely.geometry import Point

from ._util import StatusReporter, _emit_status, is_latin_script
from .font_management import _get_fonts

_logger = logging.getLogger(__name__)

_ZORDER = {"water": 0.5, "parks": 0.8, "gradient": 10, "text": 11}

_GRADIENT_VALS = np.linspace(0, 1, 256).reshape(-1, 1)
_GRADIENT_HSTACK = np.hstack((_GRADIENT_VALS, _GRADIENT_VALS))

_MAX_MEMORY_BYTES = 2 * 1024**3  # 2 GB hard limit
_WARN_MEMORY_BYTES = 500 * 1024**2  # 500 MB warning

# Font sizes (points, before scaling)
_BASE_FONT_CITY = 60
_BASE_FONT_COUNTRY = 22
_BASE_FONT_COORDS = 14
_BASE_FONT_ATTR = 8

# Silueta simplificada del pin de MapToArt, normalizada alrededor del origen.
#
# El logo real lleva una trama de calles dentro del pin. A este tamano -unos
# milimetros en el poster impreso- ese detalle es una mancha ilegible, asi que
# se reduce a lo que si se reconoce: la gota y el punto. Se dibuja como marcador
# de matplotlib (no como imagen) por dos razones: se mide en puntos, igual que
# la tipografia, asi que escala sola con el poster; y toma el color del tema, de
# modo que funciona sobre el fondo negro del noir y sobre el crema del pastel
# sin pegar un rectangulo de color encima del mapa.
_BRAND_PIN = _MplPath(
    [
        (0.00, -0.62),
        (-0.30, -0.10), (-0.44, 0.06), (-0.44, 0.28),
        (-0.44, 0.53), (-0.24, 0.72), (0.00, 0.72),
        (0.24, 0.72), (0.44, 0.53), (0.44, 0.28),
        (0.44, 0.06), (0.30, -0.10), (0.00, -0.62),
        (0.00, -0.62),
    ],
    [
        _MplPath.MOVETO,
        _MplPath.CURVE4, _MplPath.CURVE4, _MplPath.CURVE4,
        _MplPath.CURVE4, _MplPath.CURVE4, _MplPath.CURVE4,
        _MplPath.CURVE4, _MplPath.CURVE4, _MplPath.CURVE4,
        _MplPath.CURVE4, _MplPath.CURVE4, _MplPath.CURVE4,
        _MplPath.CLOSEPOLY,
    ],
)
# matplotlib NO dibuja un marcador con las coordenadas tal cual: lo reescala por
# 0.5 / max(|vertice|) para que quepa en markersize. Dos paths con extensiones
# distintas reciben escalas distintas, asi que un punto definido aparte se
# descoloca respecto al pin por mucho que las coordenadas "encajen" sobre el
# papel. Estas medidas se derivan del path para que no puedan desincronizarse.
_PIN_SCALE = 0.5 / float(np.abs(_BRAND_PIN.vertices).max())
_PIN_TIP_DY = 0.62 * _PIN_SCALE    # del centro del marcador a la punta
_PIN_HALF_W = 0.44 * _PIN_SCALE    # media anchura
_PIN_DOT_DY = 0.28 * _PIN_SCALE    # altura del centro de la cabeza
_PIN_DOT_D = 2 * 0.145 * _PIN_SCALE  # diametro del punto interior

# Vertical positions (fraction of axes height)
_POS_CITY_Y = 0.14
_POS_COUNTRY_Y = 0.10
_POS_COORDS_Y = 0.07
_POS_DIVIDER_Y = 0.125

# Gradient fade extent
_GRADIENT_BOTTOM_END = 0.25
_GRADIENT_TOP_START = 0.75

# City name scaling threshold
_CITY_NAME_SCALE_THRESHOLD = 10


def _estimate_memory(width: float, height: float, dpi: int) -> int:
    """Estimate figure memory in bytes (RGBA @ 4 bytes/pixel)."""
    return int(width * dpi * height * dpi * 4)


def _setup_figure(
    width: float,
    height: float,
    theme: dict[str, str],
) -> tuple[Any, Any]:
    """Create figure and axes with background color from *theme*."""
    fig, ax = plt.subplots(figsize=(width, height), facecolor=theme["bg"])
    ax.set_facecolor(theme["bg"])
    ax.set_position((0.0, 0.0, 1.0, 1.0))
    return fig, ax


def create_gradient_fade(ax: Any, color: str, location: str = "bottom", zorder: float = 10) -> None:
    """Creates a fade effect at the top or bottom of the map."""
    gradient = _GRADIENT_HSTACK

    rgb = mcolors.to_rgb(color)
    my_colors = np.zeros((256, 4))
    my_colors[:, 0] = rgb[0]
    my_colors[:, 1] = rgb[1]
    my_colors[:, 2] = rgb[2]

    if location == "bottom":
        my_colors[:, 3] = np.linspace(1, 0, 256)
        extent_y_start = 0.0
        extent_y_end = _GRADIENT_BOTTOM_END
    else:
        my_colors[:, 3] = np.linspace(0, 1, 256)
        extent_y_start = _GRADIENT_TOP_START
        extent_y_end = 1.0

    custom_cmap = mcolors.ListedColormap(my_colors)

    xlim = ax.get_xlim()
    ylim = ax.get_ylim()
    y_range = ylim[1] - ylim[0]

    y_bottom = ylim[0] + y_range * extent_y_start
    y_top = ylim[0] + y_range * extent_y_end

    ax.imshow(
        gradient,
        extent=[xlim[0], xlim[1], y_bottom, y_top],
        aspect="auto",
        cmap=custom_cmap,
        zorder=zorder,
        origin="lower",
    )


# Road hierarchy: maps OSM highway tags to (theme color key, line width).
# Ordered from most to least important road type.
_ROAD_HIERARCHY: list[tuple[frozenset[str], str, float]] = [
    (frozenset({"motorway", "motorway_link"}), "road_motorway", 1.2),
    (frozenset({"trunk", "trunk_link", "primary", "primary_link"}), "road_primary", 1.0),
    (frozenset({"secondary", "secondary_link"}), "road_secondary", 0.8),
    (frozenset({"tertiary", "tertiary_link"}), "road_tertiary", 0.6),
    (frozenset({"residential", "living_street", "unclassified"}), "road_residential", 0.4),
]
_DEFAULT_ROAD_COLOR_KEY = "road_default"
_DEFAULT_ROAD_WIDTH = 0.4


_UNKNOWN_HIGHWAY = ""  # sentinel: falls through _ROAD_HIERARCHY to road_default


def _classify_highway(data: dict[str, Any]) -> str:
    """Extract and normalize the highway tag from an edge data dict."""
    highway = data.get("highway", _UNKNOWN_HIGHWAY)
    if isinstance(highway, list):
        highway = highway[0] if highway else _UNKNOWN_HIGHWAY
    return highway


def get_edge_styles(
    g: MultiDiGraph, theme: dict[str, str],
) -> tuple[list[str], list[float]]:
    """Classify edges once, returning (colors, widths) in a single pass."""
    colors: list[str] = []
    widths: list[float] = []
    for _u, _v, data in g.edges(data=True):
        highway = _classify_highway(data)
        color = theme[_DEFAULT_ROAD_COLOR_KEY]
        width = _DEFAULT_ROAD_WIDTH
        for tags, color_key, w in _ROAD_HIERARCHY:
            if highway in tags:
                color = theme[color_key]
                width = w
                break
        colors.append(color)
        widths.append(width)
    return colors, widths


# Backward-compatible wrappers
def get_edge_colors_by_type(g: MultiDiGraph, theme: dict[str, str]) -> list[str]:
    """Assigns colors to edges based on road type hierarchy."""
    return get_edge_styles(g, theme)[0]


def get_edge_widths_by_type(g: MultiDiGraph) -> list[float]:
    """Assigns line widths to edges based on road type."""
    # Dummy theme — colors are discarded, only widths returned.
    _dummy = {_DEFAULT_ROAD_COLOR_KEY: "#000000"}
    for _tags, color_key, _w in _ROAD_HIERARCHY:
        _dummy[color_key] = "#000000"
    return get_edge_styles(g, _dummy)[1]


def get_crop_limits(
    g_proj: MultiDiGraph,
    center_lat_lon: tuple[float, float],
    fig: Any,
    dist: float,
) -> tuple[tuple[float, float], tuple[float, float]]:
    """Crop inward to preserve aspect ratio while guaranteeing full coverage."""
    lat, lon = center_lat_lon

    center = (
        ox.projection.project_geometry(
            Point(lon, lat),
            crs="EPSG:4326",
            to_crs=g_proj.graph["crs"]
        )[0]
    )
    center_x, center_y = center.x, center.y

    fig_width, fig_height = fig.get_size_inches()
    aspect = fig_width / fig_height

    half_x = dist
    half_y = dist

    if aspect > 1:
        half_y = half_x / aspect
    else:
        half_x = half_y * aspect

    return (
        (center_x - half_x, center_x + half_x),
        (center_y - half_y, center_y + half_y),
    )


def _project_and_plot_layer(
    gdf: GeoDataFrame | None,
    target_crs: Any,
    ax: Any,
    color: str,
    zorder: float,
    label: str,
    *,
    simplify_tolerance: float = 0.0,
) -> None:
    """Project polygon features to *target_crs* and plot them on *ax*.

    Filters for Polygon/MultiPolygon geometries, attempts osmnx projection
    with a fallback to direct CRS transform, optionally simplifies
    geometries, then plots.
    """
    if gdf is None or gdf.empty:
        return
    polys = gdf[gdf.geometry.type.isin(["Polygon", "MultiPolygon"])]
    if polys.empty:
        return
    try:
        polys = ox.projection.project_gdf(polys)
    except (ValueError, RuntimeError):
        _logger.debug("osmnx projection failed for %s; falling back to to_crs", label)
        polys = polys.to_crs(target_crs)
    if simplify_tolerance > 0:
        polys = polys.copy()
        polys["geometry"] = polys.geometry.simplify(
            simplify_tolerance, preserve_topology=True,
        )
    polys.plot(ax=ax, facecolor=color, edgecolor="none", zorder=zorder)


def _truncate_graph_to_bbox(
    g_proj: MultiDiGraph,
    xlim: tuple[float, float],
    ylim: tuple[float, float],
    margin: float = 0.1,
) -> MultiDiGraph:
    """Remove nodes outside the visible bbox (with margin) to speed up plotting.

    When data is fetched at a larger radius than the visible crop (e.g. 20 km
    warm cache for a 5 km render), this avoids projecting and drawing thousands
    of off-screen edges.  A 10% margin ensures roads crossing the boundary
    are included.
    """
    x_min, x_max = xlim
    y_min, y_max = ylim
    dx = (x_max - x_min) * margin
    dy = (y_max - y_min) * margin
    x_min -= dx
    x_max += dx
    y_min -= dy
    y_max += dy

    nodes_to_keep = [
        n for n, d in g_proj.nodes(data=True)
        if x_min <= d.get("x", 0) <= x_max and y_min <= d.get("y", 0) <= y_max
    ]
    if len(nodes_to_keep) == g_proj.number_of_nodes() or len(nodes_to_keep) < 10:
        return g_proj  # no truncation needed or too few nodes
    sub = g_proj.subgraph(nodes_to_keep).copy()
    # Preserve CRS metadata needed by osmnx
    sub.graph.update(g_proj.graph)
    return sub


_PREVIEW_DPI_THRESHOLD = 200
_PREVIEW_SIMPLIFY_TOLERANCE = 50  # metres in projected CRS
_PREVIEW_MIN_ROAD_WIDTH = 0.5  # skip roads thinner than this


def _render_layers(
    ax: Any,
    g_proj: MultiDiGraph,
    point: tuple[float, float],
    fig: Any,
    compensated_dist: float,
    water: GeoDataFrame | None,
    parks: GeoDataFrame | None,
    theme: dict[str, str],
    *,
    dpi: int = 300,
    status_reporter: StatusReporter | None = None,
) -> None:
    """Project graph, plot water/parks/roads/gradient layers."""
    crop_xlim, crop_ylim = get_crop_limits(g_proj, point, fig, compensated_dist)

    # Truncate graph to the visible area before plotting — avoids rendering
    # thousands of off-screen edges when the fetched radius exceeds the
    # visible crop (e.g. warm-cached 20 km data for a 5 km render).
    g_visible = _truncate_graph_to_bbox(g_proj, crop_xlim, crop_ylim)

    is_preview = dpi < _PREVIEW_DPI_THRESHOLD
    simplify_tol = _PREVIEW_SIMPLIFY_TOLERANCE if is_preview else 0.0

    target_crs = g_proj.graph["crs"]
    _project_and_plot_layer(
        water, target_crs, ax, theme["water"], _ZORDER["water"], "water",
        simplify_tolerance=simplify_tol,
    )
    _project_and_plot_layer(
        parks, target_crs, ax, theme["parks"], _ZORDER["parks"], "parks",
        simplify_tolerance=simplify_tol,
    )

    _emit_status(status_reporter, "poster.roads", "Applying road hierarchy colors...")
    edge_colors, edge_widths = get_edge_styles(g_visible, theme)

    # For preview renders, skip minor roads (residential/unclassified) that
    # are invisible at low DPI.  This cuts 60-70% of edges for dense cities.
    if is_preview:
        filtered = [
            (c, w) for c, w in zip(edge_colors, edge_widths)
            if w >= _PREVIEW_MIN_ROAD_WIDTH
        ]
        if filtered:
            edge_colors, edge_widths = zip(*filtered)  # type: ignore[assignment]
            edge_colors = list(edge_colors)
            edge_widths = list(edge_widths)

            # Rebuild a subgraph with only the kept edges
            edges_to_keep = [
                (u, v, k) for (u, v, k), w in zip(
                    g_visible.edges(keys=True), get_edge_styles(g_visible, theme)[1],
                )
                if w >= _PREVIEW_MIN_ROAD_WIDTH
            ]
            g_filtered = g_visible.edge_subgraph(edges_to_keep).copy()
            g_filtered.graph.update(g_visible.graph)
            g_visible = g_filtered
            edge_colors, edge_widths = get_edge_styles(g_visible, theme)

    ox.plot_graph(
        g_visible, ax=ax, bgcolor=theme['bg'],
        node_size=0,
        edge_color=edge_colors,
        edge_linewidth=edge_widths,
        show=False,
        close=False,
    )
    ax.set_aspect("equal", adjustable="box")
    ax.set_xlim(crop_xlim)
    ax.set_ylim(crop_ylim)

    create_gradient_fade(ax, theme['gradient_color'], location='bottom', zorder=_ZORDER["gradient"])
    create_gradient_fade(ax, theme['gradient_color'], location='top', zorder=_ZORDER["gradient"])


def _draw_brand_mark(ax, theme: dict[str, str], font_attr, size_pt: float, scale: float) -> None:
    """Sello de MapToArt abajo a la DERECHA, pegado al borde.

    Se dibuja SIEMPRE, tambien en las previsualizaciones: identifica el poster
    venga de donde venga. La atribucion de OpenStreetMap, en cambio, cuelga de
    show_attribution y vive en la esquina opuesta.

    El pin va en el extremo y el nombre a su izquierda, para que el bloque se
    pegue al borde igual que la linea de OSM se pega al suyo. Asi no hace falta
    medir el ancho del texto en tiempo de dibujado: ambos se anclan a su borde.

    Todo se coloca con desplazamientos en PUNTOS tipograficos, no en fracciones
    del eje. Un offset en fracciones se estira con la proporcion del poster: el
    mismo numero separa distinto en un 2x3 que en un cuadrado.
    """
    colour = theme["text"]
    fig = ax.figure
    pin_pt = size_pt * 1.15

    def anchored(dx_pt: float, dy_pt: float):
        return ax.transAxes + _ScaledTranslation(dx_pt / 72.0, dy_pt / 72.0, fig.dpi_scale_trans)

    # Pin perfilado en el extremo derecho, con la punta en la linea base.
    pin_tr = anchored(-_PIN_HALF_W * pin_pt, _PIN_TIP_DY * pin_pt)
    ax.plot(
        [0.98], [0.02], transform=pin_tr, linestyle="none",
        marker=_BRAND_PIN, markersize=pin_pt,
        markerfacecolor="none", markeredgecolor=colour,
        markeredgewidth=max(0.4, 0.8 * scale), alpha=0.5,
        zorder=_ZORDER["text"], clip_on=False,
    )
    # Punto interior: circulo normal desplazado a la cabeza del pin, con el
    # tamano ya convertido a puntos. Definirlo como path aparte lo descolocaba.
    ax.plot(
        [0.98], [0.02],
        transform=anchored(-_PIN_HALF_W * pin_pt, (_PIN_TIP_DY + _PIN_DOT_DY) * pin_pt),
        linestyle="none", marker="o", markersize=_PIN_DOT_D * pin_pt,
        markerfacecolor=colour, markeredgecolor="none", alpha=0.5,
        zorder=_ZORDER["text"], clip_on=False,
    )
    ax.text(
        # "MapToArt", no "MAPTOART": es el nombre de la marca tal cual se
        # escribe, y en versalitas sobre un poster se lee como un grito.
        0.98, 0.02, "MapToArt",
        transform=anchored(-(2 * _PIN_HALF_W * pin_pt + 0.30 * size_pt), 0),
        color=colour, alpha=0.5,
        ha="right", va="baseline", fontproperties=font_attr, zorder=_ZORDER["text"],
    )


def _apply_typography(
    fig: Any,  # pylint: disable=unused-argument  # kept: 17 call sites pass it
    ax: Any,
    display_city: str,
    display_country: str,
    point: tuple[float, float],
    theme: dict[str, str],
    fonts: dict[str, str] | None,
    width: float,
    height: float,
    *,
    show_attribution: bool = True,
) -> None:
    """Scale fonts, render city/country/coords/attribution text."""
    scale_factor = min(height, width) / 12.0
    base_main = _BASE_FONT_CITY
    base_sub = _BASE_FONT_COUNTRY
    base_coords = _BASE_FONT_COORDS
    base_attr = _BASE_FONT_ATTR

    active_fonts = fonts or _get_fonts()
    _required_weights = ("light", "regular", "bold")
    if active_fonts and all(k in active_fonts for k in _required_weights):
        font_sub = FontProperties(fname=active_fonts["light"], size=base_sub * scale_factor)
        font_coords = FontProperties(fname=active_fonts["regular"], size=base_coords * scale_factor)
        font_attr = FontProperties(fname=active_fonts["light"], size=base_attr * scale_factor)
    else:
        active_fonts = None  # ensure monospace path is used for city font too
        font_sub = FontProperties(family="monospace", weight="normal", size=base_sub * scale_factor)
        font_coords = FontProperties(family="monospace", size=base_coords * scale_factor)
        font_attr = FontProperties(family="monospace", size=base_attr * scale_factor)

    if is_latin_script(display_city):
        spaced_city = "  ".join(list(display_city.upper()))
    else:
        spaced_city = display_city

    base_adjusted_main = base_main * scale_factor
    city_char_count = len(display_city)
    if city_char_count > _CITY_NAME_SCALE_THRESHOLD:
        length_factor = _CITY_NAME_SCALE_THRESHOLD / city_char_count
        adjusted_font_size = max(base_adjusted_main * length_factor, 10 * scale_factor)
    else:
        adjusted_font_size = base_adjusted_main

    if active_fonts:
        font_main_adjusted = FontProperties(fname=active_fonts["bold"], size=adjusted_font_size)
    else:
        font_main_adjusted = FontProperties(family="monospace", weight="bold", size=adjusted_font_size)

    ax.text(
        0.5, _POS_CITY_Y, spaced_city,
        transform=ax.transAxes, color=theme["text"],
        ha="center", fontproperties=font_main_adjusted, zorder=_ZORDER["text"],
    )
    ax.text(
        0.5, _POS_COUNTRY_Y, display_country.upper(),
        transform=ax.transAxes, color=theme["text"],
        ha="center", fontproperties=font_sub, zorder=_ZORDER["text"],
    )

    lat, lon = point
    lat_dir = "N" if lat >= 0 else "S"
    lon_dir = "E" if lon >= 0 else "W"
    coords = f"{abs(lat):.4f}\u00b0 {lat_dir} / {abs(lon):.4f}\u00b0 {lon_dir}"
    ax.text(
        0.5, _POS_COORDS_Y, coords,
        transform=ax.transAxes, color=theme["text"], alpha=0.7,
        ha="center", fontproperties=font_coords, zorder=_ZORDER["text"],
    )

    ax.plot(
        [0.4, 0.6], [_POS_DIVIDER_Y, _POS_DIVIDER_Y],
        transform=ax.transAxes, color=theme["text"],
        linewidth=1 * scale_factor, zorder=_ZORDER["text"],
    )

    # El sello de MapToArt va siempre, tambien en previsualizacion: identifica
    # el poster venga de donde venga. La atribucion de OSM es la que se puede
    # ocultar, y vive en la esquina opuesta.
    _draw_brand_mark(ax, theme, font_attr, base_attr * scale_factor, scale_factor)

    if show_attribution:
        ax.text(
            0.02, 0.02, "\u00a9 OpenStreetMap contributors",
            transform=ax.transAxes, color=theme["text"], alpha=0.5,
            ha="left", va="bottom", fontproperties=font_attr, zorder=_ZORDER["text"],
        )
