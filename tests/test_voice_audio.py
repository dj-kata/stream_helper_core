from io import BytesIO
import struct
import unittest
from unittest.mock import Mock, patch
import wave

try:
    from stream_helper_core import voice_audio as audio
except ModuleNotFoundError as exc:
    if exc.name not in {"numpy", "PySide6"}:
        raise
    audio = None


def make_wav(pcm, width, channels=1, rate=22050):
    data = BytesIO()
    with wave.open(data, "wb") as file:
        file.setparams((channels, width, rate, 0, "NONE", "not compressed"))
        file.writeframes(pcm)
    return data.getvalue()


@unittest.skipIf(audio is None, "install stream-helper-core[audio]")
class VoiceAudioTests(unittest.TestCase):
    def test_pcm_and_qt_format_for_supported_sample_widths(self):
        for width, name in ((1, "UInt8"), (2, "Int16"), (4, "Int32")):
            with self.subTest(width=width):
                pcm = bytes(range(width * 4))
                result, fmt = audio.wav_pcm(make_wav(pcm, width, channels=2))
                self.assertEqual(result, pcm)
                self.assertEqual(fmt.sampleFormat(), getattr(audio.QAudioFormat.SampleFormat, name))
                self.assertEqual(fmt.channelCount(), 2)
                self.assertEqual(fmt.sampleRate(), 22050)

    def test_unsupported_24_bit_and_invalid_file(self):
        with self.assertRaisesRegex(ValueError, "対応していないWAV"):
            audio.wav_pcm(make_wav(bytes(3), 3))
        with self.assertRaises(EOFError):
            audio.wav_pcm(b"")

    def test_identity_for_centre_and_empty_data(self):
        pcm, fmt = audio.wav_pcm(make_wav(b"\x80", 1))
        for source, pan in ((pcm, 0), (b"", 60)):
            got, output = audio.apply_pan(source, fmt, pan)
            self.assertIs(got, source)
            self.assertIs(output, fmt)

    def test_mono_expansion_edges_and_unsigned_silence(self):
        pcm, fmt = audio.wav_pcm(make_wav(bytes([0, 128, 255]), 1))
        for pan, expected in (
            (-101, [0, 128, 128, 128, 255, 128]),
            (100, [128, 0, 128, 128, 128, 255]),
            (50, [64, 0, 128, 128, 192, 255]),
        ):
            with self.subTest(pan=pan):
                output, out_fmt = audio.apply_pan(pcm, fmt, pan)
                self.assertEqual(output, bytes(expected))
                self.assertEqual(out_fmt.channelCount(), 2)
                self.assertEqual(out_fmt.sampleRate(), fmt.sampleRate())
                self.assertEqual(out_fmt.sampleFormat(), fmt.sampleFormat())
                self.assertEqual(fmt.channelCount(), 1)

    def test_stereo_intermediate_pan_rounds_to_even(self):
        for width, code in ((2, "h"), (4, "i")):
            limit = 1 << (8 * width - 1)
            pcm = struct.pack("<4" + code, 1, limit - 1, -3, -limit)
            expected = struct.pack("<4" + code, 0, limit - 1, -2, -limit)
            with self.subTest(width=width):
                source, fmt = audio.wav_pcm(make_wav(pcm, width, channels=2))
                output, out_fmt = audio.apply_pan(source, fmt, 50)
                self.assertEqual(output, expected)
                self.assertEqual(out_fmt.channelCount(), 2)

    def test_unsupported_channel_count_for_nonzero_pan(self):
        pcm, fmt = audio.wav_pcm(make_wav(bytes(3), 1, channels=3))
        with self.assertRaisesRegex(ValueError, "モノラルまたはステレオ"):
            audio.apply_pan(pcm, fmt, 25)

    def test_device_order_hex_default_exact_match_and_missing(self):
        first, second, default = Mock(), Mock(), Mock()
        first.id.return_value, first.description.return_value = b"\x0a\x00", "first"
        second.id.return_value, second.description.return_value = b"\xfe", "second"
        default.isNull.return_value = False
        with patch.object(audio, "QMediaDevices") as devices:
            devices.audioOutputs.return_value = [second, first]
            devices.defaultAudioOutput.return_value = default
            self.assertEqual(audio.audio_output_devices(), [("fe", "second"), ("0a00", "first")])
            self.assertIs(audio.resolve_audio_device(""), default)
            self.assertIs(audio.resolve_audio_device("0a00"), first)
            with self.assertRaisesRegex(RuntimeError, "選択した音声出力デバイス"):
                audio.resolve_audio_device("0A00")
            devices.audioOutputs.return_value = [first]
            with self.assertRaisesRegex(RuntimeError, "選択した音声出力デバイス"):
                audio.resolve_audio_device("fe")
            default.isNull.return_value = True
            with self.assertRaisesRegex(RuntimeError, "音声出力デバイスがありません"):
                audio.resolve_audio_device("")
