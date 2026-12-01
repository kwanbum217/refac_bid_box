/* AI 입찰 코파일럿 이용 이벤트 전송(설계서 6.1).
 *
 * 화면 동작 5종(chip_open, card_view, tab_open, question_click, report_print)을
 * POST /api/v1/copilot/events 로 보냅니다. 전송 수단은 navigator.sendBeacon 이고,
 * 미지원 브라우저에서는 fetch(keepalive: true) 로 대신합니다. 이 API 는 CSRF
 * 검사를 하지 않으므로(SSR 폼 전용 검증) 토큰을 붙이지 않습니다.
 *
 * 전송 실패·미인증(401)은 조용히 버립니다. 이벤트 기록이 화면 동작을 막지
 * 않도록 copilotTrack 은 어떤 경우에도 예외를 밖으로 던지지 않습니다.
 */
(function () {
    'use strict';

    var ENDPOINT = '/api/v1/copilot/events';
    var EVENTS = ['chip_open', 'card_view', 'tab_open', 'question_click', 'report_print'];
    var ONCE_EVENTS = { card_view: true, tab_open: true };
    var seen = {};

    function normalize(fields) {
        var body = {};
        if (!fields) {
            return body;
        }
        if (typeof fields.bid_ntce_no === 'string' && fields.bid_ntce_no) {
            body.bid_ntce_no = fields.bid_ntce_no;
        }
        if (typeof fields.bid_ntce_ord === 'string' && fields.bid_ntce_ord) {
            body.bid_ntce_ord = fields.bid_ntce_ord;
        }
        if (typeof fields.card === 'string' && fields.card) {
            body.card = fields.card;
        }
        var dwell = Number(fields.dwell_ms);
        if (!isNaN(dwell) && dwell >= 0) {
            body.dwell_ms = Math.round(dwell);
        }
        return body;
    }

    function send(text) {
        try {
            if (typeof navigator.sendBeacon === 'function') {
                var blob = new Blob([text], { type: 'application/json' });
                if (navigator.sendBeacon(ENDPOINT, blob)) {
                    return;
                }
            }
        } catch (error) {
            /* sendBeacon 실패는 아래 fetch 로 넘어갑니다. */
        }
        try {
            fetch(ENDPOINT, {
                method: 'POST',
                credentials: 'same-origin',
                keepalive: true,
                headers: { 'Content-Type': 'application/json' },
                body: text
            }).catch(function () {
                /* 이벤트 전송 실패는 화면에 알리지 않습니다. */
            });
        } catch (error) {
            /* 전송 실패는 무시합니다. */
        }
    }

    function copilotTrack(event, fields) {
        try {
            if (EVENTS.indexOf(event) < 0) {
                return;
            }
            var body = normalize(fields);
            body.event = event;
            if (ONCE_EVENTS[event] === true) {
                var key = [event, body.bid_ntce_no || '', body.bid_ntce_ord || '', body.card || ''].join('|');
                if (seen[key] === true) {
                    return;
                }
                seen[key] = true;
            }
            send(JSON.stringify(body));
        } catch (error) {
            /* 이벤트 기록은 화면 동작과 분리되어 있습니다. */
        }
    }

    window.copilotTrack = copilotTrack;
})();
