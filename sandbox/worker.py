"""Single request inside the analysis image. Isolation is enforced by the container."""
import contextlib
import datetime
import io
import json
import sys

import numpy as np
import pandas as pd
import plotly.graph_objects as go


def values(items):
    if items is None:
        return []
    return [None if pd.isna(x) else x.isoformat() if isinstance(x, (datetime.date, pd.Timestamp))
            else str(x) if isinstance(x, np.datetime64) else x.item() if isinstance(x, np.generic)
            else x for x in items]


def shape(item):
    if item.type not in ("rect", "line"):
        raise ValueError("Use a line or rectangle for highlights")
    result = {"type": item.type, "x0": item.x0, "x1": item.x1, "y0": item.y0, "y1": item.y1,
              "xref": item.xref or "x", "yref": item.yref or "y"}
    if item.type == "rect":
        result.update(fillcolor=item.fillcolor or "red", opacity=item.opacity or 0.18)
    else:
        result["line"] = {"dash": item.line.dash or "dash", "color": item.line.color or "#efbd7e"}
    return result


def project(fig):
    # Avoid templates, external resources, typed-array encodings and HTML output.
    traces = []
    for trace in fig.data:
        if trace.type not in ("scatter", "bar", "pie"):
            raise ValueError("Use scatter, bar or pie traces")
        row = {"type": trace.type, "name": trace.name or ""}
        if trace.type == "pie":
            row.update(labels=values(trace.labels), values=values(trace.values))
        else:
            y = values(trace.y)
            row.update(x=values(trace.x) if trace.x is not None else list(range(len(y))), y=y)
            if isinstance(trace.marker.color, str):
                row["marker"] = {"color": trace.marker.color}
            if trace.type == "scatter":
                row["mode"] = trace.mode or "lines"
                if trace.line.dash or trace.line.color:
                    row["line"] = {"dash": trace.line.dash or "solid", "color": trace.line.color}
        traces.append(row)
    layout = fig.layout
    return {"data": traces, "layout": {
        "title": {"text": layout.title.text or ""},
        "xaxis": {"title": {"text": layout.xaxis.title.text or ""}},
        "yaxis": {"title": {"text": layout.yaxis.title.text or ""}},
        "annotations": [{"x": a.x, "y": a.y, "text": a.text, "xref": a.xref or "x",
                         "yref": a.yref or "y", "arrowcolor": a.arrowcolor,
                         "font": {"color": a.font.color}} for a in layout.annotations],
        "shapes": [shape(s) for s in layout.shapes],
    }}


def run():
    request = json.load(sys.stdin)
    previous = request.get("previous")
    scope = {"np": np, "pd": pd, "go": go, "previous": go.Figure(previous) if previous else None}
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exec(compile(request["code"], "<analysis>", "exec"), scope)
    figure = scope.get("fig")
    return {"output": output.getvalue().strip()[:3000],
            "figure": project(figure) if figure is not None else None}


try:
    print(json.dumps(run(), ensure_ascii=False, allow_nan=False, default=str))
except Exception as error:
    print(json.dumps({"error": f"{type(error).__name__} {str(error)[:360]}"}))
