/**
 * Chapter Navigation - Client-side navigation (vanilla JS)
 */

(function() {
    'use strict';

    // URL prefix of this copy of the site: empty on the live site,
    // "/pr-preview/pr-<N>" inside a PR preview (set by base.html).
    const BASE_PATH = window.ARENA_BASE_PATH || '';

    // Path segments after the prefix: [chapterId, sectionId, subsectionId]
    function pathParts() {
        let path = window.location.pathname;
        if (BASE_PATH && path.startsWith(BASE_PATH)) path = path.slice(BASE_PATH.length);
        return path.split('/').filter(p => p);
    }

    // Bare section URLs and unknown subsection IDs show the first subsection.
    function resolveSubsection(subsections, subsectionId) {
        return subsections.find(s => s.id === subsectionId) || subsections[0];
    }

    // Cache for loaded sections
    const sectionCache = new Map();

    // Current state
    let currentChapterId = null;
    let currentSectionId = null;
    let currentSubsectionId = null;
    let loadingSectionId = null; // the section clicked last, until it is shown: an older, slower request must not replace it
    let chapter = null;

    // DOM elements (set during init)
    let contentArea = null;
    let sectionList = null;
    let subsectionContainer = null;
    let subsectionList = null;
    let tocContainer = null;
    let tocList = null;
    let pager = null;
    let sidebar = null;
    let sidebarToggle = null;
    let resizeHandle = null;

    /**
     * Initialize the navigation system
     */
    function init() {
        // Get DOM elements
        contentArea = document.getElementById('content-area');
        sectionList = document.getElementById('section-list');
        subsectionContainer = document.querySelector('.sidebar-subsections');
        subsectionList = document.getElementById('subsection-list');
        tocContainer = document.getElementById('sidebar-toc');
        tocList = document.getElementById('toc-list');
        pager = document.getElementById('subsection-pager');

        if (!contentArea) {
            console.warn('Chapter navigation: content-area not found');
            return;
        }
        // Runs at the start, and when a section, a dropdown or a side bar changes the size of the text or of the room around it
        const plots = new ResizeObserver(() => requestAnimationFrame(fitPlots));
        plots.observe(contentArea);
        plots.observe(contentArea.parentElement);

        // Get initial state from data attributes
        const chapterDataEl = document.getElementById('chapter-data');
        if (chapterDataEl) {
            try {
                chapter = JSON.parse(chapterDataEl.textContent);
                currentChapterId = chapter.id;
                console.log(`[chapter-nav] Loaded chapter: ${chapter.id}, sections:`,
                    chapter.sections?.filter(s => !s.is_group).map(s => ({
                        id: s.id, path: s.path, python_path: s.python_path
                    }))
                );
            } catch (e) {
                console.error('Failed to parse chapter data:', e);
                return;
            }
        }

        // Get current section/subsection from URL
        const parts = pathParts();
        if (parts.length >= 2) {
            currentSectionId = parts[1];
        }
        if (parts.length >= 3) {
            currentSubsectionId = parts[2];
        }

        // Load initial subsections data if available
        const subsectionsDataEl = document.getElementById('subsections-data');
        if (subsectionsDataEl && currentSectionId) {
            try {
                const subsections = JSON.parse(subsectionsDataEl.textContent);
                sectionCache.set(currentSectionId, {
                    section: getCurrentSectionMeta(),
                    subsections: subsections,
                });
                currentSubsectionId = resolveSubsection(subsections, currentSubsectionId)?.id ?? null;
            } catch (e) {
                console.error('Failed to parse subsections data:', e);
            }
        }

        // Set up event listeners
        setupEventListeners();

        // Update UI to reflect current state
        updateActiveStates();

        // Initialize sidebar functionality
        initSidebar();

        // Start background preloading after a short delay
        setTimeout(preloadOtherSections, 1000);

        // Handle browser back/forward
        window.addEventListener('popstate', handlePopState);
    }

    /**
     * Show saved plots whole: their width is fixed, and often larger than the text's. A plot takes the free space next
     * to the text first, and then shrinks. To 70% at most, because smaller can't be read, so the rest scrolls. Not with
     * CSS zoom: Safari before 26.4 doesn't zoom the page inside a frame.
     */
    function fitPlots() {
        const inside = element => {
            const box = element.getBoundingClientRect(), css = getComputedStyle(element);
            return { left: box.left + parseFloat(css.borderLeftWidth) + parseFloat(css.paddingLeft), right: box.right - parseFloat(css.borderRightWidth) - parseFloat(css.paddingRight) };
        };
        const page = inside(contentArea.parentElement), plots = [...contentArea.querySelectorAll('embed[src$=".html"][width], iframe[src$=".html"][width]')];
        const styles = plots.map(plot => {
            const text = inside(plot.parentElement), textWidth = text.right - text.left, full = Number(plot.getAttribute('width'));
            if (textWidth <= 0) return {};  // in a closed dropdown
            const room = plot.closest('li, blockquote, table') ? textWidth : page.right - page.left;
            const scale = Math.min(1, Math.max(0.7, room / full)), width = Math.min(full, room / scale), shown = width * scale;
            // If it's wider than the text, it sticks out as far on both sides, unless that would push it over an edge of the page
            const extra = Math.max(0, shown - textWidth), shift = extra && Math.max(page.left - text.left, Math.min(-extra / 2, page.right - text.right - extra));
            return {
                maxWidth: 'none', width: `${width}px`, transform: `scale(${scale})`, transformOrigin: '0 0', marginLeft: `${shift}px`,
                marginRight: `${shown - width - extra - shift}px`, marginBottom: `${(scale - 1) * plot.getAttribute('height')}px`,
            };
        });
        plots.forEach((plot, i) => Object.assign(plot.style, styles[i]));  // only now: a change before a measurement makes the browser lay out the page again
    }

    /**
     * Initialize sidebar resize and collapse functionality
     */
    function initSidebar() {
        sidebar = document.getElementById('chapter-sidebar');
        sidebarToggle = document.getElementById('sidebar-toggle');
        resizeHandle = document.getElementById('sidebar-resize-handle');

        if (!sidebar) return;

        // Load saved sidebar width from localStorage
        const savedWidth = localStorage.getItem('sidebarWidth');
        if (savedWidth) {
            sidebar.style.width = savedWidth + 'px';
        }

        // Load collapsed state. `resizing` turns the width transition off, so
        // a page that loads collapsed does not visibly slide shut.
        const isCollapsed = localStorage.getItem('sidebarCollapsed') === 'true';
        if (isCollapsed) {
            sidebar.classList.add('collapsed', 'resizing');
            if (sidebarToggle) sidebarToggle.classList.add('collapsed');
            requestAnimationFrame(() => requestAnimationFrame(() => sidebar.classList.remove('resizing')));
        }

        // Toggle button click - only expands (button is only visible when collapsed)
        if (sidebarToggle) {
            sidebarToggle.addEventListener('click', expandSidebar);
        }

        // Collapse button in the sidebar's header
        const collapseBtn = document.getElementById('sidebar-collapse-btn');
        if (collapseBtn) {
            collapseBtn.addEventListener('click', collapseSidebar);
        }

        // Resize handle drag
        if (resizeHandle) {
            setupResizeHandle();
        }
    }

    /**
     * Expand sidebar (called when toggle button is clicked while collapsed)
     */
    function expandSidebar() {
        if (!sidebar || !sidebarToggle) return;

        // Only expand if currently collapsed
        if (!sidebar.classList.contains('collapsed')) return;

        sidebar.classList.remove('collapsed');
        sidebarToggle.classList.remove('collapsed');
        localStorage.setItem('sidebarCollapsed', 'false');

        // Restore width when expanding
        const savedWidth = localStorage.getItem('sidebarWidth');
        if (savedWidth) {
            sidebar.style.width = savedWidth + 'px';
        } else {
            sidebar.style.width = ''; // Default width
        }
    }

    /**
     * Collapse sidebar (called when dragged small enough, or by its collapse button)
     */
    function collapseSidebar() {
        if (!sidebar || !sidebarToggle) return;

        sidebar.classList.add('collapsed');
        sidebarToggle.classList.add('collapsed');
        localStorage.setItem('sidebarCollapsed', 'true');
    }

    /**
     * Set up resize handle drag functionality
     */
    function setupResizeHandle() {
        let isResizing = false;
        let startX = 0;
        let startWidth = 0;
        const COLLAPSE_THRESHOLD = 100; // Collapse when dragged below this width

        resizeHandle.addEventListener('mousedown', function(e) {
            isResizing = true;
            startX = e.clientX;
            startWidth = sidebar.offsetWidth;
            sidebar.classList.add('resizing');
            resizeHandle.classList.add('active');
            document.body.style.cursor = 'col-resize';
            document.body.style.userSelect = 'none';
            e.preventDefault();
        });

        document.addEventListener('mousemove', function(e) {
            if (!isResizing) return;

            const diff = e.clientX - startX;
            let newWidth = startWidth + diff;

            // Collapse immediately when dragged below threshold
            if (newWidth < COLLAPSE_THRESHOLD) {
                isResizing = false;
                sidebar.classList.remove('resizing');
                resizeHandle.classList.remove('active');
                document.body.style.cursor = '';
                document.body.style.userSelect = '';
                collapseSidebar();
                return;
            }

            // Clamp to max
            newWidth = Math.min(450, newWidth);

            sidebar.style.width = newWidth + 'px';
        });

        document.addEventListener('mouseup', function(e) {
            if (!isResizing) return;

            isResizing = false;
            sidebar.classList.remove('resizing');
            resizeHandle.classList.remove('active');
            document.body.style.cursor = '';
            document.body.style.userSelect = '';

            // Save width to localStorage
            const finalWidth = sidebar.offsetWidth;
            localStorage.setItem('sidebarWidth', finalWidth);
        });
    }

    /**
     * Get current section metadata from chapter
     */
    function getCurrentSectionMeta() {
        if (!chapter || !currentSectionId) return null;
        return chapter.sections.find(s => s.id === currentSectionId);
    }

    /**
     * Set up click handlers for navigation links
     */
    // Clicks that should open the link in a new tab/window (ctrl/cmd/shift-click,
    // middle button) are left to the browser instead of navigating in place.
    function isModifiedClick(event) {
        return event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0;
    }

    function setupEventListeners() {
        // Section links in sidebar
        if (sectionList) {
            sectionList.addEventListener('click', function(event) {
                const link = event.target.closest('.section-link');
                if (!link) return;
                if (isModifiedClick(event)) return;

                event.preventDefault();
                const sectionId = link.dataset.sectionId;
                if (sectionId) {
                    navigateToSection(sectionId);
                }
            });
        }

        // Subsection links
        if (subsectionContainer) {
            subsectionContainer.addEventListener('click', function(event) {
                const link = event.target.closest('.subsection-link');
                if (!link) return;
                if (isModifiedClick(event)) return;

                event.preventDefault();
                const subsectionId = link.dataset.subsectionId;
                if (subsectionId) {
                    navigateToSubsection(subsectionId);
                }
            });
        }

        // Prev/next pager beneath the content
        if (pager) {
            pager.addEventListener('click', function(event) {
                const link = event.target.closest('.pager-link');
                if (!link) return;

                // Let modified clicks (new tab, etc.) behave normally
                if (isModifiedClick(event)) return;

                event.preventDefault();
                const subsectionId = link.dataset.subsectionId;
                if (subsectionId) {
                    navigateToSubsection(subsectionId);
                    // The pressed link is rebuilt: go on from the new text, not from the foot of the page
                    contentArea.focus({ preventScroll: true });
                }
            });
        }

        // TOC links - scroll to anchor
        if (tocContainer) {
            tocContainer.addEventListener('click', function(event) {
                const link = event.target.closest('.toc-link');
                if (!link) return;

                event.preventDefault();
                const href = link.getAttribute('href');
                const targetId = href ? href.slice(1) : null;
                if (targetId) {
                    const target = document.getElementById(targetId);
                    if (target) {
                        target.scrollIntoView({ behavior: 'smooth', block: 'start' });
                        history.replaceState(null, '', `#${targetId}`);
                    }
                }
            });
        }

        // Handle clicks on section cards in chapter overview
        if (contentArea) {
            contentArea.addEventListener('click', function(event) {
                const card = event.target.closest('[data-section-link]');
                if (!card) return;
                if (isModifiedClick(event)) return;

                event.preventDefault();
                const sectionId = card.dataset.sectionId;
                if (sectionId) {
                    navigateToSection(sectionId);
                }
            });

            // In-page links (#heading) whose heading is in another subsection
            // of this section: the page only holds one subsection, so switch
            // to the one containing the heading, then scroll to it.
            contentArea.addEventListener('click', function(event) {
                const link = event.target.closest('a[href^="#"]');
                if (!link || isModifiedClick(event)) return;
                const targetId = decodeURIComponent(link.getAttribute('href').slice(1));
                if (!targetId || document.getElementById(targetId)) return;
                const data = currentSectionId ? sectionCache.get(currentSectionId) : null;
                const marker = `id="${targetId}"`;
                const owner = data && data.subsections.find(s => s.html.includes(marker));
                if (!owner || owner.id === currentSubsectionId) return;
                event.preventDefault();
                navigateToSubsection(owner.id, targetId);
            });
        }
    }

    /**
     * Navigate to a different section
     */
    async function navigateToSection(sectionId) {
        loadingSectionId = sectionId;

        // Show loading state
        showLoading();

        try {
            // Get section data (from cache or fetch)
            const data = await getSectionData(sectionId);
            if (loadingSectionId !== sectionId) return;
            const subsection = data.subsections[0];

            // Update current state
            currentSectionId = sectionId;
            currentSubsectionId = subsection?.id ?? null;

            // Update URL
            const newUrl = `${BASE_PATH}/${currentChapterId}/${currentSectionId}/${currentSubsectionId ? currentSubsectionId + '/' : ''}`;
            if (newUrl !== window.location.pathname) history.pushState(null, '', newUrl);

            // Render content
            renderSection(data, subsection);
            updateActiveStates();

            window.scrollTo({ top: 0, behavior: 'instant' });
            loadingSectionId = null;

        } catch (error) {
            if (loadingSectionId !== sectionId) return;
            console.error('Failed to load section:', error);
            showError('Failed to load section. Please try again.');
        }
    }

    /**
     * Navigate to a different subsection within current section
     */
    function navigateToSubsection(subsectionId, anchorId) {
        if (!currentSectionId) return;

        const data = sectionCache.get(currentSectionId);
        if (!data) return;

        const subsection = data.subsections.find(s => s.id === subsectionId);
        if (!subsection) return;

        loadingSectionId = null;
        currentSubsectionId = subsectionId;

        // Update URL
        const newUrl = `${BASE_PATH}/${currentChapterId}/${currentSectionId}/${subsectionId}/` +
            (anchorId ? `#${encodeURIComponent(anchorId)}` : '');
        history.pushState(null, '', newUrl);

        // Render subsection content
        renderSubsection(subsection);
        updateActiveStates();

        if (anchorId) {
            // renderSubsection swaps the content in after a 100ms fade
            setTimeout(() => {
                const target = document.getElementById(anchorId);
                if (target) target.scrollIntoView({ block: 'start' });
            }, 150);
            return;
        }

        // Scroll to top
        window.scrollTo({ top: 0, behavior: 'instant' });
    }

    /**
     * Get section data from cache or fetch from API
     */
    async function getSectionData(sectionId) {
        // Check cache first
        if (sectionCache.has(sectionId)) {
            return sectionCache.get(sectionId);
        }

        // Fetch from API
        const apiUrl = `${BASE_PATH}/api/${currentChapterId}/${sectionId}/`;
        console.log(`[chapter-nav] Fetching section: ${apiUrl}`);
        const response = await fetch(apiUrl);
        if (!response.ok) {
            console.error(`[chapter-nav] API error for ${apiUrl}: HTTP ${response.status}`);
            throw new Error(`HTTP ${response.status}`);
        }

        const data = await response.json();
        const firstHtml = data.subsections?.[0]?.html || '';
        const isUnavailable = firstHtml.includes('not yet available');
        if (isUnavailable) {
            const debugMatch = firstHtml.match(/<!-- DEBUG: tried URL: (.+?) -->/);
            const triedUrl = debugMatch ? debugMatch[1] : 'unknown';
            console.error(`[chapter-nav] Section '${sectionId}' NOT FOUND. Server tried: ${triedUrl}`);
        } else {
            console.log(`[chapter-nav] Section '${sectionId}' loaded OK (${data.subsections?.length} subsections)`);
        }

        // Cache the result
        sectionCache.set(sectionId, data);

        return data;
    }

    /**
     * Preload other sections in the background
     */
    async function preloadOtherSections() {
        if (!chapter || !chapter.sections) return;

        for (const section of chapter.sections) {
            if (section.id === currentSectionId) continue;
            if (sectionCache.has(section.id)) continue;

            try {
                await new Promise(resolve => setTimeout(resolve, 500));
                await getSectionData(section.id);
            } catch (e) {
                console.debug('Preload failed for:', section.id);
            }
        }
    }

    /**
     * Render a section
     */
    function renderSection(data, subsection) {
        // Update right sidebar context selection
        if (window.rightSidebarSelectSection) {
            window.rightSidebarSelectSection(currentSectionId);
        }

        // Update subsection list
        renderSubsectionList(data.subsections);

        if (subsection) {
            renderSubsection(subsection);
        } else {
            contentArea.innerHTML = '<p>No content available.</p>';
            updateTitle(null);
        }
    }

    /**
     * Escape HTML to prevent XSS
     */
    function escapeHtml(text) {
        const div = document.createElement('div');
        div.textContent = text;
        return div.innerHTML;
    }

    /**
     * Render the subsection list
     */
    function renderSubsectionList(subsections) {
        if (!subsectionList) return;

        // Hide if only one or no subsections
        if (!subsections || subsections.length <= 1) {
            if (subsectionContainer) subsectionContainer.style.display = 'none';
            subsectionList.innerHTML = '';
            return;
        }

        if (subsectionContainer) subsectionContainer.style.display = 'block';

        // Build HTML for subsection list
        subsectionList.innerHTML = subsections.map(sub => `
            <li>
                <a href="${BASE_PATH}/${currentChapterId}/${currentSectionId}/${sub.id}/"
                   class="subsection-link ${sub.id === currentSubsectionId ? 'active' : ''}${sub.changed ? ' preview-changed' : ''}"
                   ${sub.changed ? 'title="Changed in this pull request"' : ''}
                   data-subsection-id="${sub.id}">
                    <span class="subsection-title">${escapeHtml(sub.title)}</span>
                </a>
            </li>
        `).join('');
    }

    /**
     * Render a subsection's content
     */
    function renderSubsection(subsection) {
        if (!contentArea) return;

        // Fade out, update, fade in
        contentArea.style.opacity = '0';
        contentArea.style.transition = 'opacity 100ms';

        setTimeout(() => {
            contentArea.innerHTML = `<article class="markdown-content">${subsection.html}</article>`;

            // Re-render LaTeX after content is loaded
            if (window.renderMath) {
                window.renderMath(contentArea);
            }

            // Add copy buttons to code blocks
            if (window.addCodeCopyButtons) {
                window.addCodeCopyButtons(contentArea);
            }

            contentArea.style.opacity = '1';
            contentArea.style.transition = 'opacity 150ms';

            // Lets the PR-preview diff view (diff.js) follow client-side navigation
            document.dispatchEvent(new CustomEvent('arena:content-rendered'));
        }, 100);

        // Update TOC
        renderToc(subsection.headers);

        // Update breadcrumb
        updateBreadcrumb(subsection);
        updateTitle(subsection);
    }

    /**
     * Update the tab title (mirrors the title block in chapter.html)
     */
    function updateTitle(subsection) {
        const section = getCurrentSectionMeta();
        if (!section) return;
        const lesson = section.number ? `${section.number} ${section.title}` : section.title;
        document.title = subsection && subsection.id !== 'intro'
            ? `${subsection.title} - ${lesson} - ARENA`
            : `${lesson} - ARENA`;
    }

    /**
     * Update the breadcrumb to show the current section and subsection
     * (mirrors the server-rendered breadcrumb in chapter.html)
     */
    function updateBreadcrumb(subsection) {
        const breadcrumbList = document.querySelector('.breadcrumb-list');
        if (!breadcrumbList) return;

        // Keep the "Content" and chapter items, rebuild the rest
        const items = breadcrumbList.querySelectorAll('.breadcrumb-item');
        for (let i = 2; i < items.length; i++) {
            items[i].remove();
        }

        const section = getCurrentSectionMeta();
        if (section) {
            const li = document.createElement('li');
            li.className = 'breadcrumb-item';
            const a = document.createElement('a');
            a.href = `${BASE_PATH}/${currentChapterId}/${currentSectionId}/`;
            a.className = 'breadcrumb-link';
            a.textContent = section.number ? `${section.number} ${section.title}` : section.title;
            li.appendChild(a);
            breadcrumbList.appendChild(li);
        }

        if (subsection && subsection.id !== 'intro') {
            const li = document.createElement('li');
            li.className = 'breadcrumb-item breadcrumb-current';
            const span = document.createElement('span');
            span.textContent = subsection.title;
            li.appendChild(span);
            breadcrumbList.appendChild(li);
        }
    }

    /**
     * Render table of contents
     */
    function renderToc(headers) {
        if (!tocList) return;

        // Hide if no headers
        if (!headers || headers.length === 0) {
            if (tocContainer) tocContainer.style.display = 'none';
            tocList.innerHTML = '';
            return;
        }

        if (tocContainer) tocContainer.style.display = 'block';

        // Build HTML for TOC
        tocList.innerHTML = headers.map(h => `
            <li class="toc-item toc-level-${h.level}">
                <a href="#${h.id}" class="toc-link">${escapeHtml(h.title)}</a>
            </li>
        `).join('');

        // Headings can contain $...$ maths; the full-page render covers the
        // server-rendered TOC, so render this one too.
        if (window.renderMath) {
            window.renderMath(tocList);
        }
    }

    /**
     * Update active states in navigation
     */
    function updateActiveStates() {
        // Update section list
        if (sectionList) {
            sectionList.querySelectorAll('.section-link').forEach(link => {
                link.classList.toggle('active', link.dataset.sectionId === currentSectionId);
            });
        }

        // Update subsection list
        if (subsectionList) {
            subsectionList.querySelectorAll('.subsection-link').forEach(link => {
                link.classList.toggle('active', link.dataset.subsectionId === currentSubsectionId);
            });
        }

        // Update the prev/next pager beneath the content
        renderPager();
    }

    /**
     * Build one prev/next pager link
     */
    function pagerLink(subsection, direction) {
        const isNext = direction === 'next';
        const points = isNext ? '9 18 15 12 9 6' : '15 18 9 12 15 6';
        const icon = `<svg class="pager-arrow" xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="${points}"></polyline></svg>`;
        const text = `
                <span class="pager-text">
                    <span class="pager-label">${isNext ? 'Next' : 'Previous'}</span>
                    <span class="pager-title">${escapeHtml(subsection.title)}</span>
                </span>`;

        return `
            <a href="${BASE_PATH}/${currentChapterId}/${currentSectionId}/${subsection.id}/"
               class="pager-link pager-${direction}"
               rel="${isNext ? 'next' : 'prev'}"
               data-subsection-id="${subsection.id}">
                ${isNext ? text + icon : icon + text}
            </a>
        `;
    }

    /**
     * Render the prev/next pager below the content.
     * Moves between subsections of the current section only - the "Previous"
     * button is absent on the first subsection, "Next" on the last.
     */
    function renderPager() {
        if (!pager) return;

        const hide = () => {
            pager.hidden = true;
            pager.innerHTML = '';
        };

        const data = currentSectionId ? sectionCache.get(currentSectionId) : null;
        const subsections = data && data.subsections;
        if (!subsections || subsections.length <= 1) return hide();

        const index = subsections.findIndex(s => s.id === currentSubsectionId);
        if (index === -1) return hide();

        const prev = index > 0 ? subsections[index - 1] : null;
        const next = index < subsections.length - 1 ? subsections[index + 1] : null;
        if (!prev && !next) return hide();

        // Spacer keeps a lone "Next" pushed to the right-hand side
        pager.innerHTML =
            (prev ? pagerLink(prev, 'prev') : '<span class="pager-spacer"></span>') +
            (next ? pagerLink(next, 'next') : '');
        pager.hidden = false;
    }

    /**
     * Handle browser back/forward navigation
     */
    function handlePopState() {
        const [chapterId, sectionId, subsectionId] = pathParts();
        // The chapter overview is server-rendered and has no cached section.
        if (chapterId !== currentChapterId || (!sectionId && currentSectionId)) {
            window.location.reload();
            return;
        }
        if (!sectionId) return;

        const data = sectionCache.get(sectionId);
        if (!data) {
            window.location.reload();
            return;
        }

        const subsection = resolveSubsection(data.subsections, subsectionId);
        const resolvedId = subsection?.id ?? null;
        const sectionChanged = sectionId !== currentSectionId || loadingSectionId !== null;
        if (!sectionChanged && resolvedId === currentSubsectionId) return;

        loadingSectionId = null;
        currentSectionId = sectionId;
        currentSubsectionId = resolvedId;
        if (sectionChanged) {
            renderSection(data, subsection);
        } else if (subsection) {
            renderSubsection(subsection);
        }
        updateActiveStates();
    }

    /**
     * Show loading indicator
     */
    function showLoading() {
        if (!contentArea) return;
        
        // Hide the pager too, so it doesn't linger pointing at the old section
        if (pager) {
            pager.hidden = true;
            pager.innerHTML = '';
        }
        
        contentArea.innerHTML = `
            <div class="loading-indicator">
                <div class="loading-spinner"></div>
                <p>Loading...</p>
            </div>
        `;
    }

    /**
     * Show error message
     */
    function showError(message) {
        if (!contentArea) return;
        contentArea.innerHTML = `
            <div class="error-message">
                <p>${message}</p>
            </div>
        `;
    }

    // Initialize when DOM is ready
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
