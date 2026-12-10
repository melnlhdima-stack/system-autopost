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
