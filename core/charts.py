"""Lecture des onglets de graphiques : un fichier par onglet dans HabConfig/dashboard/charts/."""

import logging
import re
from pathlib import Path

from core import CONFIG_DIR, read_toml

log = logging.getLogger(__name__)

CHARTS = CONFIG_DIR / "dashboard" / "charts"
TYPES = {"number", "bool", "state"}
MAX_POINTS = 1000  # par série envoyée à la page


def downsample(points: list[list], max_points: int = MAX_POINTS) -> list[list]:
    """Réduit une série numérique à environ max_points : par tranche de temps, le minimum et
    le maximum (dans leur ordre), pour garder les pics, et la dernière valeur. Inchangée si
    déjà assez courte."""
    if len(points) <= max_points:
        return points
    buckets = (max_points - 1) // 2
    start, span = points[0][0], points[-1][0] - points[0][0] + 1
    groups: list[list[list]] = [[] for _ in range(buckets)]
    for point in points:
        groups[(point[0] - start) * buckets // span].append(point)
    reduced = []
    for group in groups:
        if group:
            low = min(group, key=lambda p: p[1])
            high = max(group, key=lambda p: p[1])
            reduced.extend(sorted({id(low): low, id(high): high}.values()))
    if reduced[-1] is not points[-1]:  # la dernière valeur, celle qui tient jusqu'à maintenant
        reduced.append(points[-1])
    return reduced


def load_tabs(directory: Path = CHARTS) -> list[dict]:
    """Onglets, un par fichier .toml, dans l'ordre des noms de fichier. Nom (adresse) : celui
    du fichier sans préfixe de tri (« 1-climat.toml » : climat), titre par défaut."""
    tabs = []
    for path in sorted(directory.glob("*.toml")):
        content = read_toml(path)
        name = re.sub(r"^\d+-", "", path.stem)
        tabs.append(
            {
                "name": name,
                "title": str(content.get("title", name)),
                "duration": str(content.get("duration", "")),
                "live": bool(content.get("direct", False)),
                "charts": load_charts(content, path.name),
            }
        )
    return tabs


def load_charts(content: dict, file: str) -> list[dict]:
    """Graphiques d'un onglet ; graphique incorrect : ignoré, erreur au journal."""
    charts = []
    for chart in content.get("charts", []):
        try:
            charts.append(read_chart(chart))
        except (ValueError, TypeError, AttributeError) as err:
            log.error("%s : graphique ignoré : %s", file, err)
    return charts


def read_chart(chart: dict) -> dict:
    """Un graphique de charts.toml ; lève ValueError s'il est incorrect."""
    title = str(chart.get("title", ""))
    series = []
    for s in chart.get("series", []):
        if "path" not in s:
            raise ValueError(f"« {title} » : série sans path")
        path = str(s["path"]).strip("/")
        kind = s.get("type", "number")
        if kind not in TYPES:
            raise ValueError(f"« {title} » : type inconnu « {kind} »")
        if kind == "state" and not s.get("states"):
            raise ValueError(f"« {title} » : type state sans states")
        series.append(
            {
                "path": path,
                "label": s.get("label", path.rsplit("/", 1)[-1]),
                "unit": s.get("unit", ""),
                "type": kind,
                "step": bool(s.get("step", False)),
                **({"states": [str(x) for x in s["states"]]} if kind == "state" else {}),
            }
        )
    if not series:
        raise ValueError(f"« {title} » : aucune série")
    return {"title": title, "series": series}
