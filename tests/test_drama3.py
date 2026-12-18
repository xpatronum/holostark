import base64
from io import BytesIO
import json

from fastapi.testclient import TestClient
import numpy as np
import pytest
import soundfile as sf

from src.tts.drama3 import DramaEngine, Settings, create_app, discover, native_config


@pytest.fixture
def settings(tmp_path):
    rows = []
    for ref in ("0011", "0012"):
        sf.write(tmp_path / f"{ref}.wav", np.ones(24000) * 0.1, 24000)
        rows.append(json.dumps({"audio": f"{ref}.wav", "text": f"Образец {ref}.",
                                "language": "russian", "speaker": "jarvis_ru"}))
    (tmp_path / "train.jsonl").write_text("\n".join(rows))
    return Settings(tmp_path / "test.gguf", tmp_path, tmp_path / "out", tmp_path / "asr",
                    references=("0012", "0011"), device="cuda:0")


def test_native_config(settings):
    refs, default, _ = discover(settings)
    config = native_config(settings, refs)
    assert config["host"] == "127.0.0.1" and config["backend"] == "cuda"
    model, = config["models"]
    assert model["family"] == "fish_drama3" and model["mode"] == "streaming"
    assert model["default_voice_preset"] == default == "0012"
    assert list(model["voice_presets"]) == ["0012", "0011"]
    assert model["voice_presets"]["0011"]["reference_text"] == "Образец 0011."
    assert model["session_options"]["moe_cpu_expert_layers"] == settings.cpu_layers
    assert model["session_options"]["fish_drama3.perf_mode"] == "cuda_perf"
    settings.cpu_layers = 41
    with pytest.raises(ValueError):
        native_config(settings, refs)


class MockServer(DramaEngine):
    def load(self, checkpoint):
        self.loaded = checkpoint
        return 0

    def _api(self, endpoint, payload=None, timeout=600):
        assert endpoint == "/v1/tasks/run" and payload["model"] == "drama-3"
        request = payload["request"]
        self.requests.append(request)
        if request["max_tokens"] == 32:
            return {"custom_schema_output": {"data": {"reached_limit": True}}}
        out = BytesIO()
        sf.write(out, np.full(4410, 0.25), 44100, format="WAV")
        return {"audio": base64.b64encode(out.getvalue()).decode()}


def test_speech_and_pauses(settings):
    with TestClient(create_app(settings, MockServer)) as api:
        engine = api.app.state.manager.engine
        engine.requests = []
        config = api.get("/api/config").json()
        assert config["model_id"] == "drama-3" and config["sample_rate"] == 44100
        assert all(c["backend"] == "fish_drama3" for c in config["checkpoints"])
        body = {"input": "[sighs] Добрый вечер. [pause=300] Сэр.", "voice": "jarvis_ru",
                "model": "drama-3", "seed": 42, "max_tokens": 256}
        response = api.post("/v1/audio/speech", json=body)
        assert response.status_code == 200 and response.headers["X-Drama3-Reference"] == "0012"
        pcm, rate = sf.read(BytesIO(response.content))
        assert rate == 44100 and len(pcm) == rate // 2
        assert not pcm[4410:-4410].any()
        first, second = engine.requests
        assert first["text"] == "[sighs] Добрый вечер." and second["text"] == "Сэр."
        assert first["seed"] == 42 and second["max_tokens"] == 256
        assert first["voice_ref"] == str(settings.dataset / "0012.wav")
        assert first["options"] == {"reference_text": "Образец 0012.", "temperature": 0.9,
                                    "top_p": 0.9, "top_k": 4097}
        job = api.get("/api/jobs/" + response.headers["X-Job-ID"]).json()
        assert job["results"][0]["spoken_text"] == "Добрый вечер. Сэр."
        assert api.post("/v1/audio/speech", json={**body, "voice": "unknown"}).status_code == 422
        assert api.post("/v1/audio/speech", json={**body, "model": "unsupported"}).status_code == 422
        failed = api.post("/v1/audio/speech", json={**body, "max_tokens": 32})
        assert failed.status_code == 502 and "лимит" in failed.json()["detail"]
    assert engine.loaded is None


def test_one_reference_with_optional_validation_and_history(settings):
    from src.tts.mask import IVoiceEngine

    assert issubclass(DramaEngine, IVoiceEngine)
    settings.references = ("0011",)
    (settings.dataset / "train.jsonl").write_text(json.dumps({
        "audio": "0011.wav", "text": "Good morning.", "speaker": "my_voice", "language": "english",
    }))
    (settings.dataset / "validation.jsonl").write_text(json.dumps({"audio": "0012.wav", "text": "Hello."}))
    with TestClient(create_app(settings, MockServer)) as api:
        api.app.state.manager.engine.requests = []
        config = api.get("/api/config").json()
        assert config["voice"] == "my_voice"
        assert config["language"] == "english"
        assert api.get("/api/references/0011").status_code == 200
        assert api.get("/api/references/0012").status_code == 404
        assert api.get("/api/references/validation-00").status_code == 200
        job = api.post("/api/generate", json={"prompt_ids": ["validation-00"], "analyze": False}).json()
        api.app.state.manager.futures[job["id"]].result(timeout=3)
        rating = {"job_id": job["id"], "index": 0, "naturalness": 4, "similarity": 5}
        assert api.post("/api/ratings", json=rating).status_code == 200
    with TestClient(create_app(settings, MockServer)) as api:
        saved = api.get(f'/api/jobs/{job["id"]}').json()
        assert saved["status"] == "done"
        result = saved["results"][0]
        assert result["rating"]["naturalness"] == 4
        assert api.get(result["audio_url"]).content.startswith(b"RIFF")


@pytest.mark.parametrize("ids", [(), ("0011", "0011"), ("absent",), ("0042",)])
def test_bad_reference_set(settings, ids):
    settings.references = ids
    with pytest.raises(ValueError):
        discover(settings)


def test_reference_must_stay_inside_dataset(settings):
    nested = settings.dataset / "nested"
    nested.mkdir()
    (nested / "train.jsonl").write_text(json.dumps({"audio": "../0011.wav", "text": "Пример."}))
    settings.dataset = nested
    settings.references = ("0011",)
    with pytest.raises(ValueError, match="Invalid"):
        discover(settings)


def test_wer_and_cer_keep_russian_words():
    from src.tts.evaluation import error_rates

    assert error_rates("Всё гото́во!", "все готово")["wer"] == 0
    score = error_rates("Всё готово.", "Все готов")
    assert score["wer"] == 0.5
    assert score["character_errors"] == 1
