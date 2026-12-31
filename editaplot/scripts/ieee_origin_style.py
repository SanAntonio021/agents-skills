"""Restyle a freshly rendered, single-page IEEE line or scatter graph in Origin."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from bootstrap_editaplot import _local_config
from editaplot_core import bootstrap_engine


def style_layer(op, layer, scale: float) -> dict:
    font = round(op.lt_float("font(Times New Roman)"))
    size = 8 * scale
    # Origin's native dashed grid has no alpha field. Composite on white.
    gray = op.ocolor("#DADADA")
    axes = {}
    for axis in ("x", "y", "x2", "y2"):
        settings = {
            "color": 1, "ticks": 5, "thickness": 0.7 * scale,
            "tickthickness": 0.7 * scale, "ticklength": 3 * scale,
            "mtickthickness": 0.6 * scale, "mticklength": 2.2 * scale,
            "label.font": font, "label.pt": size,
        }
        if axis in ("x", "y"):
            settings.update({
                "showAxes": 3, "showGrids": 1, "grid.majorType": 2,
                "grid.majorColor": gray, "grid.majorWidth": 0.35 * scale,
            })
        for prop, value in settings.items():
            layer.set_float(f"{axis}.{prop}", value)
        axes[axis] = {prop: layer.get_float(f"{axis}.{prop}") for prop in settings}

    labels = {}
    for obj in layer.obj.GraphObjects:
        name = obj.GetName()
        if name.startswith("_") or name == "3D":
            continue
        label = layer.label(name)
        if label.text:
            label.set_int("font", font)
            label.set_float("fsize", size)
            labels[name] = {"font": label.get_int("font"), "pt": label.get_float("fsize")}
    return {"axes": axes, "labels": labels}


def restyle(project: Path, width_in: float) -> dict:
    bootstrap_engine(_local_config().get("engine_home"))
    from origin_sciplot.origin_backend.execution_context import require_interactive_origin_context
    from origin_sciplot.origin_backend.export_utils import export_graph
    from origin_sciplot.origin_backend.session import OriginSession

    require_interactive_origin_context()
    with OriginSession(keep_open=False, connection_mode="new_isolated") as session:
        op = session.op
        if not op.open(str(project), asksave=False):
            raise RuntimeError("Origin could not open the newly rendered project")
        graph, = op.graph_list("p", True)
        graph.activate()
        scale = op.lt_float("page.width") / op.lt_float("page.resx") / width_in
        layers = [style_layer(op, layer, scale) for layer in graph]
        if not op.save():
            raise RuntimeError("Origin could not save the styled project")
        export_graph(op, graph, project.with_suffix(".png"), project.with_suffix(".pdf"),
                     project.with_suffix(".tif"), raster_width=round(width_in * 600))
        return {"width_in": width_in, "scale": scale, "layers": layers}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--width-in", type=float, default=3.5)
    args = parser.parse_args()
    print(json.dumps(restyle(args.project.resolve(), args.width_in)))
