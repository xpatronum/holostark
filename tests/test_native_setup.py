"""Cross-platform native setup checks without network access, CMake or GPU execution."""
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.holostark.launcher import native
from src.runtime import audiocpp
from src.tts import drama3, presets


@pytest.fixture
def commands(tmp_path, monkeypatch):
    process = Mock()
    process.check_output.return_value = native.AUDIOCPP_COMMIT
    monkeypatch.setattr(native, "subprocess", process)
    monkeypatch.setattr(native, "LAB_BUILD", tmp_path / "audio.cpp/build")
    monkeypatch.setattr(native, "MIC_BUILD", tmp_path / "speaker probe/live")
    monkeypatch.setattr(native, "MODEL_PATH", tmp_path / native.GGUF)
    for var in ("AUDIOCPP_SRC", "DRAMA3_CUDA_ARCH", "DRAMA3_BACKEND", "DRAMA3_CPU_LAYERS"):
        monkeypatch.delenv(var, raising=False)

    def simulate(argv, *, check):
        assert check
        if argv[:2] == ["git", "clone"]:
            (argv[-1] / ".git").mkdir(parents=True)
            (argv[-1] / "CMakeLists.txt").touch()

    process.run.side_effect = simulate
    return process.run


def test_native_filenames():
    assert native.lab_server("windows").name == "audiocpp_server.exe"
    assert native.lab_server("macos").name == "audiocpp_server"
    assert native.mic_library("windows").name == "audiocpp.dll"
    assert native.mic_library("macos").name == "libaudiocpp.dylib"


def test_portable_reference_defaults_and_upgrade(tmp_path, monkeypatch):
    monkeypatch.setattr(drama3, "PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("DRAMA3_BACKEND", "cpu")
    monkeypatch.delenv("DRAMA3_DATASET", raising=False)
    monkeypatch.delenv("DRAMA3_REFERENCES", raising=False)
    current = tmp_path / "data/voice"
    settings = drama3.Settings.environment()
    assert settings.dataset == current and settings.references == ("0011",)
    old = tmp_path / "data/jarvis_ru/corpus_v1"
    old.mkdir(parents=True)
    (old / "train.jsonl").touch()
    assert drama3.Settings.environment().references == ("0011", "0012", "0015")
    current.mkdir()
    assert drama3.Settings.environment().dataset == current


def test_native_log_filter_keeps_errors(capsys):
    audiocpp._relay_cuda_logs(BytesIO(
        b"CUDA Graph id 24 reused\nggml_backend_cuda_graph_compute: CUDA graph warmup complete\n"
        b"CUDA Graph id 24 failed\nother error\n"
    ))
    assert capsys.readouterr().err == "CUDA Graph id 24 failed\nother error\n"
    assert native.mic_library("wsl").name == "libaudiocpp.so"


@pytest.mark.parametrize("backend,layers", [("cpu", 40), ("cuda", 22), ("metal", 0)])
def test_lab_build_matches_runtime(commands, monkeypatch, backend, layers):
    monkeypatch.setattr(presets, "detect_host", lambda: SimpleNamespace(backend=backend))
    native.setup_lab(backend, download=False)
    configure = commands.call_args_list[-2].args[0]
    assert "-DAUDIOCPP_MODELS=fish_drama3" in configure
    assert ("-DENGINE_ENABLE_CUDA=ON" in configure) == (backend == "cuda")
    assert ("-DENGINE_ENABLE_METAL=ON" in configure) == (backend == "metal")
    assert ("-DCMAKE_CUDA_ARCHITECTURES=native" in configure) == (backend == "cuda")
    assert commands.call_args.args[0][-2:] == ["audiocpp_cli", "audiocpp_server"]
    config = drama3.native_config(drama3.Settings.environment(), {})
    assert config["backend"] == backend
    options = config["models"][0]["session_options"]
    assert options["moe_cpu_expert_layers"] == layers
    assert options["fish_drama3.perf_mode"] == ("cuda_perf" if backend == "cuda" else "off")


def test_lab_overrides_and_existing_weight_checksum(commands, monkeypatch):
    monkeypatch.setenv("DRAMA3_BACKEND", "cuda")
    monkeypatch.setenv("DRAMA3_CUDA_ARCH", "89")
    native.MODEL_PATH.write_bytes(b"corrupt")
    with pytest.raises(RuntimeError, match="SHA-256"):
        native.setup_lab(drama3.Settings.environment().device.partition(":")[0])
    assert "-DCMAKE_CUDA_ARCHITECTURES=89" in commands.call_args_list[-2].args[0]
    monkeypatch.setenv("DRAMA3_BACKEND", "typo")
    with pytest.raises(ValueError, match="DRAMA3_BACKEND"):
        drama3.Settings.environment()


def test_mic_bootstraps_independently(commands, monkeypatch):
    monkeypatch.setattr(native, "_weights", lambda: pytest.fail("Mic setup must not access the GGUF"))
    native.setup_mic()
    assert any(native.AUDIOCPP_COMMIT in call.args[0] for call in commands.call_args_list)
    configure = commands.call_args_list[-2].args[0]
    assert "-DAUDIOCPP_MODELS=gigaam_asr,open_wake_word" in configure
    assert "-DENGINE_ENABLE_CUDA=OFF" in configure
    assert commands.call_args.args[0][-1] == "audiocpp"


@pytest.mark.parametrize("system", ["macos", "linux"])
def test_mic_openmp_flags_are_specific_to_apple_clang(commands, monkeypatch, system):
    monkeypatch.setattr(native, "system_name", lambda: system)
    native.setup_mic()
    configure = commands.call_args_list[-2].args[0]
    for flag in ("-DENGINE_ENABLE_OPENMP=OFF", "-DGGML_OPENMP=OFF"):
        assert (flag in configure) == (system == "macos")


def test_mic_reuses_custom_source(commands, tmp_path, monkeypatch):
    source = tmp_path / "custom audio.cpp"
    source.mkdir()
    (source / "CMakeLists.txt").touch()
    native.MIC_BUILD.mkdir(parents=True)
    (native.MIC_BUILD / "CMakeCache.txt").write_text(f"CMAKE_HOME_DIRECTORY:INTERNAL={source}\n")
    native.setup_mic()
    assert commands.call_count == 2
    assert source in commands.call_args_list[0].args[0]
    monkeypatch.setenv("AUDIOCPP_SRC", str(tmp_path / "invalid"))
    with pytest.raises(FileNotFoundError, match="AUDIOCPP_SRC"):
        native.setup_mic()


def test_wrong_checkout_stays_intact(commands):
    (native.LAB_BUILD.parent / "src/.git").mkdir(parents=True)
    native.subprocess.check_output.return_value = "wrong"
    with pytest.raises(RuntimeError, match="unchanged"):
        native.setup_lab("cpu", download=False)
    commands.assert_not_called()
