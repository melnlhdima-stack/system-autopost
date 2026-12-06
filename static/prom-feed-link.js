for (const container of document.querySelectorAll('[data-prom-feed-link]')) {
    const input = container.querySelector('input');
    const status = container.querySelector('[role="status"]');

    container.querySelector('button').addEventListener('click', async () => {
        try {
            await navigator.clipboard.writeText(input.value);
            status.textContent = 'Посилання скопійовано.';
        } catch {
            input.focus();
            input.select();
            status.textContent = 'Посилання виділено. Скопіюй його.';
        }
    });
}
