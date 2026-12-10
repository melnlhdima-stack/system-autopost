# Telegram → OLX

Use a dedicated Telegram bot created with @BotFather. Configure the following on
the AutoPost web service, using secret environment values for the token, webhook
secret and contact details.

| Variable | Value |
| --- | --- |
| TELEGRAM_OLX_BOT_TOKEN | Dedicated bot token |
| TELEGRAM_OLX_WEBHOOK_SECRET | Random secret made of letters, digits, underscores and hyphens |
| TELEGRAM_OLX_USER_ID | Authorized Telegram numeric user ID |
| TELEGRAM_OLX_ACCOUNT_ID | Connected AutoPost OLX account ID |
| TELEGRAM_OLX_CITY_ID | OLX city ID |
| TELEGRAM_OLX_CONTACT_NAME | Listing contact name |
| TELEGRAM_OLX_PHONE | Listing contact phone |
| TELEGRAM_OLX_CATEGORY_ID | Optional default leaf category ID |
| TELEGRAM_OLX_ATTRIBUTES | Optional JSON array of OLX attributes for that category |
| TELEGRAM_OLX_MARKUP_UAH | Optional fixed markup for procurement prices |
| TELEGRAM_OLX_SUPPLIER_ID | Optional supplier whose OLX pricing rules apply to procurement prices |
| TELEGRAM_OLX_AUTO_PUBLISH | Set to 1 after testing to accept complete listings without /publish |

Register the Telegram Bot API `setWebhook` with URL ending in
`/integrations/telegram/olx`, the same `secret_token`, and
`allowed_updates=["message"]`. Keep the token out of chat and source control.
Enable the existing OLX connection and publication worker. This bot hands jobs
to that worker, so a queued job is not confirmation from OLX.

Send one photo with a caption. Use `/publish` on the first line for the initial
test. Use `Ціна:` for the final price or `Закупівля:` for cost plus configured
markup. Confirm current stock with `Наявність: так`. Extra photos can be supplied
on individual `Фото:` lines using public HTTPS links. When identifying a product
from a screenshot, add `Скриншот: так` and supply at least one clean photo link.
The bot returns a status command for the queued job.

## Four private groups

Add the dedicated bot to four private groups. Configure distinct numeric IDs:
`TELEGRAM_OLX_CHAT_ID`, `TELEGRAM_OLX2_CHAT_ID`, `TELEGRAM_PROM_CHAT_ID`,
`TELEGRAM_ROZETKA_CHAT_ID`. For this dedicated bot, configure group privacy
so it receives product posts from the authorized owner.

Each group post uses `Націнка: 400 грн`, `Закупівля: 800 грн` and
`Наявність: так`. An unambiguous supplier screenshot can provide the cost.
Stock is always one. Sizes are independent of stock and remain product facts.
Keep `/publish` for testing. Auto-publishing switches are
`TELEGRAM_OLX_AUTO_PUBLISH`, `TELEGRAM_OLX2_AUTO_PUBLISH` and
`TELEGRAM_PROM_AUTO_PUBLISH`.

- OLX and OLX2 add the stated markup directly to cost. The second group uses
  `TELEGRAM_OLX2_ACCOUNT_ID` and `TELEGRAM_OLX2_CATEGORY_ID`, plus optional
  `TELEGRAM_OLX2_CITY_ID`, `TELEGRAM_OLX2_CONTACT_NAME` and
  `TELEGRAM_OLX2_PHONE`. Its account must differ from the first.
- Prom requires exactly 11 active stores with configured API tokens. The
  scheduler prepares a card for each store and submits through the existing
  Prom API import endpoint. Set `TELEGRAM_PROM_CATEGORY_ID` or provide a
  category ID in the post. The price is (cost + desired net profit) / 0.81,
  rounded up to kopecks.
- ROZETKA prices use (cost + desired net profit) / 0.79, rounded up to kopecks.
  Direct creation of product cards for moderation requires a verified ROZETKA
  product API contract. The Telegram route reports the price and does not add
  the product to the XML feed.

## OLX locations and clothing parameters

Both OLX groups default to Kyiv. Configure `TELEGRAM_OLX_KYIV_CITY_ID`
and `TELEGRAM_OLX_KHARKIV_CITY_ID` using verified OLX IDs.
Use `Місто: Харків` in the caption for a listing based in Kharkiv.
Optionally configure `TELEGRAM_OLX_KYIV_DISTRICT_ID` and
`TELEGRAM_OLX_KHARKIV_DISTRICT_ID` for the seller's actual districts.
A caption may specify `Район: <OLX district ID>` for the selected city.
