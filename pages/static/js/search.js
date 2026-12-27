/**
 * The search dialog: opened by the Search button, Ctrl/Cmd+K or "/". Results come from pages/search.py.
 */

(function() {
    'use strict';

    /** Open the dropdown that the address points to, such as a guide on the setup page. */
    function openTarget() {
        const target = document.getElementById(location.hash.slice(1));
        if (target?.tagName !== 'DETAILS' || target.open) return;
        target.open = true;
        target.scrollIntoView();
    }
    window.addEventListener('hashchange', openTarget);
    openTarget();

    const dialog = document.getElementById('search-dialog');
    if (!dialog) return;  // in a PR preview
    const input = document.getElementById('search-input');
    const status = document.getElementById('search-status');
    const list = document.getElementById('search-results');
    let timer = null;
    let shown = '';  // the query whose results are in the list
    let request = null;  // AbortController of the current request

    function open() {
        if (!dialog.open) dialog.showModal();
        input.select();
        search();  // closing aborts the last one
    }

    /** Matching words come between \x02 and \x03. Added as text, never as HTML. */
    function addMarked(element, text) {
        text.split(/(\x02[^\x03]*\x03?)/).forEach(piece => {
            if (piece[0] !== '\x02') return element.append(piece);
            const mark = document.createElement('mark');
            mark.textContent = piece.replace(/[\x02\x03]/g, '');
            element.append(mark);
        });
    }

    function addItem({ url, title, place, snippet }) {
        const item = document.createElement('li'), link = document.createElement('a');
        link.href = url;
        [['title', title], ['place', place], ['snippet', snippet]].forEach(([name, text]) => {
            if (!text) return;
            const line = document.createElement('span');
            line.className = `search-result-${name}`;
            if (/\$.+\$/.test(text) && name === 'title' && window.renderMathInElement) {  // KaTeX can't render the marks
                line.textContent = text.replace(/[\x02\x03]/g, '');
                window.renderMathInElement(line, { delimiters: [{ left: '$', right: '$', display: false }], throwOnError: false });
            } else {
                addMarked(line, text);
            }
            link.append(line);
        });
        item.append(link);
        list.append(item);
    }

    /** Empty the list. If a result had the focus, move it to the input, or it would be lost. */
    function clear(query) {
        if (list.contains(document.activeElement)) input.focus();
        list.replaceChildren();
        shown = query;
    }

    /** With no query: the parts of the current day, or the chapters. */
    function showStart() {
        const parts = [...document.querySelectorAll('#subsection-list a')];
        const links = parts.length ? parts : [...document.querySelectorAll('.nav-dropdown-item')];
        clear('');
        status.textContent = parts.length ? 'In this section' : 'Chapters';
        links.forEach(link => addItem({ url: link.href, title: link.textContent.trim() }));
    }

    async function search() {
        clearTimeout(timer);
        request?.abort();
        const query = input.value.trim();
        if (!query) return showStart();
        const current = request = new AbortController();
        status.textContent = 'Searching…';
        try {
            const response = await fetch(`/api/search/?q=${encodeURIComponent(query)}`, { signal: current.signal });
            if (response.status === 503) {  // the index is being built
                clear('');
                status.textContent = 'Search is starting up. It will be ready in a moment.';
                timer = setTimeout(search, 3000);
                return;
            }
            if (!response.ok) throw new Error(response.status);
            const { results, match, full } = await response.json();
            if (current.signal.aborted) return;
            clear(query);
            results.forEach(result => addItem({ ...result, title: result.title_marked, place: result.place || { day: 'Whole day', page: 'Page' }[result.kind] }));
            list.scrollTop = 0;
            status.textContent = !results.length ? `Nothing found for “${query}”. Try fewer or different words.`
                : match === 'similar' ? `Nothing found for “${query}”. Did you mean:`
                : match === 'some' ? 'No section has all of these words. Closest matches:'
                : full < results.length && full < 3 ? `${full} with all of these words, then partial matches:`
                : full > results.length ? `Top ${results.length} results`
                : results.length === 1 ? '1 result' : `${results.length} results`;
        } catch (error) {
            if (current.signal.aborted) return;
            clear('');
            status.textContent = 'Search isn’t available right now. Please try again in a minute.';
        }
    }

    document.getElementById('search-button').addEventListener('click', open);
    document.getElementById('search-close').addEventListener('click', () => dialog.close());
    dialog.addEventListener('click', event => {
        if (event.target === dialog) dialog.close();  // the backdrop
        const link = event.target.closest('a');
        if (link && !event.ctrlKey && !event.metaKey && !event.shiftKey) {  // it may lead to this same page
            dialog.close();
            setTimeout(openTarget);  // hashchange doesn't fire if the address is the same
        }
    });
    dialog.addEventListener('close', () => {
        if (dialog.open) return;  // already opened again
        clearTimeout(timer);
        request?.abort();
    });

    input.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(search, 120); });
    document.getElementById('search-form').addEventListener('submit', async event => {
        event.preventDefault();
        const query = input.value.trim();
        if (query && shown !== query) await search();  // Enter was faster than the results
        if (query && shown === query && input.value.trim() === query && dialog.open) list.querySelector('a')?.click();
    });

    // Up and Down move through the results
    dialog.addEventListener('keydown', event => {
        if ((event.key !== 'ArrowDown' && event.key !== 'ArrowUp') || event.isComposing) return;
        const stops = [input, ...list.querySelectorAll('a')];
        const next = stops[stops.indexOf(document.activeElement) + (event.key === 'ArrowDown' ? 1 : -1)];
        event.preventDefault();
        next?.focus();
    });

    document.addEventListener('keydown', event => {
        const typing = event.target.closest?.('input:not([type=checkbox], [type=radio]), textarea, select, [contenteditable]');
        const shortcut = event.key === '/' ? !event.ctrlKey && !event.metaKey && !event.altKey
            : event.key?.toLowerCase() === 'k' && (event.ctrlKey || event.metaKey) && !event.shiftKey && !event.altKey;
        if (!shortcut || (typing && typing !== input) || (typing === input && event.key === '/')) return;
        event.preventDefault();
        open();
    });
})();
