(() => {
    const analysisForm = document.getElementById('screenshot-form');
    const draftForm = document.getElementById('ai-draft');
    const analyzeButton = document.getElementById('analyze-button');
    const repeatButton = document.getElementById('repeat-analysis');
    const usageStatus = document.getElementById('ai-usage');
    const saveButton = document.getElementById('save-draft');
    const analysisStatus = document.getElementById('analysis-status');
    const photoStatus = document.getElementById('photo-status');
    const saveStatus = document.getElementById('save-status');
    const dropZone = document.getElementById('screenshot-drop');
    const screenshots = [];
    const photos = [];
    let analyzing = false;
    let saving = false;
    let repeatFrom = null;

    function allowRepeat(attempt) {
        repeatFrom = attempt || null;
        repeatButton.hidden = !repeatFrom;
    }

    async function refreshUsage() {
        try {
            const response = await fetch(usageStatus.dataset.url, { credentials: 'same-origin' });
            if (!response.ok) throw new Error();
            const usage = await response.json();
            const cost = Number(usage.estimated_usd).toLocaleString('uk-UA', { maximumFractionDigits: 8 });
            const unknown = usage.without_estimate ? ` Без оцінки: ${usage.without_estimate}.` : '';
            usageStatus.textContent = `Сьогодні (UTC): ${usage.attempts} із ${usage.limit} викликів. Оцінка: ${cost} USD.${unknown}`;
        } catch {
            usageStatus.textContent = 'Облік AI тимчасово недоступний.';
        }
    }

    refreshUsage();

    function status(element, message, kind = '') {
        element.textContent = message;
        element.className = kind;
    }

    function previewButtons(item, onClick) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'secondary';
        button.textContent = item.label;
        button.disabled = item.disabled;
        button.addEventListener('click', onClick);
        return button;
    }

    function render(files, elementId, reorder) {
        const box = document.getElementById(elementId);
        box.replaceChildren();
        files.forEach((entry, index) => {
            const card = document.createElement('div');
            const img = document.createElement('img');
            img.src = entry.url;
            img.alt = (reorder ? 'Фото ' : 'Скриншот ') + (index + 1);
            card.append(img);
            const actions = document.createElement('div');
            actions.className = 'form-actions preview-actions';
            if (reorder) {
                for (const [step, label] of [[-1, 'Раніше'], [1, 'Пізніше']]) {
                    const target = index + step;
                    actions.append(previewButtons({
                        label, disabled: saving || target < 0 || target >= files.length,
                    }, () => {
                        [files[index], files[target]] = [files[target], files[index]];
                        render(files, elementId, reorder);
                    }));
                }
            }
            actions.append(previewButtons({ label: 'Прибрати', disabled: reorder ? saving : analyzing }, () => {
                URL.revokeObjectURL(entry.url);
                files.splice(index, 1);
                if (!reorder) allowRepeat(null);
                render(files, elementId, reorder);
            }));
            card.append(actions);
            box.append(card);
        });
        analyzeButton.disabled = !screenshots.length || analyzing || saving;
        repeatButton.disabled = analyzeButton.disabled;
    }

    function addFiles(uploads, files, limit, elementId, message, reorder) {
        if (analyzing || saving) return;
        const valid = Array.from(uploads).filter(file => file.size > 0 && file.size <= 3 * 1024 * 1024 &&
            (!file.type || ['image/jpeg', 'image/png', 'image/webp'].includes(file.type)));
        if (valid.length !== uploads.length || files.length + valid.length > limit) {
            status(message, `Доступно до ${limit} зображень JPEG, PNG або WebP по 3 МБ.`, 'error');
            return;
        }
        if (!reorder) allowRepeat(null);
        files.push(...valid.map(file => ({ file, url: URL.createObjectURL(file) })));
        status(message, '');
        render(files, elementId, reorder);
    }

    function appendScreenshots(files) {
        addFiles(files, screenshots, 4, 'screenshot-previews', analysisStatus, false);
    }

    document.getElementById('screenshots').addEventListener('change', event => {
        appendScreenshots(event.target.files);
        event.target.value = '';
    });
    document.getElementById('product-files').addEventListener('change', event => {
        addFiles(event.target.files, photos, 6, 'photo-previews', photoStatus, true);
        event.target.value = '';
    });
    dropZone.addEventListener('dragover', event => {
        event.preventDefault();
        dropZone.classList.add('dragging');
    });
    dropZone.addEventListener('dragleave', () => dropZone.classList.remove('dragging'));
    dropZone.addEventListener('drop', event => {
        event.preventDefault();
        dropZone.classList.remove('dragging');
        appendScreenshots(event.dataTransfer.files);
    });
    document.addEventListener('paste', event => {
        const files = Array.from(event.clipboardData?.files || []).filter(file => file.type.startsWith('image/'));
        if (!files.length) return;
        event.preventDefault();
        appendScreenshots(files);
    });

    async function send(form, payload) {
        const response = await fetch(form.action, {
            method: 'POST', body: payload, credentials: 'same-origin',
        });
        const result = response.headers.get('content-type')?.includes('application/json') ? await response.json() : {};
        if (!response.ok) {
            if (response.status === 401 || response.status === 403) {
                throw new Error('Сеанс завершився або доступ відхилено. Оновіть сторінку після збереження потрібних даних.');
            }
            const error = new Error(result.error || 'Сервер не завершив запит. Спробуйте ще раз.');
            error.repeatFrom = result.repeat_from;
            throw error;
        }
        return result;
    }

    function openDraft() {
        draftForm.hidden = false;
        document.getElementById('draft-heading').focus();
    }

    document.getElementById('manual-button').addEventListener('click', () => {
        if (!analyzing && !saving) openDraft();
    });

    analysisForm.addEventListener('submit', async event => {
        event.preventDefault();
        if (analyzing || saving || !screenshots.length) return;
        const force = event.submitter === repeatButton;
        if (force && (!repeatFrom || !window.confirm(
            'Новий запит може бути платним і замінить розпізнані поля. Підтвердити?'
        ))) return;
        if (!force && !draftForm.hidden && !window.confirm('Застосування результату замінить розпізнані поля. Продовжити?')) return;
        const predecessor = repeatFrom;
        allowRepeat(null);
        analyzing = true;
        saveButton.disabled = true;
        draftForm.querySelectorAll('input, select, textarea').forEach(field => { field.disabled = true; });
        render(screenshots, 'screenshot-previews', false);
        status(analysisStatus, 'Аналізуємо скриншоти…');
        const data = new FormData(analysisForm);
        screenshots.forEach(entry => data.append('screenshots', entry.file));
        if (force) {
            data.append('repeat_from', predecessor);
            data.append('confirm_repeat', 'yes');
        }
        try {
            const result = await send(analysisForm, data);
            for (const [name, value] of Object.entries(result.draft)) {
                const field = draftForm.elements.namedItem(name);
                if (field) field.value = name === 'purchase_price' ? value.replace(',', '.') : value;
            }
            const supplier = draftForm.elements.namedItem('supplier_id');
            const text = result.draft.supplier_name.trim().toLocaleLowerCase('uk');
            const matches = Array.from(supplier.options).filter(option => option.dataset.name?.trim().toLocaleLowerCase('uk') === text);
            supplier.value = text && matches.length === 1 ? matches[0].value : '';
            draftForm.elements.namedItem('confirm').checked = false;
            allowRepeat(result.repeat_from);
            status(analysisStatus, result.cached ? 'Завантажено попередній результат. Нового AI-виклику не було.'
                : 'Аналіз завершено. Перевірте чернетку.', 'status');
            openDraft();
        } catch (error) {
            allowRepeat(error.repeatFrom);
            status(analysisStatus, error.message || 'Не вдалося виконати аналіз.', 'error');
        } finally {
            analyzing = false;
            refreshUsage();
            saveButton.disabled = false;
            draftForm.querySelectorAll('input, select, textarea').forEach(field => { field.disabled = false; });
            render(screenshots, 'screenshot-previews', false);
        }
    });

    draftForm.addEventListener('submit', async event => {
        event.preventDefault();
        if (analyzing || saving) return;
        const data = new FormData(draftForm);
        photos.forEach(entry => data.append('photos', entry.file));
        saving = true;
        saveButton.disabled = true;
        render(photos, 'photo-previews', true);
        status(saveStatus, 'Завантажуємо фотографії та зберігаємо товар…');
        try {
            const result = await send(draftForm, data);
            if (!/^\/products\/[0-9]+$/.test(result.url)) throw new Error('Не вдалося відкрити збережений товар.');
            window.location.assign(result.url);
        } catch (error) {
            status(saveStatus, error.message || 'Не вдалося зберегти товар.', 'error');
            saving = false;
            saveButton.disabled = false;
            render(photos, 'photo-previews', true);
        }
    });
})();
