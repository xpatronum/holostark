"""Computation is optional, scoped to a conversation and isolated from the host."""
import asyncio
import json
import os
import re

from fastapi.testclient import TestClient
import pytest
from pydantic import ValidationError

from src.harness.codex import CodexHarness
from src.holostark.app import create_app
from src.holostark.config import ConsoleConfig
from src.holostark.errors import ProviderError
from src.holostark.python_canvas import AnalysisRequest, DockerPython, Figure
from src.holostark.registry import build_registry

BASE = "http://127.0.0.1:8097"
LAYOUT = {"title": {"text": "Sales"}, "xaxis": {"title": {"text": "Day"}},
          "yaxis": {"title": {"text": "Count"}}, "annotations": []}
TRACE = {"type": "scatter", "name": "Units", "x": [1, 2], "y": [20, 15]}


@pytest.mark.parametrize("patch", [{"type": "image"}, {"x": [0]}, {"y": [0, float("inf")]},
                                    {"hovertemplate": "<a>"}, {"line": {"dash": "invalid"}}])
def test_only_bounded_chart_data(patch):
    with pytest.raises(ValidationError):
        Figure.model_validate({"data": [TRACE | patch], "layout": LAYOUT})
    with pytest.raises(ValidationError):
        AnalysisRequest(code="pass", image="other")


def test_python_independent_from_database_and_disabled_by_default(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text("harness: {type: codex, python: {timeout: 9}}\n")
    monkeypatch.setenv("HOLOSTARK_CONFIG", str(path))
    monkeypatch.setenv("HOLOSTARK_MIC", "off")
    assert "python" not in CodexHarness().capabilities()
    with TestClient(create_app(native=False), base_url=BASE) as client:
        page = client.get("/")
        assert 'id="pythonPlot" class="plot"' in page.text
        assert 'style-src-elem' in page.headers["content-security-policy"]
        assert client.get("/assets/plotly.min.js").status_code == 200
        token = re.search('name="voice-token" content="([^"]+)', page.text)[1]
        with client.websocket_connect("ws://127.0.0.1:8097/dialogue", headers={"origin": BASE}) as ws:
            ws.send_json({"token": token, "speech": "off"})
            assert ws.receive_json()["capabilities"] == {"python": True, "web_search": "disabled",
                                                        "read_board": False}
    with TestClient(create_app(native=False, display_factory=None), base_url=BASE) as client:
        assert client.get("/assets/plotly.min.js").status_code == 404


def test_context_does_not_cross_sessions_or_reset():
    registry = build_registry(ConsoleConfig.model_validate({"harness": {"type": "codex", "python": {}}}))
    a, b = registry.create("harness"), registry.create("harness")
    assert a.python.runner is b.python.runner
    a.python.previous = Figure(data=[TRACE], layout=LAYOUT)
    assert TRACE["name"] not in a.python.instructions()
    assert b.python.previous is None
    a.reset()
    assert a.python.previous is None


def test_reject_broken_worker_results_and_timeouts(monkeypatch):
    runner = DockerPython(1)

    async def execute(payload):
        if json.loads(payload)["code"] == "timeout":
            raise TimeoutError
        return b'{"output": "private", "figure": {"html": "<script>"}}'

    monkeypatch.setattr(runner, "_run", execute)
    for case in ("invalid", "timeout"):
        with pytest.raises(ProviderError) as error:
            asyncio.run(runner.execute(case, None))
        assert "private" not in str(error.value)


@pytest.mark.skipif(not os.getenv("HOLOSTARK_TEST_PYTHON"), reason="Requires local holostark-python:1")
def test_docker_plot_followup_and_cancellation():
    async def run():
        runner = DockerPython(15)
        result = await runner.execute("""
import scipy, os
assert os.getuid() != 0
assert os.statvfs('/').f_flag & os.ST_RDONLY
assert not os.path.exists('/var/run/docker.sock')
assert not open("/proc/net/route").read().splitlines()[1:]
fig = go.Figure(go.Scatter(y=pd.Series([120, 96, 108])))
fig.add_annotation(x=1, y=96, text="min", arrowcolor="red")
fig.add_hline(y=100)
fig.add_vrect(x0=0,x1=1,fillcolor="red")
print(int(np.min(fig.data[0].y)))
""", None)
        assert result.output == "96" and result.figure.layout.annotations[0].text == "min"
        assert result.figure.layout.annotations[0].arrowcolor == "red"
        assert len(result.figure.layout.shapes) == 2
        edit = await runner.execute("fig = previous; fig.add_bar(x=[0,1,2], y=[1,3,4])", result.figure)
        assert len(edit.figure.data) == 2 and len(result.figure.data) == 1
        assert (await runner.execute("1/0", None)).error.startswith("ZeroDivisionError")
        with pytest.raises(ProviderError):
            await runner.execute("import os; os.write(1,b'x'*350000)", None)
        job = asyncio.create_task(runner.execute("import time;time.sleep(60)", None))
        await asyncio.sleep(1)
        with pytest.raises(ProviderError, match="занят"):
            await runner.execute("print(1)", None)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
        assert not runner.slot.locked()
        with pytest.raises(ProviderError, match="лимит"):
            await DockerPython(2).execute("import time;time.sleep(20)", None)
    asyncio.run(run())
