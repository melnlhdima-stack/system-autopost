(() => {
    const form = document.getElementById('telegram-post');
    const publish = document.getElementById('telegram-publish');
    const feedback = document.getElementById('telegram-feedback');
    const preview = document.getElementById('telegram-preview');
    let source = '';
    let caption = '';

    function invalidate() {
        caption = preview.textContent = '';
        publish.disabled = true;
    }

    form.addEventListener('input', event => {
        if (event.target.name === 'screenshots') source = '';
        invalidate();
    });

    async function submit(endpoint, data, apply) {
        form.inert = true;
        feedback.textContent = 'Обробляється…';
        feedback.className = '';
        try {
            const response = await fetch(endpoint, { method: 'POST', body: data });
            const result = await response.json().catch(() => ({}));
            if (!response.ok) throw new Error(result.error || 'Запит не завершився. Перевірте стан і повторіть.');
            feedback.textContent = '';
            apply(result);
        } catch (error) {
            feedback.textContent = error.message;
            feedback.className = 'error';
        } finally {
            form.inert = false;
        }
    }

    function fields() {
        const data = new FormData(form);
        data.delete('screenshots');
        data.delete('photos');
        data.set('source', source);
        return data;
    }

    document.getElementById('telegram-read').onclick = () => {
        if (!form.elements.screenshots.reportValidity()) return;
        invalidate();
        source = '';
        const data = new FormData();
        data.set('csrf', form.elements.csrf.value);
        for (const file of form.elements.screenshots.files) data.append('screenshots', file);
        submit(form.dataset.sizes, data, result => {
            source = result.source;
            form.elements.sizes.value = result.sizes;
            feedback.textContent = result.sizes ? 'Розміри розпізнано.' : 'Укажіть розміри вручну.';
        });
    };

    form.onsubmit = event => {
        event.preventDefault();
        invalidate();
        submit(form.dataset.post, fields(), result => {
            caption = preview.textContent = result.caption;
            publish.disabled = !source || publish.dataset.connected !== 'yes';
        });
    };

    publish.onclick = () => {
        if (!caption || !source) return;
        const data = fields();
        data.set('confirm', 'yes');
        data.set('expected_caption', caption);
        for (const file of form.elements.photos.files) data.append('photos', file);
        submit(form.dataset.post, data, result => {
            publish.disabled = true;
            feedback.textContent = result.message;
            feedback.className = 'status';
        });
    };
})();
