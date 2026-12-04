"""Convert a Prom supplier feed to the documented CSV import format."""
import csv
from io import StringIO
from xml.etree.ElementTree import fromstring

FIELDS = {
    'vendorCode': 'Код_товару',
    'name': 'Назва_позиції',
    'name_ua': 'Назва_позиції_укр',
    'description': 'Опис',
    'description_ua': 'Опис_укр',
    'keywords': 'Пошукові_запити',
    'keywords_ua': 'Пошукові_запити_укр',
    'price': 'Ціна',
    'currencyId': 'Валюта',
    'quantity_in_stock': 'Кількість',
    'vendor': 'Виробник',
    'categoryId': 'Ідентифікатор_групи',
    'portal_category_id': 'Ідентифікатор_підрозділу',
}
ATTRIBUTES = ['Назва_Характеристики', 'Одиниця_виміру_Характеристики', 'Значення_Характеристики']
EXTRA = ['Ідентифікатор_товару', 'Тип_товару', 'Наявність', 'Посилання_зображення', 'Особисті_нотатки']


def build(xml, supplier_name):
    offers = fromstring(xml).findall('./shop/offers/offer')
    attribute_count = max((len(offer.findall('param')) for offer in offers), default=0)
    output = StringIO(newline='')
    writer = csv.writer(output)
    writer.writerow([*FIELDS.values(), *EXTRA, *(ATTRIBUTES * attribute_count)])
    for offer in offers:
        data = [offer.findtext(tag, '') for tag in FIELDS]
        data.extend((offer.attrib['id'], 'r', '+' if offer.get('available') == 'true' else '-',
                     ', '.join(picture.text for picture in offer.findall('picture') if picture.text),
                     supplier_name))
        for param in offer.findall('param'):
            data.extend((param.get('name', ''), param.get('unit', ''), param.text or ''))
        writer.writerow(data)
    return output.getvalue().encode('utf-8-sig')
