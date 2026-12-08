"""Fit factual product titles to Prom's 130-character listing format."""
from functools import lru_cache
import re

TITLE_LENGTH = 130
# These phrases describe information displayed in the listing, independent of the merchandise.
BUYER_GUIDANCE = {
    True: ('деталі в описі', 'фото товару', 'перегляньте фото', 'дивіться характеристики',
           'опис і фото', 'до каталогу', 'фото та опис', 'опис товару', 'параметри товару', 'дивіться опис', 'відомості про товар',
           'детальні характеристики', 'перегляньте характеристики', 'фото в картці',
           'детальний опис', 'характеристики товару', 'параметри в описі'),
    False: ('детали в описании', 'фото товара', 'смотрите фото', 'смотрите характеристики',
            'описание и фото', 'из каталога', 'фото и описание', 'описание товара', 'сведения о товаре', 'полное описание',
            'подробные характеристики', 'смотрите параметры', 'фото в карточке',
            'подробное описание', 'характеристики товара', 'параметры в описании'),
}


@lru_cache(maxsize=2048)
def matching_suffix(room, candidates):
    choices = {0: ()}
    for phrase in candidates:
        size = len(phrase) + 2
        for used, suffix in tuple(choices.items()):
            length = used + size
            if length == room:
                return (*suffix, phrase)
            if length < room and length not in choices:
                choices[length] = (*suffix, phrase)
    return None


def exact_title(base, facts=(), *, ua=True, has_photo=True, preserve=0, alternate=False):
    facts = tuple(facts)
    return _exact_title(base, facts, ua, has_photo, preserve, alternate)


@lru_cache(maxsize=8192)
def _exact_title(base, facts, ua, has_photo, preserve, alternate):
    base = ' '.join(str(base or '').split()).strip(' ,–—')
    if base and len(base) == TITLE_LENGTH:
        return base
    facts = tuple(dict.fromkeys(' '.join(value.split()) for value in facts if value and value.strip()))
    guidance = tuple(value for value in BUYER_GUIDANCE[ua] if has_photo or 'фото' not in value)
    options = facts + (guidance[::-1] if alternate else guidance)
    words = base.split()
    while words:
        text = ' '.join(words).rstrip(' ,–—')
        if len(text) < preserve:
            break
        if len(text) <= TITLE_LENGTH:
            missing = tuple(value for value in options if value.casefold() not in text.casefold())
            suffix = matching_suffix(TITLE_LENGTH - len(text), missing)
            if suffix is not None:
                return ', '.join((text, *suffix))
        words.pop()
    return base[:TITLE_LENGTH].rstrip(' ,–—')


def brand_end(title, alias):
    if not alias:
        return 0
    match = re.search(re.escape(alias) + r'\)?', title, re.I)
    return match.end() if match else 0
