"""Build Prom listing content from the facts supplied with each combined offer."""
import re
from functools import lru_cache
from html import escape, unescape
from xml.etree.ElementTree import SubElement

from marketplace_pricing import BRAND_IN_TITLE, PRICING_BRANDS, pricing_brand, pricing_label
from prom_export import BRAND_UKRAINIAN, ukrainian_brand_title
from prom_listing_descriptions import expanded_description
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


@lru_cache(maxsize=128)
def description_lines(description):
    lines = (pricing_label(line) for line in re.split(r'<br\s*/?>|</p>|\n', unescape(description), flags=re.I))
    cleaned = (re.sub(r'<[^>]+>', '', line).strip() for line in lines)
    return tuple(line for line in cleaned if line)


SEARCH_LABELS = {
    'Колір': ('колір', 'цвет'),
    'Розмір': ('розмір', 'размер'),
    'Матеріал': ('матеріал', 'материал'),
    'Сезон': ('сезон', 'сезон'),
    'Модель': ('модель', 'модель'),
    'Стать': ('', ''),
    'Фасон': ('фасон', 'фасон'),
    'Застібка': ('застібка', 'застёжка'),
    'Наповнювач': ('наповнювач', 'наполнитель'),
    'Підкладка': ('підкладка', 'подкладка'),
    'Країна виробник': ('виробництво', 'производство'),
}

# Add search intent only after the most specific product facts and keep the product
# name attached to each query. These are queries, not claims about the store.
SEARCH_INTENTS = {
    True: ('купити {}', '{} ціна', 'замовити {}', '{} фото', '{} характеристики',
           '{} опис', '{} каталог', '{} інтернет-магазин', '{} в україні',
           '{} на пром', '{} prom.ua', 'де купити {}', 'скільки коштує {}',
           'де замовити {}', '{} ціна в україні', '{} купити онлайн',
           '{} замовити онлайн', '{} фото та опис', '{} опис і характеристики',
           '{} ціна на пром', '{} в інтернет-магазині', '{} ціна онлайн',
           '{} замовити в україні', '{} купити на пром', '{} фото в каталозі',
           '{} переглянути фото', '{} вартість', '{} знайти онлайн',
           '{} ціна та характеристики', '{} ціна та фото', '{} пошук товару',
           '{} у каталозі prom.ua', '{} купити в україні', '{} знайти на пром'),
    False: ('купить {}', '{} цена', 'заказать {}', '{} фото', '{} характеристики',
            '{} описание', '{} каталог', '{} интернет-магазин', '{} в украине',
            '{} на пром', '{} prom.ua', 'где купить {}', 'сколько стоит {}',
            'где заказать {}', '{} цена в украине', '{} купить онлайн',
            '{} заказать онлайн', '{} фото и описание', '{} описание и характеристики',
            '{} цена на пром', '{} в интернет-магазине', '{} цена онлайн',
            '{} заказать в украине', '{} купить на пром', '{} фото в каталоге',
            '{} посмотреть фото', '{} стоимость', '{} найти онлайн',
            '{} цена и характеристики', '{} цена и фото', '{} поиск товара',
            '{} в каталоге prom.ua', '{} купить в украине', '{} найти на пром'),
}


ALTERNATE_INTENTS = {
    True: ('{} для замовлення', 'фото моделі {}', 'характеристики моделі {}',
           'модель {} ціна', '{} параметри та опис', 'порівняти {}', 'підбір {}',
           '{} в інтернет-магазині', 'вартість моделі {}', 'опис та фото {}',
           'замовити модель {}', 'знайти модель {}', 'дивитися {}', 'ціна на {}'),
    False: ('{} для заказа', 'фото модели {}', 'характеристики модели {}',
            'модель {} цена', '{} параметры и описание', 'сравнить {}', 'подбор {}',
            '{} в интернет-магазине', 'стоимость модели {}', 'описание и фото {}',
            'заказать модель {}', 'найти модель {}', 'посмотреть {}', 'цена на {}'),
}


def search_phrases(search_title, product_type, brand, alias, fields, ua, *, grouped=False, has_photo=True,
                   alternate=False, sku=''):
    queries = {}

    def add(*words):
        phrase = ' '.join(' '.join(word for word in words if word).replace(',', ' ').casefold().split())
        if phrase and len(phrase) <= 100:
            queries.setdefault(phrase, None)

    brands = tuple(dict.fromkeys(value for value in (brand, alias) if value))
    if sku:
        add(product_type or brand or search_title, sku)
        add('артикул', sku, brand)
    add(search_title)
    for value in brands:
        add(product_type, value)
    facts = []
    for (label, _), value in fields.items():
        if label == 'Капюшон' and value.casefold() in ('є', 'да', 'так'):
            facts.append(('з капюшоном' if ua else 'с капюшоном', ''))
        if label not in SEARCH_LABELS or (grouped and label == 'Розмір'):
            continue
        if len(value) <= 30:
            facts.append((localized(value, ua), SEARCH_LABELS[label][0 if ua else 1]))
    core = []
    for value in brands if product_type and brands else ('',):
        phrase = ' '.join(part for part in (product_type, value) if part) or search_title
        core.append(phrase)
        if product_type and value:
            add(value, product_type)
        for fact, label in facts:
            add(phrase, label, fact)
            if label:
                add(phrase, fact)
        for first, second in zip(facts, facts[1:]):
            add(phrase, first[1], first[0], second[1], second[0])
    # Fall back to precisely identified name/model or brand rather than unrelated attributes.
    bases = tuple(dict.fromkeys((*core, search_title, *(brands if not product_type else ()))))
    templates = ALTERNATE_INTENTS[ua] + SEARCH_INTENTS[ua] if alternate else SEARCH_INTENTS[ua]
    for template in templates:
        if not has_photo and 'фото' in template:
            continue
        for base in bases:
            limit = 100 - len(template) + 2
            short = base if len(base) <= limit else base[:limit + 1].rsplit(' ', 1)[0]
            if short and len(short) <= limit:
                add(template.format(short))
            if len(queries) >= 35:
                return ', '.join(tuple(queries)[:35])
    return ', '.join(tuple(queries)[:35])


