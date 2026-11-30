# Автоматизація перевірок і розгортання

Workflow **System AutoPost** запускає тести на GitHub Actions із тимчасовою PostgreSQL. OpenAI замінено тестовою відповіддю. Тести й перевірка розгорнутої версії не споживають AI-кредити.

## Одноразовий доступ

1. Створіть окремі сервіси Render і проєкти Supabase для staging і production. Для staging підготуйте базову схему V1.7, тестовий запис або порожні таблиці. Workflow перевіряє колонки каталогу. На staging він застосовує 001 і 002. Для production він перевіряє, що supplier_id уже допускає NULL, і застосовує лише 002. Обидва сервіси мають використовувати репозиторій System AutoPost. Прив’яжіть staging до `feature/v1.8-ai-screenshot-import`, а production до `main`. Вимкніть Auto-Deploy для керованих сервісів, щоб деплой ішов тільки через цей workflow.
2. У **GitHub → Settings → Environments** створіть `staging` та `production`. Увімкніть **Required reviewers** для обох середовищ. У **Deployment branches and tags → Selected branches and tags** задайте `main` для production та `refs/pull/2/merge` для staging. Подія pull_request використовує цей службовий ref, а workflow додатково перевіряє репозиторій і гілку PR. Якщо захист середовища недоступний, залиште його секрети порожніми.
3. На рівні репозиторію створіть змінні `PRODUCTION_RENDER_SERVICE_ID` і `PRODUCTION_SUPABASE_PROJECT_REF`. Вони потрібні, щоб staging відхиляв відомі production-цілі.
4. Для кожного GitHub Environment додайте:

   | Назва | Тип | Значення |
   |---|---|---|
   | `RENDER_SERVICE_ID` | Variable | Ідентифікатор відповідного сервісу Render, починається з `srv-`. |
   | `SUPABASE_PROJECT_REF` | Variable | Ідентифікатор відповідного проєкту Supabase. |
   | `RENDER_API_KEY` | Secret | Ключ із читанням Services і читанням та запуском Deploys в потрібному workspace. |
   | `MIGRATION_DATABASE_URL` | Secret | PostgreSQL URI з **Supabase → Connect → Session pooler** або прямого з’єднання. Роль міграцій повинна мати право створити схему й керувати об’єктами `autopost_ai`. |
   | `SMOKE_USERNAME`, `SMOKE_PASSWORD` | Secrets | Чинні облікові дані HTTP Basic Auth відповідного Render-сервісу. |

   Ідентифікатори можна зберігати як GitHub Variables або як Secrets під тими самими іменами. Для доступу staging до production-ідентифікаторів задайте їх на рівні репозиторію. Порожні значення зупиняють workflow перед будь-якою міграцією.

   У Render залиште його власні DB та адмін-секрети. Роль застосунку має мати доступ до `autopost_ai`, як описано в [інструкції V1.8](ai-import.md). OpenAI та Storage секрети залишаються лише в Render і не потрібні для автоматизованих перевірок.

## Запуск і діагностика

- **Staging.** Додайте мітку `deploy-staging` до PR №2. Workflow працює лише для поточної гілки цього PR у цьому репозиторії. Перевірте SHA і погодьте job середовища `staging`. За потреби повторного запуску зніміть і додайте мітку знову.
- **Production.** Після погодженого злиття запустіть **Actions → System AutoPost → Run workflow** з гілки `main`, вказавши повний SHA. Після тестів погодьте job `production`. Звичайний push або PR виконує лише перевірки коду.
- Деплой чекає, доки Render повідомить про активний погоджений коміт, і перевіряє `/health`, `/api/database`, каталог через `/api/status` а також `/ai-import/usage` і HTML-форми `/ai-import` через GET. Робочі товари не створюються. Ідентифікатор деплою та етап відмови доступні в GitHub Actions. Логи не містять тіл відповідей провайдерів.
- Якщо збій на етапі міграції, перевірте права PostgreSQL і відповідність базової схеми. Якщо на етапі Render, звірте дозвіл ключа й подію в Render за ID деплою. Якщо на етапі перевірки, звірте адмін-доступ, роль БД і маршрут обліку. Виправте причину та повторіть погоджений запуск. Повернення попереднього деплою Render можна погодити окремо. Видаляти схему AI для повернення V1.7 не потрібно.

### Якщо GitHub Actions не підключається до Supabase

1. У **Supabase staging → Connect** виберіть **Session pooler** і скопіюйте URI. Shared Session pooler використовує IPv4 та порт `5432`. Прямий endpoint може бути IPv6-only. Transaction pooler на порту `6543` цей workflow відхиляє.
2. Залиште хост, назву БД і повне ім’я користувача з шаблону. Ім’я користувача pooler містить суфікс staging project ref. Замініть лише пароль. Символи на кшталт `@`, `#`, `/`, `%` у паролі закодуйте як компонент URI.
3. Додайте `?sslmode=require` або `&sslmode=require`, якщо URI вже має параметри. Режими `verify-ca` та `verify-full` зберігаються, якщо CA доступний процесу GitHub Actions. TLS не вимикається.
4. Збережіть URI лише в **GitHub → Settings → Environments → staging → Environment secrets → MIGRATION_DATABASE_URL**. Production не редагуйте. Запустіть новий staging run та погодьте середовище.
5. Лог покаже тільки тип маршруту, порт, режим TLS і безпечну категорію помилки. При відмові автентифікації звірте роль і пароль. При мережевій відмові звірте Network Restrictions та дозволений шлях із runner. SQLSTATE стосується помилки SQL після підключення, якщо PostgreSQL його повертає.

Якщо діагностика повідомляє про невідповідність project ref, порівняйте **локально в налаштуваннях** суфікс після останньої крапки в імені користувача Session pooler із `SUPABASE_PROJECT_REF` середовища `staging`. Обидва мають бути одним і тим самим 20-символьним ref зі staging-проєкту. Якщо в GitHub задано і Variable, і Secret з однаковим іменем, workflow бере непорожню Variable першою. Не вставляйте URI чи пароль у лог, PR або чат.
