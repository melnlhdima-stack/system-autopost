(() => {
    const form = document.getElementById('telegram-post');
    const publish = document.getElementById('telegram-publish');
    const feedback = document.getElementById('telegram-feedback');
    const preview = document.getElementById('telegram-preview');
    const gallery = document.getElementById('telegram-photos');
    let source = '';
    let photos = [];

    function clearPhotos() {
        for (const image of gallery.children) URL.revokeObjectURL(image.src);
        gallery.replaceChildren();
        photos = [];
        source = '';
    }
    let caption = '';

    function invalidate() {
        caption = preview.textContent = '';
        publish.disabled = true;
    }

    form.addEventListener('input', event => {
        if (event.target.name === 'screenshots') {
            clearPhotos();
            form.elements.purchase_price.value = '';
        }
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
        data.set('source', source);
        return data;
    }

    document.getElementById('telegram-read').onclick = () => {
        if (!form.elements.screenshots.reportValidity()) return;
        invalidate();
        clearPhotos();
        const data = new FormData();
        data.set('csrf', form.elements.csrf.value);
        for (const file of form.elements.screenshots.files) data.append('screenshots', file);
        submit(form.dataset.sizes, data, result => {
            photos = result.photos.map(encoded => new Blob(
                [Uint8Array.from(atob(encoded), character => character.charCodeAt(0))],
                { type: 'image/jpeg' }
            ));
            photos.forEach((photo, index) => {
                const image = new Image();
                image.src = URL.createObjectURL(photo);
                image.alt = `Фото товару ${index + 1}`;
                gallery.append(image);
            });
            source = result.source;
            form.elements.sizes.value = result.sizes;
            form.elements.purchase_price.value = result.purchase_price || '';
            const missing = [];
            if (!result.sizes) missing.push('розміри');
            if (!result.purchase_price) missing.push('закупівельну ціну');
            feedback.textContent = missing.length
                ? `Фото розпізнано. Укажіть вручну: ${missing.join(' і ')}.`
                : 'Фото, розміри й закупівельну ціну розпізнано.';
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
        photos.forEach((photo, index) => data.append('photos', photo, `product-${index + 1}.jpg`));
        submit(form.dataset.post, data, result => {
            publish.disabled = true;
            feedback.textContent = result.message;
            feedback.className = 'status';
        });
    };
})();
