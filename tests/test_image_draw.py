from unittest import TestCase
from unittest.mock import Mock, call, patch

from stream_helper_core import image_draw

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    Image = ImageDraw = ImageFont = None


class ImageDrawCommandTests(TestCase):
    def test_round_rectangle_preserves_shape_order_and_rgba(self):
        draw = Mock()
        fill = (1, 2, 3, 127)
        image_draw.draw_rounded_rectangle(draw, (2, 3, 50, 60), 7, fill)
        self.assertEqual(draw.mock_calls, [
            call.rectangle([9, 3, 43, 60], fill=fill),
            call.rectangle([2, 10, 50, 53], fill=fill),
            call.ellipse([2, 3, 16, 17], fill=fill),
            call.ellipse([36, 3, 50, 17], fill=fill),
            call.ellipse([2, 46, 16, 60], fill=fill),
            call.ellipse([36, 46, 50, 60], fill=fill),
        ])

    def test_glow_preserves_all_eight_offsets_then_text(self):
        draw, font = Mock(), object()
        fill, glow = (3, 7, 11), (1, 2, 3)
        image_draw.draw_text_with_glow(draw, (10, 20), "テスト", font, fill, glow)
        shadow_positions = [(13, 23), (13, 17), (7, 23), (7, 17), (10, 23), (13, 20), (10, 17), (7, 20)]
        self.assertEqual(
            draw.mock_calls,
            [call.text(pos, "テスト", font=font, fill=glow) for pos in shadow_positions]
            + [call.text((10, 20), "テスト", font=font, fill=fill)],
        )

    def test_truncation_measures_bbox_width_not_right_coordinate(self):
        font = object()
        draw = Mock()
        draw.textbbox.side_effect = lambda xy, text, font: (-3, 0, len(text) * 7 - 3, 11)
        self.assertEqual(image_draw.truncate_text(draw, "日英 abc", font, 42), "日英 abc")
        self.assertEqual(image_draw.truncate_text(draw, "日英 abc", font, 41), "日英...")
        self.assertEqual(image_draw.truncate_text(draw, "", font, 0), "")
        self.assertEqual(image_draw.truncate_text(draw, "X", font, 0), "...")


class PillowImageDrawTests(TestCase):
    def setUp(self):
        if Image is None:
            self.skipTest("install stream-helper-core[image] for Pillow tests")

    def test_font_order_bold_and_regular(self):
        for bold, meiryo, yu in [(True, "meiryob.ttc", "YuGothB.ttc"), (False, "meiryo.ttc", "YuGothM.ttc")]:
            with self.subTest(bold=bold):
                paths = ["C:/Windows/Fonts/" + p for p in (meiryo, yu, "msgothic.ttc")]
                sentinel = object()
                with patch.object(image_draw.os.path, "exists", return_value=True) as exists, patch.object(
                    ImageFont, "truetype", side_effect=(OSError, ValueError, sentinel),
                ) as load, patch.object(ImageFont, "load_default") as default:
                    self.assertIs(image_draw.load_font(size=47, bold=bold), sentinel)
                self.assertEqual(exists.call_args_list, [call(p) for p in paths])
                self.assertEqual(load.call_args_list, [call(p, 47) for p in paths])
                default.assert_not_called()

    def test_font_missing_and_unreadable_fall_back_to_default(self):
        for exists, expected_attempts in ((False, 0), (True, 3)):
            with self.subTest(exists=exists):
                sentinel = object()
                with patch.object(image_draw.os.path, "exists", return_value=exists), patch.object(
                    ImageFont, "truetype", side_effect=OSError,
                ) as load, patch.object(ImageFont, "load_default", return_value=sentinel) as default:
                    self.assertIs(image_draw.load_font(), sentinel)
                self.assertEqual(load.call_count, expected_attempts)
                default.assert_called_once_with()

    def test_font_load_propagates_interrupt_and_exit(self):
        for exc in (KeyboardInterrupt, SystemExit):
            with self.subTest(exc=exc.__name__):
                with (
                    patch.object(image_draw.os.path, "exists", return_value=True),
                    patch.object(ImageFont, "truetype", side_effect=exc) as load,
                    patch.object(ImageFont, "load_default") as default,
                ):
                    with self.assertRaises(exc):
                        image_draw.load_font()
                    load.assert_called_once()
                    default.assert_not_called()

    def test_draw_round_rectangle_retains_exact_alpha_and_clips_corners(self):
        image = Image.new("RGBA", (44, 42))
        image_draw.draw_rounded_rectangle(ImageDraw.Draw(image), (4, 4, 36, 32), 8, (80, 12, 90, 101))
        self.assertEqual(image.getpixel((4, 4)), (0, 0, 0, 0))
        self.assertEqual(image.getpixel((20, 16)), (80, 12, 90, 101))
        self.assertEqual(image.getpixel((36, 18)), (80, 12, 90, 101))
        self.assertEqual(image.getbbox(), (4, 4, 37, 33))

    def test_actual_font_boundary_and_glow_pixels(self):
        font = ImageFont.load_default()
        image = Image.new("RGBA", (140, 45))
        draw = ImageDraw.Draw(image)
        title = "SP 長い title 日本語 mixed"
        x1, _, x2, _ = draw.textbbox((0, 0), title, font=font)
        self.assertEqual(image_draw.truncate_text(draw, title, font, x2 - x1), title)
        self.assertTrue(image_draw.truncate_text(draw, title, font, x2 - x1 - 1).endswith("..."))
        image_draw.draw_text_with_glow(draw, (12, 8), title, font, (180, 240, 200), (11, 22, 33))
        self.assertIsNotNone(image.getbbox())
