"""Qt audio output selection and PCM WAV helpers (install with [audio])."""

from io import BytesIO
import wave

import numpy as np
from PySide6.QtMultimedia import QAudioFormat, QMediaDevices


def audio_output_devices():
    return [(bytes(device.id()).hex(), device.description())
            for device in QMediaDevices.audioOutputs()]


def resolve_audio_device(device_id):
    if device_id:
        for device in QMediaDevices.audioOutputs():
            if bytes(device.id()).hex() == device_id:
                return device
        raise RuntimeError('選択した音声出力デバイスが見つかりません')
    device = QMediaDevices.defaultAudioOutput()
    if device.isNull():
        raise RuntimeError('音声出力デバイスがありません')
    return device


def wav_pcm(wav):
    with wave.open(BytesIO(wav), 'rb') as source:
        formats = {
            1: QAudioFormat.SampleFormat.UInt8,
            2: QAudioFormat.SampleFormat.Int16,
            4: QAudioFormat.SampleFormat.Int32,
        }
        sample_format = formats.get(source.getsampwidth())
        if sample_format is None:
            raise ValueError('対応していないWAVサンプル形式です')
        audio_format = QAudioFormat()
        audio_format.setSampleRate(source.getframerate())
        audio_format.setChannelCount(source.getnchannels())
        audio_format.setSampleFormat(sample_format)
        return source.readframes(source.getnframes()), audio_format


def apply_pan(pcm, audio_format, pan):
    """Apply a linear stereo balance; expand mono to stereo when panned."""
    pan = max(-100, min(100, pan)) / 100
    if not pan or not pcm:
        return pcm, audio_format
    channels = audio_format.channelCount()
    if channels not in (1, 2):
        raise ValueError('定位はモノラルまたはステレオ音声に対応しています')
    dtype = {
        QAudioFormat.SampleFormat.UInt8: np.dtype('u1'),
        QAudioFormat.SampleFormat.Int16: np.dtype('<i2'),
        QAudioFormat.SampleFormat.Int32: np.dtype('<i4'),
    }[audio_format.sampleFormat()]
    samples = np.frombuffer(pcm, dtype=dtype).reshape(-1, channels).astype(np.float64)
    offset = 128 if dtype == np.dtype('u1') else 0
    samples -= offset
    if channels == 1:
        samples = np.repeat(samples, 2, axis=1)
    samples *= [1 - max(0, pan), 1 + min(0, pan)]
    limits = np.iinfo(dtype)
    result = np.clip(np.rint(samples + offset), limits.min, limits.max).astype(dtype)
    output_format = QAudioFormat(audio_format)
    output_format.setChannelCount(2)
    return result.tobytes(), output_format

