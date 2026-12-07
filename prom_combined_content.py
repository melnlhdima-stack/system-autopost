"""Build Prom listing content from the facts supplied with each combined offer."""
import re
from functools import lru_cache
from html import escape, unescape
from xml.etree.ElementTree import SubElement

from marketplace_pricing import BRAND_IN_TITLE, PRICING_BRANDS, pricing_brand, pricing_label
from prom_export import BRAND_UKRAINIAN, ukrainian_brand_title
from prom_listing_titles import brand_end, exact_title


ALIASES = BRAND_UKRAINIAN | {
    'balenciaga': 'Баленсіага', 'bottega veneta': 'Боттега Венета',
    'bvlgari': 'Булгарі', 'celine': 'Селін', 'chanel': 'Шанель',
    'dolce & gabbana': 'Дольче енд Габбана', 'fendi': 'Фенді',
    'gucci': 'Гуччі', 'hermes': 'Ермес', 'jacquemus': 'Жакмюс',
    'loewe': 'Лоеве', 'miu miu': 'Міу Міу', 'prada': 'Прада',
    'valentino': 'Валентіно', 'ysl': 'Ів Сен-Лоран', 'marc jacobs': 'Марк Джейкобс',
    'michael kors': 'Майкл Корс', 'loro piana': 'Лоро Піана', 'diesel': 'Дізель',
    'jw pei': 'Джей Дабл’ю Пей', 'demellier': 'Демельє', 'polène': 'Полен',
    'tory burch': 'Торі Берч', 'chloe': 'Хлое', 'the row': 'Зе Роу',
    'brunello cucinelli': 'Брунелло Кучінеллі', 'hugo boss': 'Хуго Босс',
    'armani': 'Армані', 'versace': 'Версаче', 'dsquared2': 'Діскуерд2',
    'ami': 'Амі', 'karl lagerfeld': 'Карл Лагерфельд', 'premiata': 'Преміата',
    'chrome hearts': 'Хром Гартс', 'raf simons': 'Раф Сімонс',
}
EXTRA_BRANDS = sorted(ALIASES.keys() - PRICING_BRANDS.keys(), key=len, reverse=True)
EXTRA_BRAND_RE = re.compile(r'(?<!\w)(?:' + '|'.join(map(re.escape, EXTRA_BRANDS)) + r')(?!\w)', re.I)
TYPES = [
    (r'підвіск|подвеск|bag charm', 'Підвіска для сумки', 'Подвеска для сумки'),
    (r'гаманець|гаманці|кошел[еь]|wallet', 'Гаманець', 'Кошелёк'),
    (r'окуляр|очки|sunglasses', 'Окуляри', 'Очки'),
    (r'сумк|\bbag\b|рюкзак|клатч|планшетк', 'Сумка', 'Сумка'),
    (r'джинс|\bjeans\b', 'Джинси', 'Джинсы'),
    (r'зіп[ -]?худі|зип[ -]?худи|zip[ -]?hoodie', 'Зіп-худі', 'Зип-худи'),
    (r'худі|худи|hoodie', 'Худі', 'Худи'),
    (r'пуховик', 'Пуховик', 'Пуховик'),
    (r'вітрівк|вітровк|ветровк', 'Вітровка', 'Ветровка'),
    (r'куртк', 'Куртка', 'Куртка'),
    (r'жилет', 'Жилетка', 'Жилет'),
    (r'кросів|кроссов|sneaker', 'Кросівки', 'Кроссовки'),
    (r'черевик|ботин', 'Черевики', 'Ботинки'),
    (r'лофер', 'Лофери', 'Лоферы'),
    (r'футболк|t-shirt', 'Футболка', 'Футболка'),
    (r'кардиган', 'Кардиган', 'Кардиган'),
    (r'світшот|свитшот', 'Світшот', 'Свитшот'),
    (r'кофт|джемпер|светр|свитер', 'Кофта', 'Кофта'),
    (r'костюм', 'Костюм', 'Костюм'),
    (r'джогер|карго|штани|штаны|брюк', 'Штани', 'Брюки'),
    (r'ремен|ремін|ремень|belt', 'Ремінь', 'Ремень'),
    (r'шапк|балаклав', 'Шапка', 'Шапка'),
    (r'кепк|бейсбол', 'Кепка', 'Кепка'),
    (r'шарф', 'Шарф', 'Шарф'),
    (r'гольф|водолазк', 'Гольф', 'Водолазка'),
    (r'\bполо\b', 'Поло', 'Поло'),
]
TYPE_PATTERNS = [(re.compile(r, re.I), ua, ru) for r, ua, ru in TYPES]
PARAMS = {'размер': ('Розмір', 'Размер'), 'розмір': ('Розмір', 'Размер'),
          'колір': ('Колір', 'Цвет'), 'цвет': ('Колір', 'Цвет'),
          'матеріал': ('Матеріал', 'Материал'), 'материал': ('Матеріал', 'Материал'),
          'країна виробник': ('Країна виробник', 'Страна производитель'),
          'сезон': ('Сезон', 'Сезон'), 'склад': ('Склад', 'Состав'), 'состав': ('Склад', 'Состав')}
