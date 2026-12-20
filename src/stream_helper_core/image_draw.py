"""Pillow drawing helpers ported from INFINITAS打鍵カウンタ (Apache-2.0).

See _licenses/ImageDraw-NOTICE.txt for the source and changes.
"""

import os

__all__ = ["load_font", "truncate_text", "draw_rounded_rectangle", "draw_text_with_glow"]


def load_font(size=28, bold=False):
    """システムフォントを読み込む"""
    from PIL import ImageFont

    # Windowsフォント
    windows_fonts = [
        "C:/Windows/Fonts/meiryob.ttc" if bold else "C:/Windows/Fonts/meiryo.ttc",  # メイリオ
        "C:/Windows/Fonts/YuGothB.ttc" if bold else "C:/Windows/Fonts/YuGothM.ttc",  # 游ゴシック
        "C:/Windows/Fonts/msgothic.ttc",  # MSゴシック
    ]

    for font_path in windows_fonts:
        if os.path.exists(font_path):
            try:
                return ImageFont.truetype(font_path, size)
            except Exception:  # Try the next font, but let process interrupts propagate.
                pass

    return ImageFont.load_default()


def truncate_text(draw, text, font, max_width):
    """
    テキストが長すぎる場合、省略記号を付けて切り詰める

    Args:
        draw: ImageDrawオブジェクト
        text: 元のテキスト
        font: フォント
        max_width: 最大幅

    Returns:
        str: 切り詰められたテキスト
    """
    # テキストの幅を取得
    bbox = draw.textbbox((0, 0), text, font=font)
    text_width = bbox[2] - bbox[0]

    if text_width <= max_width:
        return text

    # 省略記号を追加して切り詰め
    ellipsis = "..."
    ellipsis_bbox = draw.textbbox((0, 0), ellipsis, font=font)
    ellipsis_width = ellipsis_bbox[2] - ellipsis_bbox[0]

    # 1文字ずつ削りながら幅をチェック
    for i in range(len(text), 0, -1):
        truncated = text[:i] + ellipsis
        bbox = draw.textbbox((0, 0), truncated, font=font)
        truncated_width = bbox[2] - bbox[0]

        if truncated_width <= max_width:
            return truncated

    return ellipsis


def draw_rounded_rectangle(draw, coords, radius=10, fill=(0, 0, 0, 180)):
    """角丸矩形を描画"""
    x1, y1, x2, y2 = coords

    # 矩形本体
    draw.rectangle([x1 + radius, y1, x2 - radius, y2], fill=fill)
    draw.rectangle([x1, y1 + radius, x2, y2 - radius], fill=fill)

    # 四隅の円
    draw.ellipse([x1, y1, x1 + radius * 2, y1 + radius * 2], fill=fill)
    draw.ellipse([x2 - radius * 2, y1, x2, y1 + radius * 2], fill=fill)
    draw.ellipse([x1, y2 - radius * 2, x1 + radius * 2, y2], fill=fill)
    draw.ellipse([x2 - radius * 2, y2 - radius * 2, x2, y2], fill=fill)


def draw_text_with_glow(draw, position, text, font, fill=(255, 255, 255), glow_color=(0, 0, 0)):
    """光彩付きテキストを描画（多重影で光彩効果）"""
    x, y = position

    # 光彩効果（複数の影を重ねる）
    for offset in [(3, 3), (3, -3), (-3, 3), (-3, -3), (0, 3), (3, 0), (0, -3), (-3, 0)]:
        draw.text((x + offset[0], y + offset[1]), text, font=font, fill=glow_color)

    # 本体
    draw.text((x, y), text, font=font, fill=fill)
