/* ============================================
   custom-script.js — Chiyuki WebUI Enhancements
   ============================================ */

(function() {
    'use strict';

    /* ==========================================
       Part 1: 自定义 Modal 对话框系统
       ========================================== */

    let modalOverlay = null;

    /* ---- theme bridge ------------------------------------------------------
       app.js owns the theme and exposes window.chiyukiTheme. Mirror the
       resolved theme onto the custom modal so this file's CSS can react to it,
       e.g. `.modal-overlay[data-theme="light"] { ... }`. */
    function currentResolvedTheme() {
        if (window.chiyukiTheme && typeof window.chiyukiTheme.resolved === 'function') {
            return window.chiyukiTheme.resolved();
        }
        return document.documentElement.getAttribute('data-theme') || 'dark';
    }

    function syncModalTheme() {
        if (modalOverlay) {
            modalOverlay.setAttribute('data-theme', currentResolvedTheme());
        }
    }

    window.addEventListener('chiyuki:themechange', function() {
        syncModalTheme();
    });

    function getOrCreateModal() {
        if (modalOverlay) return modalOverlay;

        modalOverlay = document.createElement('div');
        modalOverlay.className = 'modal-overlay';
        modalOverlay.setAttribute('data-theme', currentResolvedTheme());
        modalOverlay.innerHTML = `
            <div class="modal-dialog">
                <div class="modal-header">
                    <h3 class="modal-title"></h3>
                </div>
                <div class="modal-body"></div>
                <div class="modal-footer"></div>
            </div>
        `;
        document.body.appendChild(modalOverlay);
        return modalOverlay;
    }

    /**
     * 显示自定义确认对话框，返回 Promise<boolean>
     *
     * @param {string} title       标题
     * @param {string} message     提示内容
     * @param {string} confirmText 确认按钮文字
     * @param {string} cancelText  取消按钮文字
     * @param {boolean} danger     确认按钮是否用危险色
     * @returns {Promise<boolean>} 用户点确认返回 true，取消/Esc/点击遮罩返回 false
     */
    window.showConfirm = function(title, message, confirmText, cancelText, danger) {
        confirmText = confirmText || 'Confirm';
        cancelText = cancelText || 'Cancel';
        if (danger === undefined) danger = true;

        return new Promise(function(resolve) {
            var overlay = getOrCreateModal();
            overlay.querySelector('.modal-title').textContent = title;
            overlay.querySelector('.modal-body').textContent = message;

            var footer = overlay.querySelector('.modal-footer');
            footer.innerHTML =
                '<button class="modal-btn modal-btn-cancel">' + cancelText + '</button>' +
                '<button class="modal-btn ' +
                    (danger ? 'modal-btn-confirm' : 'modal-btn-primary') +
                '">' + confirmText + '</button>';

            var confirmBtn = footer.querySelector(
                danger ? '.modal-btn-confirm' : '.modal-btn-primary'
            );
            var cancelBtn = footer.querySelector('.modal-btn-cancel');

            function closeModal(result) {
                overlay.classList.remove('active');
                document.removeEventListener('keydown', onEsc);
                // 清理事件，防止多次调用
                confirmBtn.onclick = null;
                cancelBtn.onclick = null;
                overlay.onclick = null;
                resolve(result);
            }

            function onEsc(e) {
                if (e.key === 'Escape') closeModal(false);
            }

            confirmBtn.onclick = function() { closeModal(true); };
            cancelBtn.onclick = function() { closeModal(false); };

            // 点击遮罩层关闭
            overlay.addEventListener('click', function(e) {
                if (e.target === overlay) closeModal(false);
            });

            document.addEventListener('keydown', onEsc);

            overlay.classList.add('active');
        });
    };

    // Pre-create modal DOM
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', getOrCreateModal);
    } else {
        getOrCreateModal();
    }

})();
