(() => {
    const form = document.getElementById('olx-batch');
    const list = document.getElementById('olx-items');
    const template = document.getElementById('olx-item-template');
    const feedback = document.getElementById('olx-batch-status');
    const analyzeButton = document.getElementById('olx-analyze-all');
    const stockButton = document.getElementById('olx-stock-all');
    const queueButton = document.getElementById('olx-queue-all');
    const categories = document.getElementById('olx-category-choices');
    const categoryName = document.getElementById('olx-category-name');
    const fields = ['source_title', 'brand', 'sku', 'category', 'model', 'color', 'sizes', 'season',
        'material', 'characteristics', 'supplier_name'];
    const items = [];
    const priceFormat = new Intl.NumberFormat('uk-UA', { style: 'currency', currency: 'UAH' });
    let busy = false;
    let categoryRequest = 0;

    function status(node, message, className = '') {
        node.textContent = message;
        node.className = className;
    }

    function pricePreview(item) {
        const cost = item.field('purchase_price');
        const markup = item.field('markup_uah');
        const amount = markup.value === '' ? form.elements.markup_uah : markup;
        const total = cost.valueAsNumber + amount.valueAsNumber;
        const display = item.node.querySelector('[data-price]');
        const supplier = form.elements.supplier_id.value;
        clearTimeout(item.priceTimer);
        const version = item.priceVersion = (item.priceVersion || 0) + 1;
        if (supplier && item.draft && cost.valueAsNumber > 0 && cost.validity.valid && amount.validity.valid) {
            display.textContent = 'Розрахунок ціни OLX…';
            const params = new URLSearchParams({
                supplier_id: supplier, purchase_price: cost.value, markup_uah: amount.value,
                category: item.draft.category || '', title: item.field('title').value,
                pricing_group: item.field('pricing_group').value,
            });
            item.priceTimer = setTimeout(async () => {
                try {
                    const quote = await fetchResult(form.dataset.price + '?' + params);
                    if (version === item.priceVersion) display.textContent = `Ціна OLX ${priceFormat.format(quote.price)}`;
                } catch (error) {
                    if (version === item.priceVersion) display.textContent = error.message;
                }
            }, 200);
            return;
        }
        display.textContent = total > 0 && total <= 99999999.99
            && cost.valueAsNumber > 0 && cost.validity.valid && amount.validity.valid
            ? `Ціна OLX ${priceFormat.format(total)}` : 'Укажіть закупівельну ціну та націнку';
    }

    function refresh() {
        analyzeButton.disabled = !items.some(item => !item.draft && !item.repeatFrom);
        stockButton.disabled = !items.some(item => item.draft && !item.saved);
        queueButton.disabled = !items.some(item => item.draft && !item.saved)
            || !form.elements.olx_account_id.options[1];
        items.forEach((item, index) => {
            const count = item.screenshots.length;
            item.node.querySelector('[data-item-heading]').textContent = `Товар ${index + 1} · ${count} файл(и)`;
            item.node.querySelector('[data-merge]').hidden = !index || item.draft || items[index - 1].draft;
            item.node.querySelector('[data-remove]').hidden = item.saved;
            item.node.querySelector('[data-retry]').hidden = !item.repeatFrom || Boolean(item.draft);
        });
    }

    async function fetchResult(url, options) {
        const response = await fetch(url, options);
        const result = await response.json().catch(() => ({}));
        if (!response.ok) {
            const error = new Error(result.error || 'Сервер не завершив запит. Спробуйте ще раз.');
            error.repeatFrom = result.repeat_from;
            throw error;
        }
        return result;
    }

    async function processBatch(batch, operation) {
        if (!batch.length || busy) return;
        busy = true;
        form.inert = list.inert = true;
        let next = 0;
        let done = 0;
        let succeeded = 0;
        try {
            const worker = async () => {
                while (next < batch.length) {
                    const item = batch[next++];
                    if (await operation(item)) succeeded++;
                    status(feedback, `Оброблено ${++done} із ${batch.length}. Успішно: ${succeeded}.`);
                }
            };
            await Promise.all(Array.from({ length: Math.min(3, batch.length) }, worker));
        } finally {
            busy = false;
            form.inert = list.inert = false;
            refresh();
        }
    }

    function renderScreenshots(item) {
        const grid = item.node.querySelector('[data-screenshots]');
        grid.replaceChildren(...item.screenshots.map(entry => {
            const img = document.createElement('img');
            img.alt = entry.file.name;
            img.loading = 'lazy';
            img.src = entry.url;
            return img;
        }));
    }

    function removeItem(item, keepFiles = false) {
        if (!keepFiles) item.screenshots.forEach(entry => URL.revokeObjectURL(entry.url));
        items.splice(items.indexOf(item), 1);
        item.node.remove();
        refresh();
    }

    function addItem(file) {
        const node = template.content.firstElementChild.cloneNode(true);
        const item = { node, screenshots: [{ file, url: URL.createObjectURL(file) }],
            field: name => node.querySelector(`[name="${name}"]`), status: node.querySelector('[data-status]') };
        node.querySelector('[data-remove]').onclick = () => removeItem(item);
        node.querySelector('[data-merge]').onclick = () => {
            const previous = items[items.indexOf(item) - 1];
            if (!previous || previous.screenshots.length + item.screenshots.length > Number(form.dataset.groupLimit)) {
                status(item.status, `Для одного товару доступно до ${form.dataset.groupLimit} скриншотів.`, 'error');
                return;
            }
            previous.screenshots.push(...item.screenshots);
            previous.repeatFrom = null;
            renderScreenshots(previous);
            removeItem(item, true);
        };
        node.querySelector('[data-retry]').onclick = () => processBatch([item], analyze);
        node.addEventListener('input', () => pricePreview(item));
        items.push(item);
        list.append(node);
        renderScreenshots(item);
    }

    document.getElementById('olx-files').addEventListener('change', event => {
        const files = [...event.target.files];
        const remaining = Number(form.dataset.batchLimit) - items.reduce((total, item) => total + item.screenshots.length, 0);
        if (files.length > remaining || files.some(file => !['image/jpeg', 'image/png', 'image/webp'].includes(file.type)
            || !file.size || file.size > 3 * 1024 * 1024)) {
            status(feedback, `Можна додати ще ${remaining} файлів JPEG, PNG або WebP до 3 МБ.`, 'error');
        } else {
            files.forEach(addItem);
            status(feedback, `Товарів у пакеті: ${items.length}.`);
        }
        event.target.value = '';
        refresh();
    });

    async function analyze(item) {
        status(item.status, 'Розпізнається…');
        const body = new FormData();
        body.set('csrf', form.elements.csrf.value);
        body.set('olx_batch', 'yes');
        if (form.elements.supplier_prices.checked) body.set('olx_supplier_prices', 'yes');
        item.screenshots.forEach(entry => body.append('screenshots', entry.file));
        if (item.repeatFrom) {
            body.set('repeat_from', item.repeatFrom);
            body.set('confirm_repeat', 'yes');
        }
        try {
            const result = await fetchResult(form.dataset.analyze, { method: 'POST', body });
            item.draft = result.draft;
            item.token = result.analysis_token;
            item.repeatFrom = null;
            for (const key of ['title', 'description']) item.field(key).value = item.draft[key] || '';
            item.field('purchase_price').value = (item.draft.purchase_price || '').replace(',', '.');
            item.field('available').checked = item.draft.available === 'yes';
            item.node.querySelector('[data-facts]').textContent = [item.draft.brand, item.draft.model, item.draft.color,
                item.draft.sizes, item.draft.material, item.draft.characteristics].filter(Boolean).join('\n');
            item.node.querySelector('[data-review]').hidden = false;
            pricePreview(item);
            status(item.status, result.cached ? 'Чернетку відновлено з кешу.' : 'Чернетка готова до перевірки.', 'status');
            return true;
        } catch (error) {
            item.repeatFrom = error.repeatFrom;
            status(item.status, error.message, 'error');
            return false;
        }
    }

    analyzeButton.onclick = () => processBatch(items.filter(item => !item.draft && !item.repeatFrom), analyze);
    stockButton.onclick = () => {
        items.filter(item => item.draft && !item.saved && item.draft.available !== 'no')
            .forEach(item => { item.field('available').checked = true; });
    };
    form.elements.supplier_id.addEventListener('change', () => items.forEach(pricePreview));
    form.elements.markup_uah.addEventListener('input', () => items.forEach(pricePreview));

    async function queue(item) {
        const body = new FormData(form);
        body.set('olx_batch', 'yes');
        body.set('analysis_token', item.token);
        fields.forEach(key => body.set(key, item.draft[key] || ''));
        for (const key of ['title', 'description', 'purchase_price', 'photo_urls']) body.set(key, item.field(key).value);
        for (const key of ['markup_uah', 'olx_category_id', 'olx_attributes', 'pricing_group']) {
            if (item.field(key).value.trim()) body.set(key, item.field(key).value.trim());
        }
        if (!item.field('available').checked || !item.field('purchase_price').validity.valid) {
            status(item.status, 'Перевірте наявність і закупівельну ціну.', 'error');
            return false;
        }
        body.set('available', 'yes');
        const photos = [...item.field('photos').files];
        if (!photos.length && !item.field('photo_urls').value.trim() && form.elements.screenshots_are_photos.checked) {
            photos.push(...item.screenshots.map(entry => entry.file));
        }
        if (photos.length > Number(form.dataset.photoLimit)) {
            status(item.status, `Дозволено до ${form.dataset.photoLimit} чистих фото.`, 'error');
            return false;
        }
        photos.forEach(photo => body.append('photos', photo));
        status(item.status, 'Зберігається…');
        try {
            const result = await fetchResult(form.dataset.save, { method: 'POST', body });
            item.saved = true;
            item.node.querySelector('[data-review]').disabled = true;
            const note = result.duplicate ? `Вже створено. ID ${result.publication_id}.` : `Додано до черги. ID ${result.publication_id}.`;
            status(item.status, note, 'status');
            return true;
        } catch (error) {
            status(item.status, error.message, 'error');
            return false;
        }
    }

    form.addEventListener('submit', event => {
        event.preventDefault();
        processBatch(items.filter(item => item.draft && !item.saved && item.field('selected').checked), queue);
    });

    async function browse(categoryId = '') {
        const accountId = form.elements.olx_account_id.value;
        if (!accountId) {
            status(categoryName, 'Спочатку оберіть OLX-акаунт.');
            return;
        }
        const id = ++categoryRequest;
        const url = new URL(form.dataset.categories, window.location.origin);
        url.searchParams.set('account_id', accountId);
        if (categoryId) url.searchParams.set('category_id', categoryId);
        status(categoryName, 'Завантажуються категорії…');
        categories.replaceChildren();
        try {
            const result = await fetchResult(url);
            if (id !== categoryRequest) return;
            if (result.selected) form.elements.olx_category_id.value = result.selected;
            status(categoryName, result.name || (result.entries.length ? 'Оберіть категорію' : 'Підкатегорій немає.'));
            for (const entry of result.entries) {
                const button = document.createElement('button');
                button.type = 'button';
                button.className = 'secondary';
                button.textContent = entry.name;
                button.onclick = () => browse(entry.id);
                categories.append(button);
            }
        } catch (error) {
            if (id === categoryRequest) status(categoryName, error.message, 'error');
        }
    }
    document.getElementById('olx-category-root').onclick = () => browse();
    form.elements.olx_account_id.addEventListener('change', () => {
        categoryRequest++;
        categories.replaceChildren();
        form.elements.olx_category_id.value = '';
        status(categoryName, '');
    });
})();
