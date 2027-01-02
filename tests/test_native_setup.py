"""Cross-platform native setup checks without network access, CMake or GPU execution."""
from unittest.mock import Mock

import pytest

from src.holostark.launcher import native


@pytest.fixture
def commands(tmp_path, monkeypatch):
    process = Mock()
    process.check_output.return_value = native.AUDIOCPP_COMMIT
    monkeypatch.setattr(native, "subprocess", process)
    monkeypatch.setattr(native, "MIC_SOURCE", tmp_path / "audio.cpp/src")
    monkeypatch.setattr(native, "MIC_BUILD", tmp_path / "speaker probe/live")
    monkeypatch.delenv("AUDIOCPP_SRC", raising=False)

    def simulate(argv, *, check):
        assert check
        if argv[:2] == ["git", "clone"]:
            (argv[-1] / ".git").mkdir(parents=True)
            (argv[-1] / "CMakeLists.txt").touch()

    process.run.side_effect = simulate
    return process.run


def test_native_filenames():
    assert native.mic_library("windows").name == "audiocpp.dll"
    assert native.mic_library("macos").name == "libaudiocpp.dylib"
    assert native.mic_library("wsl").name == "libaudiocpp.so"


def test_mic_bootstraps_independently(commands):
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
    (native.MIC_SOURCE / ".git").mkdir(parents=True)
    native.subprocess.check_output.return_value = "wrong"
    with pytest.raises(RuntimeError, match="unchanged"):
        native.setup_mic()
    commands.assert_not_called()
