"""Prepare distinct presentation for stores sharing the same supplier feed."""
from html import escape
import re

from prom_export import ukrainian_brand_title

STYLES = {
    'brand': 'Бренд на початку',
    'details': 'Характеристики на початку',
    'type': 'Тип товару на початку',
}
SPECIFICATIONS = re.compile(r'<p>Характеристики</p>\s*<ul>.*?</ul>', re.I | re.S)


def build_store_copy(enrichment, profile):
    content = dict(enrichment)
    brand = content.get('brand', '').strip()
    brand_pattern = re.compile(r'(?<!\w)' + re.escape(brand) + r'(?!\w)', re.I) if brand else None
    for locale, suffix, limit in (('ua', '', 130), ('ru', '_ru', 110)):
        title_key = 'seo_title' + suffix
        description_key = 'description_html' + suffix
        title = content.get(title_key, content['seo_title'])
        description = content.get(description_key, content['description_html'])
        parts = [part.strip() for part in title.split(',') if part.strip()]
        style = profile['style']
        if style == 'brand' and parts and brand_pattern:
            match = brand_pattern.search(parts[0])
            if match and match.start():
                end = match.end()
                alias = re.match(r'\s*\([^()]+\)', parts[0][end:])
                if alias:
                    end += alias.end()
                parts[0] = parts[0][match.start():end] + ' — ' + (
                    parts[0][:match.start()] + parts[0][end:]).strip()
        elif style == 'details' and len(parts) > 1:
            detail = next((part for part in parts[1:] if re.match(
                r'^(колір|цвет|матеріал|материал|розмір|размер)\s', part, re.I)), None)
            if detail:
                parts.remove(detail)
                parts.insert(0, detail.capitalize() if not detail.islower() and ' ' not in detail else
                             detail[0].upper() + detail[1:])
        elif style == 'type' and len(parts) > 1:
            parts[1:] = reversed(parts[1:])

        new_title = ', '.join(parts)
        if len(new_title) > limit:
            new_title = new_title[:limit + 1].rsplit(' ', 1)[0].rstrip(' ,—')
        content[title_key] = (ukrainian_brand_title(new_title, brand, content.get('brand_uk'))
                              if locale == 'ua' else new_title)
        specs = SPECIFICATIONS.search(description)
        if style == 'details' and specs:
            description = specs[0] + description[:specs.start()] + description[specs.end():]
        elif style == 'brand' and brand:
            label = 'Бренд' if locale == 'ua' else 'Марка'
            description = f'<p>{label}: {escape(brand)}.</p>' + description
        elif style == 'type':
            label = 'Товар' if locale == 'ua' else 'Изделие'
            description = f'<p>{label}: {escape(parts[0])}.</p>' + description
        intro = profile.get('intro_' + locale)
        content[description_key] = f'<p>{escape(intro)}</p>{description}' if intro else description
    return content
