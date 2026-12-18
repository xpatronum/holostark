import numpy as np
import pytest

from src.tts.pauses import parse_pauses, render_pauses


def test_stress_and_punctuation_are_preserved_but_markers_are_not_spoken():
    plan = parse_pauses(' Сэр. [pause=500] Я проверил замо́к. ')
    assert plan.parts == ('Сэр.', 500, 'Я проверил замо́к.')
    assert plan.spoken_text == 'Сэр. Я проверил замо́к.'


@pytest.mark.parametrize('text', [
    '[pause=500]', '...', 'Сэр [pause=0]', 'Сэр [pause=-1]',
    'Сэр [pause=5001]', 'Сэр [pause=1.5]', 'Сэр [pause=abc]',
    'Сэр [pause=500', 'Сэр <break time="500ms"/> Всё готово.',
    'Сэр' + '[pause=50]' * 9, 'Сэр' + '[pause=5000]' * 4,
    'Сэр [pause=500] !!!',
])
def test_invalid_or_excessive_pauses_are_rejected(text):
    with pytest.raises(ValueError):
        parse_pauses(text)


def test_exact_added_silence_and_no_speech_trimming():
    calls = []
    speech = np.array([0, .1, .2, .3, 0], dtype=np.float32)
    def synthesize(text):
        calls.append(text)
        return speech, 24000
    audio, rate, pauses = render_pauses('[pause=100] За́мок.[pause=500] Замо́к.[pause=200]', synthesize)
    assert calls == ['За́мок.', 'Замо́к.']
    assert rate == 24000 and len(audio) == 2 * len(speech) + 19200
    assert [p['end_sample'] - p['start_sample'] for p in pauses] == [2400, 12000, 4800]
    for p in pauses:
        assert np.all(audio[p['start_sample']:p['end_sample']] == 0)
    np.testing.assert_array_equal(audio[2400:2405], speech)
    np.testing.assert_array_equal(audio[14405:14410], speech)


def test_plain_text_remains_one_unchanged_generation():
    wave = np.arange(10, dtype=np.float32) / 10
    calls = []
    def synthesize(text):
        calls.append(text)
        return wave, 24000
    result, rate, pauses = render_pauses('Привет, сэр.', synthesize)
    np.testing.assert_array_equal(result, wave)
    assert calls == ['Привет, сэр.'] and rate == 24000 and pauses == []


@pytest.mark.parametrize('wave', [[], [float('nan')], [[.1, .2]]])
def test_bad_fragment_cannot_be_hidden_by_a_pause(wave):
    with pytest.raises(ValueError):
        render_pauses('Сэр [pause=500]', lambda _: (wave, 24000))


def test_mixed_sample_rates_fail():
    rates = iter([24000, 16000])
    with pytest.raises(ValueError, match='different sample rates'):
        render_pauses('Сэр [pause=500] Готово', lambda _: ([.1], next(rates)))
