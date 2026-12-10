"""Render optional Prom cover frames around a supplier photo."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

RENDER_REVISION = 2

# Label, outline, accent line, and text on the outline-colored badge.
PALETTES = {
    'blue': ('Синьо-жовта', '#1739AC', '#F9D52E', '#FFFFFF'),
    'purple': ('Фіолетова', '#6926DA', '#5420A7', '#FFFFFF'),
    'royal_blue': ('Синя', '#1555C0', '#4387F4', '#FFFFFF'),
    'yellow': ('Жовта', '#F4BC16', '#E69B05', '#211700'),
    'emerald': ('Смарагдова', '#087A56', '#20AF80', '#FFFFFF'),
    'coral': ('Коралова', '#AC352F', '#F66F61', '#FFFFFF'),
    'graphite': ('Графітова', '#303745', '#6B778A', '#FFFFFF'),
    'terracotta': ('Теракотова', '#9C4931', '#D77A55', '#FFFFFF'),
}
FRAMES = {'off': 'Без рамки', **{key: palette[0] for key, palette in PALETTES.items()}}
BADGES = {
    'dispatch': 'Швидка відправка',
    'payment': 'Оплата при отриманні',
    'no_prepayment': 'Відправка без передоплати',
}
FONT = Path(__file__).with_name('static') / 'fonts' / 'DejaVuSans-Bold.ttf'


def settings(form):
    frame = form.get('photo_frame', 'off')
    selected = form.getlist('photo_badges')
    if frame not in FRAMES or any(key not in BADGES for key in selected):
        raise ValueError('Перевірте налаштування рамки фото.')
    return frame, [key for key in BADGES if key in selected]


def cover_source(images):
    if isinstance(images, list):
        return next((url for url in images if isinstance(url, str)
                     and url.startswith(('https://', 'http://'))), None)
    return None


def revision(source, frame, badges):
    return sha256(json.dumps([RENDER_REVISION, source, frame, badges]).encode()).hexdigest()[:24]


def render(source, frame, badges):
    with Image.open(BytesIO(source), formats=['JPEG', 'PNG', 'WEBP', 'GIF']) as original:
        if original.width * original.height > 16_000_000:
            raise ValueError('Photo exceeds pixel limit')
        box = (920 if badges else 1120, 1120)
        orientation = original.getexif().get(274)
        source_box = box[::-1] if orientation in (5, 6, 7, 8) else box
        original.thumbnail(source_box, Image.Resampling.LANCZOS)
        ImageOps.exif_transpose(original, in_place=True)
        photo = original.convert('RGBA')
    canvas = Image.new('RGB', (1200, 1200), 'white')
    left = 600 - photo.width // 2 - (95 if badges else 0)
    canvas.paste(photo, (left, 600 - photo.height // 2), photo)
    draw = ImageDraw.Draw(canvas)
    _, primary, accent, badge_text = PALETTES[frame]
    draw.rounded_rectangle((6, 6, 1193, 1193), radius=28, outline=primary, width=13)
    draw.line((34, 26, 1165, 26), fill=accent, width=5)
    if badges:
        font = ImageFont.truetype(str(FONT), 25)
    for index, key in enumerate(badges):
        lines = {
            'dispatch': 'Швидка\nвідправка',
            'payment': 'Оплата при\nотриманні',
            'no_prepayment': 'Відправка без\nпередоплати',
        }[key]
        top = 910 - (len(badges) - index - 1) * 100
        draw.rounded_rectangle((970, top, 1168, top + 88), radius=15, fill=primary)
        draw.multiline_text((1069, top + 42), lines, font=font, fill=badge_text, anchor='mm', align='center')
    result = BytesIO()
    canvas.save(result, 'JPEG', quality=90, optimize=True)
    return result.getvalue()