LOCALIZATION = [('чоловічий', 'мужской'), ('чоловіча', 'мужская'),
                ('чоловічі', 'мужские'), ('жіночий', 'женский'), ('жіноча', 'женская'),
                ('жіночі', 'женские'), ('бавовна', 'хлопок'), ('чорний', 'чёрный'),
                ('чорна', 'чёрная'), ('чорні', 'чёрные'), ('білий', 'белый'),
                ('біла', 'белая'), ('білі', 'белые'), ('сірий', 'серый'),
                ('сіра', 'серая'), ('сірі', 'серые'), ('довжина', 'длина'),
                ('блискавці', 'молнии'), ('Туреччина', 'Турция')]
OBSERVABLE = (
    (('Колір', 'Цвет'), (r'чорн\w*|черн\w*|чёрн\w*|black', 'Чорний'),
     (r'білий|біла|біле|білі|белый|белая|белое|белые|white', 'Білий'), (r'сір\w*|серый|серая|grey|gray', 'Сірий'),
     (r'бежев\w*|beige', 'Бежевий'),
     (r'зелен\w*|green', 'Зелений'), (r'коричнев\w*|brown', 'Коричневий')),
    (('Матеріал', 'Материал'), (r'бавовна|хлопок|cotton', 'Бавовна'),
     (r'нейлон\w*|nylon', 'Нейлон'), (r'трикотаж\w*', 'Трикотаж'), (r'вельвет\w*', 'Вельвет')),
    (('Стать', 'Пол'), (r'чоловіч\w*|мужск\w*|men', 'Чоловіча'),
     (r'жіноч\w*|женск\w*|women', 'Жіноча'), (r'унісекс|унисекс|unisex', 'Унісекс')),
    (('Застібка', 'Застёжка'), (r'на блискавці|на молнии|повний замок', 'Блискавка'),
     (r'на ґудзиках|на гудзиках|на пуговицах', 'Ґудзики')),
    (('Капюшон', 'Капюшон'), (r'з капюшоном|зі капюшоном|с капюшоном', 'Є'),
     (r'без капюшона|без капюшону', 'Немає')),
    (('Сезон', 'Сезон'), (r'зимов\w*|зимн\w*', 'Зима'),
     (r'демісезон\w*|демисезон\w*', 'Демісезон'), (r'літн\w*|летн\w*', 'Літо')),
)


@lru_cache(maxsize=8192)
def localized(text, ua):
    for left, right in LOCALIZATION:
        old, new = (right, left) if ua else (left, right)
        text = re.sub(old, lambda match: new.capitalize() if match[0][0].isupper() else new, text, flags=re.I)
    return text


def set_field(offer, tag, value):
    element = offer.find(tag)
    if element is None:
        element = SubElement(offer, tag)
    element.text = value


def detected_brand(offer, title, category):
    vendor = pricing_label(offer.findtext('vendor'))
    if vendor.casefold() in ('-', 'none', 'no brand', 'no name', 'власне виробництво', 'собственное производство'):
        vendor = ''
    source = re.sub(r'(?<!\w)LV(?!\w)', 'Louis Vuitton', title, flags=re.I)
    source = re.sub(r'\b(?:MiuMiu|Miu Mu)\b', 'Miu Miu', source, flags=re.I)
    source = re.sub(r'\bC\.?\s*P\.?\s+Company\b', 'CP Company', source, flags=re.I)
    title_matches = [match[0] for pattern in (BRAND_IN_TITLE, EXTRA_BRAND_RE) if (match := pattern.search(source))]
    category_brand = pricing_label(category)
    if category_brand.casefold() == 'lv':
        category_brand = 'Louis Vuitton'
    category_brand = category_brand if category_brand.casefold() in ALIASES else ''
    return source, pricing_brand({'brand': vendor or (max(title_matches, key=len) if title_matches else category_brand)})


@lru_cache(maxsize=4096)
def description_lines(description):
    lines = (pricing_label(line) for line in re.split(r'<br\s*/?>|</p>|\n', unescape(description), flags=re.I))
    cleaned = (re.sub(r'<[^>]+>', '', line).strip() for line in lines)
    return tuple(line for line in cleaned if line)


