"""音频预处理：响度归一化、峰值限幅、WAV 读写与解码重采样。"""

from __future__ import annotations

import wave

import numpy as np
import pytest

from course2md.asr import audio


def _dbfs(samples: np.ndarray) -> float:
    return 20.0 * float(np.log10(np.sqrt(np.mean(samples**2))))


def _sine(amplitude: float, seconds: float = 1.0, rate: int = audio.SAMPLE_RATE) -> np.ndarray:
    t = np.arange(int(rate * seconds)) / rate
    return (amplitude * np.sin(2 * np.pi * 440 * t)).astype(np.float32)


def test_quiet_recordings_are_raised_to_the_target_loudness():
    quiet = _sine(0.01)
    scaled, gain_db = audio.normalize(quiet)
    assert _dbfs(scaled) == pytest.approx(audio.TARGET_RMS_DBFS, abs=0.1)
    assert gain_db > 20  # 远场录音要放大几十 dB


def test_a_single_spike_is_limited_below_the_ceiling():
    # 大部分很安静，只有一个尖峰：拉到目标响度会让尖峰远超满幅，必须整体回退
    samples = _sine(0.01)
    samples[100] = 0.9
    scaled, gain_db = audio.normalize(samples)
    assert float(np.abs(scaled).max()) == pytest.approx(audio.PEAK_CEILING, rel=1e-4)
    assert _dbfs(scaled) < audio.TARGET_RMS_DBFS
    assert scaled[100] / samples[100] == pytest.approx(10 ** (gain_db / 20.0), rel=1e-3)


def test_silence_stays_finite():
    scaled, _ = audio.normalize(np.zeros(1600, dtype=np.float32))
    assert np.all(np.isfinite(scaled)) and not scaled.any()


def test_wav_round_trip_clips_out_of_range_samples(tmp_path):
    samples = np.array([0.0, 0.5, -0.5, 1.5, -1.5], dtype=np.float32)
    path = audio.write_wav(samples, tmp_path / "nested" / "a.wav")
    restored = audio.read_wav(path)
    assert restored == pytest.approx([0.0, 0.5, -0.5, 1.0, -1.0], abs=1 / 16384)


@pytest.mark.parametrize(("channels", "rate"), [(2, audio.SAMPLE_RATE), (1, 44100)])
def test_read_wav_rejects_other_layouts(tmp_path, channels, rate):
    path = tmp_path / "other.wav"
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\0\0" * channels * 10)
    with pytest.raises(ValueError, match="16 kHz 单声道"):
        audio.read_wav(path)


def _stereo_wav(path, seconds: float, rate: int = 44100):
    left = (_sine(0.2, seconds, rate) * 32767).astype(np.int16)
    frames = np.column_stack([left, left]).reshape(-1)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(frames.tobytes())
    return path


def test_decode_resamples_to_16k_mono(tmp_path):
    pytest.importorskip("av")
    samples = audio.decode(_stereo_wav(tmp_path / "in.wav", 1.5))
    assert samples.dtype == np.float32 and samples.ndim == 1
    assert samples.size == pytest.approx(1.5 * audio.SAMPLE_RATE, rel=0.01)
    assert float(np.abs(samples).max()) <= 1.0


def test_prepare_writes_a_normalized_wav_and_reports_duration(tmp_path):
    pytest.importorskip("av")
    wav, duration = audio.prepare(_stereo_wav(tmp_path / "in.wav", 2.0), tmp_path / "out" / "audio.wav")
    assert duration == pytest.approx(2.0, rel=0.01)
    assert _dbfs(audio.read_wav(wav)) == pytest.approx(audio.TARGET_RMS_DBFS, abs=0.5)


def test_decode_reports_a_file_without_audio_frames(tmp_path):
    pytest.importorskip("av")
    path = tmp_path / "empty.wav"
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(audio.SAMPLE_RATE)
    with pytest.raises(audio.AudioError, match="音轨是空的"):
        audio.decode(path)


def test_a_damaged_file_is_reported_as_an_audio_error(tmp_path):
    pytest.importorskip("av")
    path = tmp_path / "lecture.mp4"
    path.write_bytes(b"not a video" * 100)  # 下载中断、改错扩展名的文件
    with pytest.raises(audio.AudioError, match=r"lecture\.mp4.*重新运行"):
        audio.decode(path)


def test_a_video_without_sound_is_reported_as_an_audio_error(tmp_path):
    av = pytest.importorskip("av")
    path = tmp_path / "silent.mp4"
    with av.open(str(path), "w") as container:
        stream = container.add_stream("mpeg4", rate=5)
        stream.width, stream.height, stream.pix_fmt = 32, 32, "yuv420p"
        for _ in range(3):
            frame = av.VideoFrame.from_ndarray(np.zeros((32, 32, 3), dtype=np.uint8), format="rgb24")
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    with pytest.raises(audio.AudioError, match="没有音轨"):
        audio.decode(path)


def test_audio_errors_survive_the_trip_from_a_node_to_the_hub():
    from course2md.errors import rebuild_error

    rebuilt = rebuild_error("AudioError", "「a.mp4」没有音轨")
    assert isinstance(rebuilt, audio.AudioError)