def enrich_offer(offer, category, category_parent, *, seller_style=False, alternate=False, storefront=False):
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
        if storefront:
            title = ', '.join((title, *extras[:2]))
        if alternate and category:
            label = localized(category, ua)
            if label.casefold() not in title.casefold():
                title = f'{title} — {label}'
        if seller_style:
            if brand:
                brand_label = ukrainian_brand_title(brand, brand, alias)
                brand_pattern = rf'(?<!\w){re.escape(brand)}(?!\w)'
                if brand_label != brand:
                    brand_pattern = rf'{re.escape(brand_label)}|{brand_pattern}'
                remainder = re.sub(brand_pattern, '', title, count=1, flags=re.I).strip(' ,–—')
                title = ' '.join(filter(None, (brand_label, remainder)))
            else:
                category_label = localized(category, ua)
                if category_label and category_label.casefold() not in title.casefold():
                    title = f'{category_label} — {title}'
                elif product_type and title.casefold().startswith(product_type.casefold() + ' '):
                    title = f'{title[len(product_type):].strip()} — {product_type}'
        search_title = title if len(title) <= 100 else title[:101].rsplit(' ', 1)[0] or title[:100]
        fact_phrases = [f'{product_type} {alias}' if product_type and alias else '']
        fact_phrases += extras
        fact_phrases += [localized(value, ua) for names, value in fields.items()
                         if names[0] in ('Сезон', 'Країна виробник')]
        if seller_style:
            fact_phrases.reverse()
        if storefront:
            title = title[:130].rsplit(' ', 1)[0].rstrip(' ,–—') if len(title) > 130 else title
        else:
            title = exact_title(title, fact_phrases, ua=ua, has_photo=offer.find('picture') is not None,
                                preserve=brand_end(title, alias), alternate=alternate)
        keywords = search_phrases(search_title, product_type, brand, alias, fields, ua,
                                  grouped=bool(offer.get('group_id')), has_photo=offer.find('picture') is not None,
                                  alternate=alternate or storefront,
                                  sku=pricing_label(offer.findtext('vendorCode')) if storefront else '')
        details = []
        if brand:
            details.append(('Бренд', f'{brand} ({alias})' if alias and alias.casefold() != brand.casefold() else brand))
        for names, value in fields.items():
            details.append((names[0 if ua else 1], product_type if names[0] == 'Тип виробу' else localized(value, ua)))
        if category:
            details.append(('Категорія' if ua else 'Категория', localized(category, ua)))
        description = f'<p><strong>{escape(search_title)}</strong></p>'
        if product_type and not (seller_style or storefront):
            heading = 'Про товар' if ua else 'О товаре'
            label = 'Тип виробу' if ua else 'Тип изделия'
            description += f'<h3>{heading}</h3><p>{label} — {escape(product_type)}.'
            if brand:
                description += f' {escape(brand)}' + (f' ({escape(alias)})' if alias else '') + '.'
            description += '</p>'
        if alternate:
            heading = 'Що варто знати про товар' if ua else 'Что стоит знать о товаре'
            description += f'<h3>{heading}</h3>'
            details.reverse()
        if details:
            if storefront:
                heading = 'Параметри товару' if ua else 'Параметры товара'
            else:
                heading = ('Параметри моделі' if ua else 'Параметры модели') if seller_style else 'Характеристики'
            description += f'<p><strong>{heading}</strong></p><ul>'
            description += ''.join(f'<li><strong>{escape(label)}</strong> — {escape(value)}</li>' for label, value in details)
            description += '</ul>'
        sizes = next((value for labels, value in fields.items() if labels[0] == 'Розмір'), None)
        if sizes:
            heading = 'Розмір і заміри' if ua else 'Размер и замеры'
            advice = ('Звірте доступний розмір із замірами в описі або уточніть заміри перед замовленням.'
                      if ua else 'Сверьте доступный размер с замерами в описании или уточните их перед заказом.')
            description += f'<h3>{heading}</h3><p>{escape(sizes)}. {advice}</p>'
        if storefront:
            if sku := pricing_label(offer.findtext('vendorCode')):
                description += f'<p>Артикул — {escape(sku)}</p>'
            budget = 9500 - len(re.sub(r'<[^>]*>', '', description))
            for line in lines:
                value = localized(line, ua)
                if len(value) + 1 > budget:
                    break
                description += f'<p>{escape(value)}</p>'
                budget -= len(value) + 1
        else:
            description = expanded_description(description, (localized(line, ua) for line in lines),
                                               ua=ua, supplier_first=seller_style, alternate=alternate)
        suffix = '_ua' if ua else ''
        set_field(offer, 'name' + suffix, title)
        set_field(offer, 'keywords' + suffix, keywords)
        set_field(offer, 'description' + suffix, description)