def enrich_offer(offer, category, category_parent):
    raw = pricing_label(offer.findtext('name_ua') or offer.findtext('name'))
    source, brand = detected_brand(offer, raw, category)
    alias = ALIASES.get(brand.casefold(), '')
    combined = ' '.join((source, category, category_parent))
    kind = next(((ua, ru) for regex, ua, ru in TYPE_PATTERNS if regex.search(source)), None)
    if kind is None:
        kind = next(((ua, ru) for regex, ua, ru in TYPE_PATTERNS if regex.search(combined)), ('', ''))
    fields = {}
    for node in offer.findall('param'):
        label, value = pricing_label(node.get('name')), pricing_label(node.text)
        if label.casefold() in ('', 'none', '-') or not value:
            continue
        names = PARAMS.get(label.casefold(), (label, label))
        fields.setdefault(names, value)
        if label in ('Размер', 'Розмір'):
            node.set('name', 'Розмір')
    for labels, *patterns in OBSERVABLE:
        matches = {value for pattern, value in patterns
                   if re.search(r'(?<!\w)(?:' + pattern + r')(?!\w)', source, re.I)}
        if labels not in fields and len(matches) == 1:
            value = matches.pop()
            fields[labels] = value
            SubElement(offer, 'param', name=labels[0]).text = value
    country_names = ('Країна виробник', 'Страна производитель')
    country = re.search(r'(?:країна[- ]виробник|країна виробництва|страна[- ]производитель|виготовлено в|made in)\s*[:–-]?\s*(Туреччин[аі]|Турци[яи]|Turkey)\b',
                        source + ' ' + (offer.findtext('description') or ''), re.I)
    if country and country_names not in fields:
        fields[country_names] = 'Туреччина'
        SubElement(offer, 'param', name=country_names[0]).text = 'Туреччина'
    if kind[0] and ('Тип виробу', 'Тип изделия') not in fields:
        fields[('Тип виробу', 'Тип изделия')] = kind[0]
        SubElement(offer, 'param', name='Тип виробу').text = kind[0]
    if brand:
        set_field(offer, 'vendor', brand)
    elif (offer.findtext('vendor') or '').strip().casefold() in ('власне виробництво', 'собственное производство'):
        offer.remove(offer.find('vendor'))
    lines = description_lines(offer.findtext('description') or '')
    for ua in (True, False):
        product_type = kind[0 if ua else 1]
        title = localized(source, ua)
        if product_type and not re.search(r'(?<!\w)' + re.escape(product_type.lower()) + r'(?!\w)', title.lower()):
            title = f'{product_type} {title}'
        extras = [localized(value, ua) for names, value in fields.items()
                  if names[0] in ('Розмір', 'Колір', 'Матеріал')
                  and (names[0] != 'Розмір' or not offer.get('group_id'))
                  and value.casefold() not in title.casefold()]
        title = ukrainian_brand_title(title, brand, alias)
        search_title = title if len(title) <= 100 else title[:101].rsplit(' ', 1)[0] or title[:100]
        fact_phrases = [f'{product_type} {alias}' if product_type and alias else '']
        fact_phrases += extras
        fact_phrases += [localized(value, ua) for names, value in fields.items()
                         if names[0] in ('Сезон', 'Країна виробник')]
        title = exact_title(title, fact_phrases, ua=ua, has_photo=offer.find('picture') is not None,
                            preserve=brand_end(title, alias))
        keywords = [search_title, product_type, brand, alias]
        for search_brand in (brand, alias):
            if product_type and search_brand:
                keywords.extend((f'{product_type} {search_brand}', f'{search_brand} {product_type}'))
        size_or_color = [localized(value, ua) for names, value in fields.items() if names[0] in ('Колір', 'Матеріал')]
        if product_type and brand:
            keywords.extend(f'{product_type} {brand} {value}' for value in size_or_color)
        keywords = list(dict.fromkeys(value.casefold() for value in keywords if value and len(value) <= 100))
        details = []
        if brand:
            details.append(('Бренд', f'{brand} ({alias})' if alias and alias.casefold() != brand.casefold() else brand))
        for names, value in fields.items():
            details.append((names[0 if ua else 1], product_type if names[0] == 'Тип виробу' else localized(value, ua)))
        if category:
            details.append(('Категорія' if ua else 'Категория', localized(category, ua)))
        description = f'<p><strong>{escape(search_title)}</strong></p>'
        if product_type:
            heading = 'Про товар' if ua else 'О товаре'
            label = 'Тип виробу' if ua else 'Тип изделия'
            description += f'<h3>{heading}</h3><p>{label} — {escape(product_type)}.'
            if brand:
                description += f' {escape(brand)}' + (f' ({escape(alias)})' if alias else '') + '.'
            description += '</p>'
        if details:
            heading = 'Характеристики'
            description += f'<p><strong>{heading}</strong></p><ul>'
            description += ''.join(f'<li><strong>{escape(label)}</strong> — {escape(value)}</li>' for label, value in details)
            description += '</ul>'
        sizes = next((value for labels, value in fields.items() if labels[0] == 'Розмір'), None)
        if sizes:
            heading = 'Розмір і заміри' if ua else 'Размер и замеры'
            advice = ('Звірте доступний розмір із замірами в описі або уточніть заміри перед замовленням.'
                      if ua else 'Сверьте доступный размер с замерами в описании или уточните их перед заказом.')
            description += f'<h3>{heading}</h3><p>{escape(sizes)}. {advice}</p>'
        if lines:
            description += '<p><strong>' + ('Деталі від постачальника' if ua else 'Данные поставщика') + '</strong></p>'
            description += '<p>' + '<br>'.join(escape(localized(line, ua)) for line in lines) + '</p>'
        suffix = '_ua' if ua else ''
        set_field(offer, 'name' + suffix, title)
        set_field(offer, 'keywords' + suffix, ', '.join(keywords))
        set_field(offer, 'description' + suffix, description)
