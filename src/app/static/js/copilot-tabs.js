(function () {
    'use strict';

    var root = document.querySelector('[data-copilot-tabs]');
    if (!root) {
        return;
    }
    var tabs = Array.prototype.slice.call(root.querySelectorAll('[role="tab"][data-copilot-tab]'));
    var panels = Array.prototype.slice.call(root.querySelectorAll('[role="tabpanel"]'));
    if (!tabs.length || !panels.length) {
        return;
    }

    var HASH_TO_KEY = {
        '#notice': 'notice',
        '#price': 'price',
        '#strategy': 'strategy',
        '#attachments': 'attachments'
    };
    var KEY_TO_HASH = {
        notice: '#notice',
        price: '#price',
        strategy: '#strategy',
        attachments: '#attachments'
    };

    function keyFromHash(hash) {
        return HASH_TO_KEY[hash] || null;
    }

    function select(key, updateHash) {
        var matched = false;
        tabs.forEach(function (tab) {
            var selected = tab.getAttribute('data-copilot-tab') === key;
            tab.setAttribute('aria-selected', selected ? 'true' : 'false');
            tab.setAttribute('tabindex', selected ? '0' : '-1');
            if (selected) {
                matched = true;
            }
        });
        if (!matched) {
            return false;
        }
        panels.forEach(function (panel) {
            panel.hidden = panel.id !== 'panel-' + key;
        });
        if (updateHash && window.history && window.history.replaceState) {
            window.history.replaceState(null, '', KEY_TO_HASH[key]);
        }
        return true;
    }

    function initialKey() {
        var key = keyFromHash(window.location.hash);
        if (key) {
            return key;
        }
        for (var index = 0; index < tabs.length; index += 1) {
            if (tabs[index].getAttribute('aria-selected') === 'true') {
                return tabs[index].getAttribute('data-copilot-tab');
            }
        }
        return 'notice';
    }

    // 첫 렌더에서는 서버가 모두 보여 준 패널을 선택된 탭만 남기고 숨긴다.
    select(initialKey(), false);

    tabs.forEach(function (tab, index) {
        tab.addEventListener('click', function () {
            if (select(tab.getAttribute('data-copilot-tab'), true)) {
                tab.focus();
            }
        });
        tab.addEventListener('keydown', function (event) {
            var next = null;
            if (event.key === 'ArrowRight') {
                next = (index + 1) % tabs.length;
            } else if (event.key === 'ArrowLeft') {
                next = (index - 1 + tabs.length) % tabs.length;
            } else if (event.key === 'Home') {
                next = 0;
            } else if (event.key === 'End') {
                next = tabs.length - 1;
            }
            if (next === null) {
                return;
            }
            event.preventDefault();
            var target = tabs[next];
            select(target.getAttribute('data-copilot-tab'), true);
            target.focus();
        });
    });

    window.addEventListener('hashchange', function () {
        var key = keyFromHash(window.location.hash);
        if (key) {
            select(key, false);
        }
    });
})();
