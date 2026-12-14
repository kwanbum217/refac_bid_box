/* 공고 상세의 'AI 입찰 전략' 영역(코파일럿 1단계).
 *
 * 설계 정본: docs/design/ai_bid_copilot_stages_design_20261130.md 5.6, 5.7, 9.1, 9.2.
 * 카드 API 는 화면이 열릴 때 한 번만 부르고, 응답 문자열은 textContent 로만
 * 넣습니다(innerHTML 미사용). 로딩에 실패해도 기존 상세 화면은 그대로 씁니다.
 * 02 카드가 'collecting' 이면 15초 간격으로 최대 8번(2분) 다시 조회합니다
 * (설계서 7.1, 결정 D3-2).
 */
(function () {
    'use strict';

    var section = document.querySelector('[data-copilot-strategy]');
    if (!section) {
        return;
    }

    var bidNtceNo = (section.getAttribute('data-bid-ntce-no') || '').trim();
    var bidNtceOrd = (section.getAttribute('data-bid-ntce-ord') || '000').trim() || '000';
    var stateEl = section.querySelector('[data-copilot-strategy-state]');
    var verdictEl = section.querySelector('[data-copilot-strategy-verdict]');
    var summaryEl = section.querySelector('[data-copilot-strategy-summary]');
    var cardsEl = section.querySelector('[data-copilot-strategy-cards]');
    var questionsEl = section.querySelector('[data-copilot-questions]');
    var reportButton = section.querySelector('[data-copilot-report-print]');

    if (reportButton) {
        reportButton.addEventListener('click', function () {
            track('report_print', { bid_ntce_no: bidNtceNo, bid_ntce_ord: bidNtceOrd });
        });
    }

    var CARD_BASE = 'rounded-lg border border-slate-200 bg-white p-4 space-y-3 dark:border-slate-700 dark:bg-slate-900';
    var BADGE_BASE = 'inline-flex items-center rounded-full border px-2 py-0.5 text-xs font-semibold';
    var TONE_CLASSES = {
        blue: 'border-blue-200 bg-blue-50 text-blue-700 dark:border-blue-500/30 dark:bg-blue-500/10 dark:text-blue-300',
        green: 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300',
        orange: 'border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-600 dark:bg-amber-500/10 dark:text-amber-200',
        red: 'border-rose-200 bg-rose-50 text-rose-700 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300',
        gray: 'border-slate-200 bg-slate-50 text-slate-600 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-300'
    };
    var STATUS_LABELS = {
        ok: '충족',
        warn: '주의',
        fail: '불충족',
        unknown: '확인 필요',
        pending: '준비 중',
        collecting: '원문 수집 중',
        unavailable: '원문 없음'
    };
    var STATUS_TONES = {
        ok: 'green',
        warn: 'orange',
        fail: 'red',
        unknown: 'gray',
        pending: 'gray'
    };
    var CARD_TITLES = {
        qualification: '01 참가자격',
        risk: '02 리스크',
        market: '03 발주처 성향'
    };

    function element(tag, className, text) {
        var node = document.createElement(tag);
        if (className) {
            node.className = className;
        }
        if (typeof text === 'string') {
            node.textContent = text;
        }
        return node;
    }

    function track(event, fields) {
        if (typeof window.copilotTrack === 'function') {
            window.copilotTrack(event, fields);
        }
    }

    function trackCardView(cardKey) {
        track('card_view', {
            bid_ntce_no: bidNtceNo,
            bid_ntce_ord: bidNtceOrd,
            card: String(cardKey || '')
        });
    }

    function badge(text, tone) {
        return element('span', BADGE_BASE + ' ' + (TONE_CLASSES[tone] || TONE_CLASSES.gray), text);
    }

    function statusLabel(status) {
        return STATUS_LABELS[status] || '확인 필요';
    }

    function scrollToNode(node) {
        if (!node) {
            return;
        }
        node.scrollIntoView({ behavior: 'smooth', block: 'start' });
        node.classList.add('ring-2', 'ring-primary/40');
        window.setTimeout(function () {
            node.classList.remove('ring-2', 'ring-primary/40');
        }, 1600);
    }

    function fetchJson(path) {
        return fetch(path, {
            credentials: 'same-origin',
            headers: { 'Accept': 'application/json' }
        }).then(function (response) {
            if (!response.ok) {
                throw new Error(String(response.status));
            }
            return response.json();
        });
    }

    function noticePath(suffix) {
        return '/api/v1/copilot/notices/' + encodeURIComponent(bidNtceNo) + '/' + suffix
            + '?ord=' + encodeURIComponent(bidNtceOrd);
    }

    function renderSummary(lines) {
        if (!summaryEl || !Array.isArray(lines) || lines.length === 0) {
            return;
        }
        summaryEl.textContent = '';
        lines.forEach(function (line) {
            var row = element('div', 'flex gap-2 text-xs');
            row.appendChild(element('span', 'w-16 shrink-0 font-semibold text-slate-500 dark:text-slate-400', String(line.label || '')));
            row.appendChild(element('span', 'text-slate-600 dark:text-slate-300', String(line.text || '')));
            summaryEl.appendChild(row);
        });
    }

    function renderVerdict(summary) {
        if (!verdictEl || !summary) {
            return;
        }
        var parts = [];
        if (summary.label) {
            parts.push(String(summary.label));
        }
        if (summary.text) {
            parts.push(String(summary.text));
        }
        verdictEl.textContent = parts.join(' · ');
    }

    /* evidence-format:start */
    var EVIDENCE_SOURCE_LABELS = {
        g2b_license_limit: '나라장터 면허 제한',
        g2b_region: '나라장터 참가 지역',
        sanction: '부정당 제재 이력',
        attachment: '공고 첨부',
        win_interval: '과거 낙찰 구간',
        sajeong_stats: '사정률 통계',
        openg: '개찰 결과',
        bid_results: '낙찰 결과',
        automation_api: '자동 수집',
        chat_api: '챗봇'
    };
    var EVIDENCE_KEY_LABELS = {
        sample: '표본',
        p50: '중앙값',
        p25: '하위 25%',
        p75: '상위 25%',
        institution_name: '기관',
        dminstt_nm: '기관',
        category: '업무',
        lwlt_rate: '낙찰하한율',
        avg_participants: '평균 참가',
        winners: '낙찰사',
        avg_rate: '평균 투찰률'
    };
    var EVIDENCE_HIDDEN_KEYS = { lmt_grp_no: true, lmt_sno: true, scope: true };
    var EVIDENCE_CATEGORY_LABELS = { Servc: '용역', Cnstwk: '공사', Thng: '물품', Frgcpt: '외자' };

    function formatEvidencePairs(text) {
        if (!/^[\s\S]*\b[a-z_][a-z0-9_]*=/.test(text)) {
            return text;
        }
        var parts = [];
        text.split(/,\s*|\s+(?=[a-z_][a-z0-9_]*=)/).forEach(function (chunk) {
            var match = /^([a-z_][a-z0-9_]*)=(.*)$/.exec(chunk.trim());
            if (!match) {
                if (chunk.trim() && !/^[a-z_][a-z0-9_]*$/.test(chunk.trim())) {
                    parts.push(chunk.trim());
                }
                return;
            }
            var key = match[1];
            var value = match[2].trim();
            if (EVIDENCE_HIDDEN_KEYS[key] || !value) {
                return;
            }
            if (key === 'window_days' || key === 'days') {
                parts.push('최근 ' + value + '일');
                return;
            }
            if (key === 'category') {
                value = EVIDENCE_CATEGORY_LABELS[value] || value;
            }
            var label = EVIDENCE_KEY_LABELS[key];
            if (label) {
                parts.push(label + ' ' + value);
            }
        });
        return parts.join(', ');
    }

    function formatEvidenceLocation(text) {
        var match = /^(para|page):(\d+)$/.exec(text);
        if (match) {
            return (match[1] === 'page' ? '쪽 ' : '문단 ') + match[2];
        }
        match = /^cell:t(\d+):c(\d+)$/.exec(text);
        if (match) {
            return '표 ' + match[1] + ', 칸 ' + match[2];
        }
        return formatEvidencePairs(text);
    }

    function formatEvidenceEntry(entry) {
        var source = entry && entry.source ? String(entry.source) : '';
        var value = entry && entry.value ? String(entry.value) : '';
        var ref = entry && entry.ref ? String(entry.ref) : '';
        var sourceLabel = EVIDENCE_SOURCE_LABELS[source];
        if (!sourceLabel) {
            sourceLabel = /^[a-z0-9_]+$/.test(source) ? '' : source;
        }
        return [sourceLabel, formatEvidencePairs(value), formatEvidenceLocation(ref)]
            .filter(Boolean)
            .join(' · ');
    }
    /* evidence-format:end */

    function renderEvidenceList(evidence) {
        var list = element('ul', 'mt-1.5 space-y-0.5 text-xs text-slate-500 dark:text-slate-400');
        list.hidden = true;
        list.setAttribute('data-copilot-evidence', '');
        (evidence || []).forEach(function (entry) {
            var text = formatEvidenceEntry(entry);
            if (!text) {
                return;
            }
            list.appendChild(element('li', '', text));
        });
        return list;
    }

    function renderCardItems(items) {
        var wrapper = element('div', 'space-y-2');
        (items || []).forEach(function (item) {
            if (!item) {
                return;
            }
            var row = element('div', 'rounded-sm border border-slate-100 p-2.5 dark:border-slate-800');
            var head = element('div', 'flex flex-wrap items-center justify-between gap-2');
            head.appendChild(element('span', 'text-xs font-semibold text-slate-800 dark:text-slate-200', String(item.text || '')));
            if (item.status) {
                head.appendChild(badge(statusLabel(item.status), STATUS_TONES[item.status] || 'gray'));
            }
            row.appendChild(head);

            var evidence = item.evidence || [];
            if (evidence.length > 0) {
                var toggle = element(
                    'button',
                    'mt-1.5 text-xs font-semibold text-primary hover:underline',
                    '근거 ' + evidence.length + '건 보기'
                );
                toggle.type = 'button';
                toggle.setAttribute('data-copilot-evidence-toggle', '');
                toggle.setAttribute('aria-expanded', 'false');
                var list = renderEvidenceList(evidence);
                toggle.addEventListener('click', function (event) {
                    event.preventDefault();
                    event.stopPropagation();
                    var expanded = toggle.getAttribute('aria-expanded') === 'true';
                    toggle.setAttribute('aria-expanded', expanded ? 'false' : 'true');
                    list.hidden = expanded;
                    toggle.textContent = expanded
                        ? '근거 ' + evidence.length + '건 보기'
                        : '근거 접기';
                });
                row.appendChild(toggle);
                row.appendChild(list);
            }
            wrapper.appendChild(row);
        });
        return wrapper;
    }

    function cardHeader(cardKey, verdict) {
        var header = element('div', 'flex flex-wrap items-center justify-between gap-2');
        var title = element('h3', 'text-xs font-bold text-slate-900 dark:text-slate-100', CARD_TITLES[cardKey] || cardKey);
        header.appendChild(title);
        if (verdict && verdict.label) {
            var tone = STATUS_TONES[verdict.level === 'ok' ? 'ok' : 'unknown'];
            if (verdict.code === 'NO_GO' || verdict.level === 'fail') {
                tone = 'red';
            } else if (verdict.code === 'CHECK' || verdict.level === 'warn') {
                tone = 'orange';
            } else if (verdict.code === 'PENDING') {
                tone = 'gray';
            }
            header.appendChild(badge(String(verdict.label), tone));
        }
        return header;
    }

    function renderQualificationCard(card) {
        var shell = element('div', CARD_BASE);
        shell.id = 'copilot-card-qualification';
        shell.setAttribute('data-copilot-card', 'qualification');
        shell.appendChild(cardHeader('qualification', card.verdict));
        shell.appendChild(renderCardItems(card.items));
        if (Array.isArray(card.notices) && card.notices.length > 0) {
            var notes = element('p', 'text-xs text-slate-400 dark:text-slate-500');
            notes.textContent = card.notices.map(String).join(' ');
            shell.appendChild(notes);
        }
        return shell;
    }

    function sectionTitle(text) {
        return element(
            'p',
            'text-xs font-semibold text-slate-500 dark:text-slate-400',
            text
        );
    }

    function renderRiskCard(card) {
        var shell = element('div', CARD_BASE);
        shell.id = 'copilot-card-risk';
        shell.setAttribute('data-copilot-card', 'risk');
        shell.appendChild(cardHeader('risk', card.verdict));
        shell.appendChild(sectionTitle('독소조항'));
        if (Array.isArray(card.items) && card.items.length > 0) {
            shell.appendChild(renderCardItems(card.items));
        } else {
            shell.appendChild(
                element('p', 'text-xs text-slate-500 dark:text-slate-400', '확인된 독소조항 없음')
            );
        }
        if (Array.isArray(card.contract_terms) && card.contract_terms.length > 0) {
            shell.appendChild(sectionTitle('계약 조건 정보'));
            shell.appendChild(renderCardItems(card.contract_terms));
        }
        if (Array.isArray(card.notices) && card.notices.length > 0) {
            var notes = element('p', 'text-xs text-slate-400 dark:text-slate-500');
            notes.textContent = card.notices.map(String).join(' ');
            shell.appendChild(notes);
        }
        return shell;
    }

    function metricRow(label, value) {
        var row = element('div', 'flex items-baseline justify-between gap-2 text-xs');
        row.appendChild(element('span', 'text-slate-500 dark:text-slate-400', label));
        row.appendChild(element('span', 'font-semibold text-slate-800 dark:text-slate-200', value));
        return row;
    }

    function renderBars(details) {
        if (!Array.isArray(details.bars) || details.bars.length === 0) {
            return null;
        }
        var wrap = element('div', 'space-y-1');
        var title = details.quantile_reconstructed ? '분위로 재구성한 막대' : '표본 구간 비중';
        wrap.setAttribute('title', title);
        details.bars.forEach(function (bar) {
            if (!bar) {
                return;
            }
            var low = bar.low === null || bar.low === undefined ? '-' : String(bar.low);
            var high = bar.high === null || bar.high === undefined ? '-' : String(bar.high);
            var ratio = Number(bar.ratio);
            var width = isNaN(ratio) ? 0 : Math.max(0, Math.min(100, ratio * 100));
            var line = element('div', 'flex items-center gap-2');
            line.appendChild(element('span', 'w-20 shrink-0 text-xs text-slate-400', low + '~' + high));
            var track = element('div', 'h-2 flex-1 rounded-full bg-slate-100 dark:bg-slate-800');
            var fill = element('div', 'h-2 rounded-full bg-primary');
            fill.style.width = width + '%';
            track.appendChild(fill);
            line.appendChild(track);
            wrap.appendChild(line);
        });
        return wrap;
    }

    function renderWinners(details) {
        var winners = Array.isArray(details.winner_top) ? details.winner_top : [];
        if (winners.length === 0) {
            return null;
        }
        var wrap = element('div', 'rounded-sm border border-slate-100 p-2.5 dark:border-slate-800');
        wrap.id = 'copilot-winners';
        wrap.appendChild(element('div', 'text-xs font-semibold text-slate-500 dark:text-slate-400', '최근 낙찰사'));
        var list = element('ul', 'mt-1 space-y-0.5 text-xs text-slate-700 dark:text-slate-300');
        winners.forEach(function (winner) {
            if (!winner) {
                return;
            }
            var count = winner.count === null || winner.count === undefined ? '' : ' ' + winner.count + '건';
            list.appendChild(element('li', '', String(winner.bidwinnr_nm || '') + count));
        });
        wrap.appendChild(list);
        if (details.winner_average_rate) {
            wrap.appendChild(element(
                'p',
                'mt-1 text-xs text-slate-500 dark:text-slate-400',
                '평균 투찰률 ' + details.winner_average_rate + '%'
            ));
        }
        wrap.appendChild(element(
            'p',
            'mt-1 text-xs text-slate-400 dark:text-slate-500',
            '개별 업체 투찰률은 제공하지 않습니다.'
        ));
        return wrap;
    }

    function renderMarketCard(card) {
        var shell = element('div', CARD_BASE);
        shell.id = 'copilot-card-market';
        shell.setAttribute('data-copilot-card', 'market');
        shell.appendChild(cardHeader('market', card.verdict));
        var details = card.details;
        if (!details) {
            shell.appendChild(renderCardItems(card.items));
        } else {
            var metrics = element('div', 'space-y-1');
            var scope = details.scope_label ? String(details.scope_label) : '';
            metrics.appendChild(metricRow(
                '대표값',
                (details.representative ? String(details.representative) + '%' : '-')
                    + (scope ? ' (' + scope + ')' : '')
            ));
            var windowText = details.window_days ? Math.round(Number(details.window_days) / 365) + '년' : '';
            metrics.appendChild(metricRow(
                '빈출 구간',
                (details.frequent_low ? String(details.frequent_low) : '-')
                    + '~' + (details.frequent_high ? String(details.frequent_high) : '-') + '%'
            ));
            metrics.appendChild(metricRow(
                '표본',
                String(details.sample_count || 0) + '건' + (windowText ? ' (최근 ' + windowText + ')' : '')
            ));
            if (details.competition_text) {
                metrics.appendChild(metricRow('경쟁', String(details.competition_text)));
            }
            shell.appendChild(metrics);

            var bars = renderBars(details);
            if (bars) {
                shell.appendChild(bars);
            }
            var winners = renderWinners(details);
            if (winners) {
                shell.appendChild(winners);
            }
        }
        if (Array.isArray(card.notices) && card.notices.length > 0) {
            var notes = element('p', 'text-xs text-slate-400 dark:text-slate-500');
            notes.textContent = card.notices.map(String).join(' ');
            shell.appendChild(notes);
        }
        return shell;
    }

    function cardRenderer(cardKey) {
        if (cardKey === 'qualification') {
            return renderQualificationCard;
        }
        if (cardKey === 'risk') {
            return renderRiskCard;
        }
        return renderMarketCard;
    }

    function renderCards(cards) {
        if (!cardsEl || !Array.isArray(cards)) {
            return;
        }
        cardsEl.textContent = '';
        cards.forEach(function (card) {
            if (!card || !card.card) {
                return;
            }
            cardsEl.appendChild(cardRenderer(String(card.card))(card));
        });
    }

    function handleQuestion(key) {
        track('question_click', { bid_ntce_no: bidNtceNo, bid_ntce_ord: bidNtceOrd, card: key });
        if (!cardsEl) {
            return;
        }
        if (key === 'qualification') {
            var qualification = section.querySelector('#copilot-card-qualification');
            if (qualification) {
                var toggles = qualification.querySelectorAll('[data-copilot-evidence-toggle]');
                for (var index = 0; index < toggles.length; index += 1) {
                    if (toggles[index].getAttribute('aria-expanded') !== 'true') {
                        toggles[index].click();
                    }
                }
            }
            scrollToNode(qualification);
            return;
        }
        if (key === 'evaluation') {
            scrollToNode(document.getElementById('evaluation-card'));
            return;
        }
        if (key === 'competitor') {
            var winners = section.querySelector('#copilot-winners');
            scrollToNode(winners || section.querySelector('#copilot-card-market'));
        }
    }

    function renderQuestions(questions) {
        if (!questionsEl || !Array.isArray(questions)) {
            return;
        }
        questionsEl.textContent = '';
        questions.forEach(function (question) {
            if (!question) {
                return;
            }
            var enabled = question.enabled === true;
            var button = element(
                'button',
                'inline-flex items-center gap-1 rounded-full border px-3 py-1.5 text-xs font-semibold transition-colors '
                    + (enabled
                        ? 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-200'
                        : 'cursor-not-allowed border-slate-200 bg-slate-50 text-slate-400 opacity-60 dark:border-slate-700 dark:bg-slate-800/60'),
                String(question.label || '')
            );
            button.type = 'button';
            button.setAttribute('data-copilot-question', String(question.key || ''));
            if (!enabled) {
                button.disabled = true;
                button.appendChild(element('span', 'text-xs', '(준비 중)'));
                questionsEl.appendChild(button);
                return;
            }
            button.addEventListener('click', function (event) {
                event.preventDefault();
                handleQuestion(String(question.key || ''));
            });
            questionsEl.appendChild(button);
        });
    }

    var COLLECT_POLL_DELAY_MS = 15000;
    var COLLECT_POLL_LIMIT = 8;
    var COLLECT_STOP_TEXT = '잠시 뒤 새로고침하면 결과를 볼 수 있습니다';

    function riskCardStatus(cards) {
        if (!Array.isArray(cards)) {
            return '';
        }
        for (var index = 0; index < cards.length; index += 1) {
            if (cards[index] && cards[index].card === 'risk') {
                return String(cards[index].status || '');
            }
        }
        return '';
    }

    function renderPayload(payload, observed) {
        if (!payload) {
            return;
        }
        renderVerdict(payload.verdict_summary);
        renderCards(payload.cards);
        if (!observed) {
            observeCardViews();
        }
        renderQuestions(payload.questions);
    }

    function refreshSummary() {
        fetchJson(noticePath('summary')).then(function (payload) {
            if (payload) {
                renderSummary(payload.lines);
            }
        }).catch(function () {
            return null;
        });
    }

    function pollCards(attempt) {
        if (attempt > COLLECT_POLL_LIMIT) {
            if (stateEl) {
                stateEl.textContent = COLLECT_STOP_TEXT;
            }
            return;
        }
        window.setTimeout(function () {
            fetchJson(noticePath('cards')).then(function (payload) {
                renderPayload(payload, true);
                if (riskCardStatus(payload.cards) === 'collecting') {
                    pollCards(attempt + 1);
                } else {
                    refreshSummary();
                    if (stateEl) {
                        stateEl.textContent = '';
                    }
                }
            }).catch(function () {
                if (stateEl) {
                    stateEl.textContent = COLLECT_STOP_TEXT;
                }
            });
        }, COLLECT_POLL_DELAY_MS);
    }

    function observeCardViews() {
        if (!cardsEl) {
            return;
        }
        var nodes = cardsEl.querySelectorAll('[data-copilot-card]');
        if (nodes.length === 0) {
            return;
        }
        if (typeof window.IntersectionObserver !== 'function') {
            for (var index = 0; index < nodes.length; index += 1) {
                trackCardView(nodes[index].getAttribute('data-copilot-card'));
            }
            return;
        }
        var observer = new IntersectionObserver(function (entries) {
            entries.forEach(function (entry) {
                if (!entry.isIntersecting) {
                    return;
                }
                trackCardView(entry.target.getAttribute('data-copilot-card'));
                observer.unobserve(entry.target);
            });
        }, { threshold: 0.35 });
        for (var position = 0; position < nodes.length; position += 1) {
            observer.observe(nodes[position]);
        }
    }

    function finish() {
        if (window.location.hash === '#strategy') {
            section.scrollIntoView({ block: 'start' });
            track('tab_open', { bid_ntce_no: bidNtceNo, bid_ntce_ord: bidNtceOrd });
        }
    }

    if (!bidNtceNo) {
        if (stateEl) {
            stateEl.textContent = '전략 정보를 불러오지 못했습니다.';
        }
        finish();
        return;
    }

    var summaryRequest = fetchJson(noticePath('summary')).catch(function () {
        return null;
    });
    var cardsRequest = fetchJson(noticePath('cards'));

    Promise.all([summaryRequest, cardsRequest]).then(function (results) {
        var summary = results[0];
        var payload = results[1];
        if (summary) {
            renderSummary(summary.lines);
        }
        renderPayload(payload, false);
        if (stateEl) {
            stateEl.textContent = payload ? '' : '전략 정보를 불러오지 못했습니다.';
        }
        if (payload && riskCardStatus(payload.cards) === 'collecting') {
            pollCards(1);
        }
        finish();
    }).catch(function () {
        if (stateEl) {
            stateEl.textContent = '전략 정보를 불러오지 못했습니다.';
        }
        finish();
    });
})();
