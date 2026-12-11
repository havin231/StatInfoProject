/**
 * StatInfoPRO Shared Bilingual Side-by-Side Editor Helper (v0.9.13)
 * Powers Tabbed vs Side-by-Side layout (<992px forced Tabbed), Copy EN->KU / KU->EN,
 * Missing KU badge detection, and proportional synced scrolling between TinyMCE frames.
 */
(function () {
    function getFieldHtml(id) {
        if (window.tinymce && tinymce.get(id)) {
            return tinymce.get(id).getContent();
        }
        const el = document.getElementById(id);
        return el ? el.value : '';
    }

    function setFieldHtml(id, html) {
        if (window.tinymce && tinymce.get(id)) {
            tinymce.get(id).setContent(html || '');
        }
        const el = document.getElementById(id);
        if (el) {
            el.value = html || '';
        }
    }

    function stripHtml(html) {
        const tmp = document.createElement('div');
        tmp.innerHTML = html || '';
        return (tmp.textContent || tmp.innerText || '').trim();
    }

    window.copyBilingualFields = function (opts) {
        const dir = opts.direction || 'en2ku';
        const srcTitleEl = document.getElementById(dir === 'en2ku' ? opts.enTitleId : opts.kuTitleId);
        const dstTitleEl = document.getElementById(dir === 'en2ku' ? opts.kuTitleId : opts.enTitleId);
        const srcBodyId = dir === 'en2ku' ? opts.enBodyId : opts.kuBodyId;
        const dstBodyId = dir === 'en2ku' ? opts.kuBodyId : opts.enBodyId;

        const srcTitle = srcTitleEl ? srcTitleEl.value : '';
        const srcBody = getFieldHtml(srcBodyId);
        const dstTitle = dstTitleEl ? dstTitleEl.value.trim() : '';
        const dstBodyPlain = stripHtml(getFieldHtml(dstBodyId));

        if ((dstTitle || dstBodyPlain) && !confirm(opts.confirmMsg || 'Destination already has content. Overwrite it?')) {
            return false;
        }
        if (dstTitleEl) {
            dstTitleEl.value = srcTitle;
            dstTitleEl.dispatchEvent(new Event('input', { bubbles: true }));
        }
        setFieldHtml(dstBodyId, srcBody);
        if (opts.onUpdated) opts.onUpdated();
        return true;
    };

    window.initBilingualEditorController = function (cfg) {
        const storageKey = cfg.storageKey || 'statinfo_editor_layout';
        const tabNav = document.getElementById(cfg.tabNavId);
        const tabContent = document.getElementById(cfg.tabContentId);
        const btnTabbed = document.getElementById(cfg.btnTabbedId);
        const btnSide = document.getElementById(cfg.btnSideId);
        const syncWrap = document.getElementById(cfg.syncWrapId);
        const syncCheck = document.getElementById(cfg.syncCheckId);
        const badgeEl = document.getElementById(cfg.missingBadgeId);

        let userMode = localStorage.getItem(storageKey) || 'tabbed';

        function applyLayout() {
            const canSide = window.innerWidth >= 992;
            const isSide = canSide && userMode === 'side';
            if (tabContent) {
                tabContent.classList.toggle('side-by-side-grid', isSide);
            }
            if (tabNav) {
                tabNav.classList.toggle('d-lg-none', isSide);
            }
            if (btnTabbed && btnSide) {
                btnTabbed.className = isSide ? 'btn btn-outline-primary' : 'btn btn-primary';
                btnSide.className = isSide ? 'btn btn-primary' : 'btn btn-outline-primary';
            }
            if (syncWrap) {
                syncWrap.classList.toggle('d-none', !isSide);
            }
        }

        function refreshMissingBadge() {
            if (!badgeEl) return;
            const kt = document.getElementById(cfg.kuTitleId);
            const hasTitle = kt ? kt.value.trim().length > 0 : true;
            const hasBody = stripHtml(getFieldHtml(cfg.kuBodyId)).length > 0;
            badgeEl.classList.toggle('d-none', hasTitle && hasBody);
        }

        if (btnTabbed) {
            btnTabbed.addEventListener('click', function () {
                userMode = 'tabbed';
                localStorage.setItem(storageKey, userMode);
                applyLayout();
            });
        }
        if (btnSide) {
            btnSide.addEventListener('click', function () {
                userMode = 'side';
                localStorage.setItem(storageKey, userMode);
                applyLayout();
            });
        }
        window.addEventListener('resize', applyLayout);

        const ktEl = document.getElementById(cfg.kuTitleId);
        const kbEl = document.getElementById(cfg.kuBodyId);
        if (ktEl) ktEl.addEventListener('input', refreshMissingBadge);
        if (kbEl) kbEl.addEventListener('input', refreshMissingBadge);

        // Bind proportional scroll sync once TinyMCE editors finish initializing
        let syncingScroll = false;
        function bindTinySync() {
            if (!window.tinymce) return;
            const edEn = tinymce.get(cfg.enBodyId);
            const edKu = tinymce.get(cfg.kuBodyId);
            if (!edEn || !edKu) {
                setTimeout(bindTinySync, 350);
                return;
            }
            function attachPair(srcEd, dstEd) {
                const wSrc = srcEd.getWin();
                const dSrc = srcEd.getDoc();
                const wDst = dstEd.getWin();
                const dDst = dstEd.getDoc();
                if (!wSrc || !dSrc || !wDst || !dDst) return;
                wSrc.addEventListener('scroll', function () {
                    if (syncingScroll || !(syncCheck && syncCheck.checked) || userMode !== 'side' || window.innerWidth < 992) return;
                    const maxSrc = Math.max(1, dSrc.documentElement.scrollHeight - wSrc.innerHeight);
                    const ratio = wSrc.scrollY / maxSrc;
                    const maxDst = Math.max(1, dDst.documentElement.scrollHeight - wDst.innerHeight);
                    syncingScroll = true;
                    wDst.scrollTo(0, Math.round(ratio * maxDst));
                    setTimeout(() => { syncingScroll = false; }, 40);
                });
                srcEd.on('input change KeyUp', refreshMissingBadge);
            }
            attachPair(edEn, edKu);
            attachPair(edKu, edEn);
        }

        applyLayout();
        refreshMissingBadge();
        setTimeout(bindTinySync, 400);

        return { refreshMissingBadge: refreshMissingBadge, applyLayout: applyLayout };
    };
})();
