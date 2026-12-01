/* 공고 목록의 AI 입찰 코파일럿 칩.
 *
 * 설계 정본: docs/design/ai_bid_copilot_stages_design_20261130.md 5.5.
 * 페이지의 공고 행을 모아 POST /api/v1/copilot/chips 로 한 번에 요청하고,
 * 응답의 칩을 각 행에 그립니다. 실패(401 포함)하면 칩 자리를 비워 둔 채
 * 목록 화면을 건드리지 않습니다. 칩 클릭은 행 이동으로 전파되지 않습니다.
 */
(function () {
    'use strict';

    var CHIPS_ENDPOINT = '/api/v1/copilot/chips';
    var SUMMARY_BASE = '/api/v1/copilot/notices/';
    var MAX_NOTICES = 50;

    var CHIP_BASE = 'inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-semibold transition-colors';
    var TONE_CLASSES = {
        blue: 'border-blue-200 bg-blue-50 text-blue-700 hover:bg-blue-100 dark:border-blue-500/30 dark:bg-blue-500/10 dark:text-blue-300',
        green: 'border-emerald-200 bg-emerald-50 text-emerald-700 hover:bg-emerald-100 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300',
        orange: 'border-amber-200 bg-amber-50 text-amber-800 hover:bg-amber-100 dark:border-amber-600 dark:bg-amber-500/10 dark:text-amber-200',
        red: 'border-rose-200 bg-rose-50 text-rose-700 hover:bg-rose-100 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300'
    };

    function toneClass(tone) {
        return TONE_CLASSES[tone] || TONE_CLASSES.blue;
    }

    function track(event, fields) {
        if (typeof window.copilotTrack === 'function') {
            window.copilotTrack(event, fields);
        }
    }

    function keyOf(row) {
        var no = (row.getAttribute('data-bid-ntce-no') || '').trim();
        if (!no) {
            return null;
        }
        var ord = (row.getAttribute('data-bid-ntce-ord') || '').trim();
        return { no: no, ord: ord || '000' };
    }

    function collectTargets() {
        var targets = [];
        var rows = document.querySelectorAll('tr[data-bid-ntce-no]');
        for (var index = 0; index < rows.length; index += 1) {
            var row = rows[index];
            var key = keyOf(row);
            var container = row.querySelector('[data-copilot-chips]');
            if (!key || !container || container.getAttribute('data-copilot-loaded') === '1') {
                continue;
            }
            if (targets.length >= MAX_NOTICES) {
                break;
            }
            container.setAttribute('data-copilot-loaded', '1');
            targets.push({ row: row, container: container, key: key });
        }
        return targets;
    }

    function requestChips(targets) {
        var body = {
            notices: targets.map(function (target) {
                return { no: target.key.no, ord: target.key.ord };
            })
        };
        return fetch(CHIPS_ENDPOINT, {
            method: 'POST',
            credentials: 'same-origin',
            headers: {
                'Content-Type': 'application/json',
                'Accept': 'application/json'
            },
            body: JSON.stringify(body)
        }).then(function (response) {
            if (!response.ok) {
                throw new Error('chips ' + response.status);
            }
            return response.json();
        });
    }

    function noticeId(key) {
        return key.no + ':' + key.ord;
    }

    function buildChipElement(target, chip) {
        var button = document.createElement('button');
        button.type = 'button';
        button.className = CHIP_BASE + ' ' + toneClass(chip.tone);
        button.textContent = String(chip.label || '');
        button.setAttribute('data-copilot-chip', String(chip.key || ''));
        button.addEventListener('click', function (event) {
            event.preventDefault();
            event.stopPropagation();
            if (chip.key === 'ai_summary') {
                toggleSummary(target, button);
            }
        });
        return button;
    }

    function renderChips(target, entry) {
        var chips = entry && entry.found !== false && Array.isArray(entry.chips) ? entry.chips : [];
        if (chips.length === 0) {
            return;
        }
        var fragment = document.createDocumentFragment();
        chips.forEach(function (chip) {
            if (!chip || !chip.label) {
                return;
            }
            fragment.appendChild(buildChipElement(target, chip));
        });
        target.container.textContent = '';
        target.container.appendChild(fragment);
        var hint = chips[0] && chips[0].hint;
        if (hint) {
            var hintElement = document.createElement('span');
            hintElement.className = 'basis-full text-[11px] text-slate-400 dark:text-slate-500';
            hintElement.textContent = String(hint);
            target.container.appendChild(hintElement);
        }
    }

    function summaryRowOf(target) {
        var next = target.row.nextElementSibling;
        if (!next || next.getAttribute('data-copilot-summary-for') !== noticeId(target.key)) {
            return null;
        }
        return next;
    }

    function buildSummaryRow(target, lines) {
        var row = document.createElement('tr');
        row.className = 'copilot-summary-row';
        row.setAttribute('data-copilot-summary-for', noticeId(target.key));
        var cell = document.createElement('td');
        cell.colSpan = target.row.children.length || 7;
        cell.className = 'bg-slate-50 px-4 py-3 dark:bg-slate-800/40';
        var title = document.createElement('div');
        title.className = 'text-[11px] font-semibold text-slate-500 mb-1 dark:text-slate-400';
        title.textContent = 'AI 3줄 요약';
        cell.appendChild(title);
        var list = document.createElement('div');
        list.className = 'space-y-1 text-xs text-slate-600 dark:text-slate-300';
        lines.forEach(function (line) {
            var item = document.createElement('div');
            var label = document.createElement('span');
            label.className = 'font-semibold text-slate-500 mr-1 dark:text-slate-400';
            label.textContent = String(line.label || '');
            var text = document.createElement('span');
            text.textContent = String(line.text || '');
            item.appendChild(label);
            item.appendChild(text);
            list.appendChild(item);
        });
        cell.appendChild(list);
        row.appendChild(cell);
        return row;
    }

    function toggleSummary(target, button) {
        var existing = summaryRowOf(target);
        if (existing) {
            existing.parentNode.removeChild(existing);
            button.setAttribute('aria-expanded', 'false');
            return;
        }
        track('chip_open', { bid_ntce_no: target.key.no, bid_ntce_ord: target.key.ord });
        var url = SUMMARY_BASE + encodeURIComponent(target.key.no) + '/summary?ord=' + encodeURIComponent(target.key.ord);
        fetch(url, {
            credentials: 'same-origin',
            headers: { 'Accept': 'application/json' }
        }).then(function (response) {
            if (!response.ok) {
                throw new Error('summary ' + response.status);
            }
            return response.json();
        }).then(function (payload) {
            var lines = payload && Array.isArray(payload.lines) ? payload.lines : [];
            if (lines.length === 0) {
                return;
            }
            if (summaryRowOf(target)) {
                return;
            }
            target.row.parentNode.insertBefore(buildSummaryRow(target, lines), target.row.nextSibling);
            button.setAttribute('aria-expanded', 'true');
        }).catch(function () {
            button.setAttribute('aria-expanded', 'false');
        });
    }

    function start() {
        var targets = collectTargets();
        if (targets.length === 0) {
            return;
        }
        requestChips(targets).then(function (payload) {
            var entries = payload && Array.isArray(payload.notices) ? payload.notices : [];
            var byKey = {};
            entries.forEach(function (entry) {
                if (!entry || typeof entry.bid_ntce_no !== 'string') {
                    return;
                }
                var ord = typeof entry.bid_ntce_ord === 'string' ? entry.bid_ntce_ord : '000';
                byKey[noticeId({ no: entry.bid_ntce_no, ord: ord })] = entry;
            });
            targets.forEach(function (target) {
                renderChips(target, byKey[noticeId(target.key)]);
            });
        }).catch(function () {
            /* 칩 로딩 실패는 목록 사용을 막지 않습니다. 자리를 비워 둡니다. */
        });
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', start);
    } else {
        start();
    }
})();
