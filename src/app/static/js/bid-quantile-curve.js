/*
 * 공고 상세 [AI 예측 결과]의 과거 낙찰 실적 분위 곡선입니다.
 *
 * 가로축은 기초금액 대비 투찰률(%), 세로축은 누적 분위(%)입니다. 서버가 준
 * p05~p95 19개 분위와 낙찰 가능 구간 투찰률만 그리며, 이 파일에서 금액이나
 * 투찰률을 추정하지 않습니다. 예측 오차 범위 원천 값이 없으면 그 띠와 라벨,
 * 범례, 요약 문구를 모두 생략합니다.
 */
(function () {
    'use strict';

    var CONTAINER_ID = 'bid-quantile-curve';
    var CANVAS_ID = 'bid-quantile-canvas';
    var Y_TICKS = [5, 25, 50, 75, 95];
    var SCOPE_LABELS = { institution: '발주처', region: '시·도', category: '업종' };

    var chart = null;
    var lastPayload = null;
    var observer = null;

    function isDark() {
        return document.documentElement.classList.contains('dark');
    }

    function colors() {
        var dark = isDark();
        return {
            text: dark ? '#e2e8f0' : '#0f172a',
            muted: dark ? '#94a3b8' : '#64748b',
            grid: dark ? 'rgba(148, 163, 184, 0.18)' : 'rgba(148, 163, 184, 0.3)',
            curve: dark ? '#60a5fa' : '#2563eb',
            curvePoint: dark ? '#1e293b' : '#ffffff',
            band: dark ? 'rgba(96, 165, 250, 0.16)' : 'rgba(37, 99, 235, 0.12)',
            bandEdge: dark ? 'rgba(96, 165, 250, 0.55)' : 'rgba(37, 99, 235, 0.35)',
            errorBand: dark ? 'rgba(148, 163, 184, 0.18)' : 'rgba(100, 116, 139, 0.13)',
            lwlt: dark ? '#f87171' : '#dc2626',
            mine: dark ? '#60a5fa' : '#2563eb',
            ai: dark ? '#93c5fd' : '#1e3a8a',
            legendText: dark ? '#cbd5e1' : '#475569'
        };
    }

    function numberOrNull(value) {
        if (value === null || value === undefined || value === '') {
            return null;
        }
        var number = Number(value);
        return isFinite(number) ? number : null;
    }

    function formatRate(value, digits) {
        var number = numberOrNull(value);
        return number === null ? '-' : number.toFixed(digits) + '%';
    }

    function formatRateRange(low, high, digits) {
        var lowText = formatRate(low, digits);
        var highText = formatRate(high, digits);
        if (lowText === '-' || highText === '-') {
            return '';
        }
        return lowText + '~' + highText;
    }

    /* 이 영역의 금액 표기는 억원 소수 2자리, 1억 미만은 만원 단위입니다. */
    function formatAmount(value) {
        var number = numberOrNull(value);
        if (number === null || number <= 0) {
            return '-';
        }
        if (number >= 100000000) {
            return (number / 100000000).toFixed(2) + '억원';
        }
        return Math.round(number / 10000).toLocaleString('ko-KR') + '만원';
    }

    function formatAmountRange(lowValue, highValue) {
        var low = numberOrNull(lowValue);
        var high = numberOrNull(highValue);
        if (low === null || high === null) {
            return '-';
        }
        if (low >= 100000000 && high >= 100000000) {
            return (low / 100000000).toFixed(2) + '~' + (high / 100000000).toFixed(2) + '억원';
        }
        return formatAmount(low) + '~' + formatAmount(high);
    }

    function setText(id, text) {
        var node = document.getElementById(id);
        if (node) {
            node.textContent = text;
        }
    }

    function setHidden(id, hidden) {
        var node = document.getElementById(id);
        if (node) {
            node.classList.toggle('hidden', hidden);
        }
    }

    function percentages(payload) {
        var rates = Array.isArray(payload.rates) ? payload.rates : [];
        var percentiles = Array.isArray(payload.percentiles) ? payload.percentiles : [];
        var points = [];
        for (var index = 0; index < rates.length; index += 1) {
            var x = numberOrNull(rates[index]);
            var y = numberOrNull(percentiles[index]);
            if (x === null || y === null) {
                continue;
            }
            points.push({ x: x, y: y, percentile: y, rate: x });
        }
        return points;
    }

    function labelTexts(payload) {
        var labels = [];
        var bandLow = numberOrNull(payload.bandLowRate);
        var bandHigh = numberOrNull(payload.bandHighRate);
        var predLow = numberOrNull(payload.aiRateLow);
        var predHigh = numberOrNull(payload.aiRateHigh);
        var lwlt = numberOrNull(payload.lowerBoundRate);
        var mine = numberOrNull(payload.myRate);
        var ai = numberOrNull(payload.aiRate);
        if (bandLow !== null && bandHigh !== null) {
            labels.push({ kind: 'band', low: bandLow, high: bandHigh, text: '낙찰 가능 구간 25~75%' });
        }
        if (predLow !== null && predHigh !== null) {
            labels.push({
                kind: 'error',
                low: predLow,
                high: predHigh,
                text: 'AI 예측 오차 범위 ' + formatRateRange(predLow, predHigh, 2)
            });
        }
        if (lwlt !== null) {
            labels.push({ kind: 'lwlt', value: lwlt, text: '낙찰하한율 ' + formatRate(lwlt, 3) });
        }
        if (mine !== null) {
            var quantile = numberOrNull(payload.myQuantile);
            var text = '내 추천 ' + formatRate(mine, 2);
            if (quantile !== null) {
                text += ' · 약 ' + Math.round(quantile * 100) + '% 분위';
            }
            labels.push({ kind: 'mine', value: mine, text: text });
        }
        if (ai !== null) {
            labels.push({ kind: 'ai', value: ai, text: 'AI 예측 ' + formatRate(ai, 2) });
        }
        return labels;
    }

    function drawLabel(ctx, text, x, y, color, align) {
        ctx.font = '700 11px system-ui, -apple-system, "Segoe UI", sans-serif';
        ctx.textAlign = align || 'left';
        ctx.textBaseline = 'middle';
        ctx.fillStyle = color;
        ctx.fillText(text, x, y);
    }

    /* 배경 띠와 세로선, 라벨을 데이터셋보다 먼저 그립니다. */
    var decorations = {
        id: 'bidQuantileDecorations',
        beforeDatasetsDraw: function (instance) {
            var config = instance.options.plugins.bidQuantileDecorations;
            if (!config) {
                return;
            }
            var area = instance.chartArea;
            var ctx = instance.ctx;
            var xScale = instance.scales.x;
            var theme = colors();
            var left = Math.max(area.left, xScale.getPixelForValue(config.axisMin));
            var right = Math.min(area.right, xScale.getPixelForValue(config.axisMax));

            function px(value) {
                return Math.max(left, Math.min(right, xScale.getPixelForValue(value)));
            }

            ctx.save();
            ctx.beginPath();
            ctx.rect(area.left, area.top, area.right - area.left, area.bottom - area.top);
            ctx.clip();

            if (config.predLow !== null && config.predHigh !== null) {
                var errorLeft = px(config.predLow);
                var errorRight = px(config.predHigh);
                ctx.fillStyle = theme.errorBand;
                ctx.fillRect(errorLeft, area.top, Math.max(0, errorRight - errorLeft), area.bottom - area.top);
            }
            if (config.bandLow !== null && config.bandHigh !== null) {
                var bandLeft = px(config.bandLow);
                var bandRight = px(config.bandHigh);
                ctx.fillStyle = theme.band;
                ctx.fillRect(bandLeft, area.top, Math.max(0, bandRight - bandLeft), area.bottom - area.top);
                ctx.strokeStyle = theme.bandEdge;
                ctx.lineWidth = 1;
                ctx.setLineDash([]);
                ctx.strokeRect(bandLeft, area.top, Math.max(0, bandRight - bandLeft), area.bottom - area.top);
            }
            if (config.lwlt !== null) {
                var lwltX = px(config.lwlt);
                ctx.beginPath();
                ctx.moveTo(lwltX, area.top);
                ctx.lineTo(lwltX, area.bottom);
                ctx.strokeStyle = theme.lwlt;
                ctx.lineWidth = 1.5;
                ctx.setLineDash([5, 4]);
                ctx.stroke();
                ctx.setLineDash([]);
            }
            if (config.mine !== null) {
                var mineX = px(config.mine);
                ctx.beginPath();
                ctx.moveTo(mineX, area.top);
                ctx.lineTo(mineX, area.bottom);
                ctx.strokeStyle = theme.mine;
                ctx.lineWidth = 2;
                ctx.stroke();
            }
            if (config.ai !== null) {
                var aiX = px(config.ai);
                ctx.beginPath();
                ctx.moveTo(aiX, area.top);
                ctx.lineTo(aiX, area.bottom);
                ctx.strokeStyle = theme.ai;
                ctx.lineWidth = 2;
                ctx.stroke();
            }
            ctx.restore();

            // 라벨은 띠·세로선과 겹치지 않도록 같은 줄 점유 목록으로 한 줄씩 쌓습니다.
            // 띠 라벨도 같은 목록에 넣어야 세로선 라벨이 그 위를 덮지 않습니다.
            var occupied = [];
            var labelFont = '700 11px system-ui, -apple-system, "Segoe UI", sans-serif';
            var measureLabel = function (text) {
                ctx.font = labelFont;
                return ctx.measureText(text).width + 8;
            };
            var placeLabel = function (text, x, align, color) {
                var width = measureLabel(text);
                var start = align === 'right' ? x - width : align === 'center' ? x - width / 2 : x;
                var row = 0;
                while (occupied.some(function (span) {
                    return start < span[1] && start + width > span[0] && span[2] === row;
                })) {
                    row += 1;
                }
                occupied.push([start, start + width, row]);
                drawLabel(ctx, text, x, area.top + 12 + row * 15, color, align);
            };
            (config.labels || []).forEach(function (label) {
                if (label.kind === 'band') {
                    var center = (px(label.low) + px(label.high)) / 2;
                    placeLabel(label.text, center, 'center', theme.legendText);
                    return;
                }
                if (label.kind === 'error') {
                    var errorCenter = (px(label.low) + px(label.high)) / 2;
                    drawLabel(
                        ctx, label.text, errorCenter, area.bottom - 10, theme.muted, 'center'
                    );
                    return;
                }
                var x = px(label.value);
                if (label.kind === 'mine') {
                    var mineRight = x + 6 + measureLabel(label.text) > area.right;
                    placeLabel(
                        label.text,
                        mineRight ? x - 6 : x + 6,
                        mineRight ? 'right' : 'left',
                        theme.mine
                    );
                    return;
                }
                var color = label.kind === 'lwlt' ? theme.lwlt : theme.ai;
                var flipLeft = x + 5 + measureLabel(label.text) > area.right;
                placeLabel(
                    label.text,
                    flipLeft ? x - 5 : x + 5,
                    flipLeft ? 'right' : 'left',
                    color
                );
            });
        }
    };

    function axisRange(points, payload) {
        var values = [];
        points.forEach(function (point) {
            values.push(point.x);
        });
        [
            payload.bandLowRate,
            payload.bandHighRate,
            payload.aiRateLow,
            payload.aiRateHigh,
            payload.lowerBoundRate,
            payload.myRate,
            payload.aiRate
        ].forEach(function (value) {
            var number = numberOrNull(value);
            if (number !== null) {
                values.push(number);
            }
        });
        var min = Math.min.apply(null, values);
        var max = Math.max.apply(null, values);
        var span = max - min;
        var pad = span > 0 ? Math.max(0.2, span * 0.05) : 0.5;
        return { min: min - pad, max: max + pad };
    }

    function buildChart(canvas, payload) {
        if (!window.Chart || !canvas) {
            return null;
        }
        var points = percentages(payload);
        if (points.length === 0) {
            return null;
        }
        var theme = colors();
        var range = axisRange(points, payload);
        var mineRate = numberOrNull(payload.myRate);
        var mineQuantile = numberOrNull(payload.myQuantile);
        var minePoint = mineRate !== null && mineQuantile !== null
            ? [{ x: mineRate, y: Math.min(95, Math.max(5, mineQuantile * 100)) }]
            : [];
        var labels = labelTexts(payload);

        return new window.Chart(canvas.getContext('2d'), {
            type: 'line',
            data: {
                datasets: [
                    {
                        label: '과거 낙찰 실적 분위',
                        data: points,
                        parsing: false,
                        borderColor: theme.curve,
                        backgroundColor: theme.curve,
                        borderWidth: 2,
                        tension: 0.25,
                        pointRadius: 3.5,
                        pointHoverRadius: 5,
                        pointBackgroundColor: theme.curvePoint,
                        pointBorderColor: theme.curve,
                        pointBorderWidth: 2,
                        fill: false
                    },
                    {
                        type: 'scatter',
                        label: '내 추천',
                        data: minePoint,
                        parsing: false,
                        pointRadius: 7,
                        pointHoverRadius: 8,
                        pointBackgroundColor: theme.mine,
                        pointBorderColor: theme.curvePoint,
                        pointBorderWidth: 2,
                        showLine: false
                    }
                ]
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                animation: { duration: 250 },
                interaction: { mode: 'nearest', intersect: false },
                layout: { padding: { top: 20, right: 8, left: 2, bottom: 0 } },
                plugins: {
                    legend: { display: false },
                    bidQuantileDecorations: {
                        axisMin: range.min,
                        axisMax: range.max,
                        bandLow: numberOrNull(payload.bandLowRate),
                        bandHigh: numberOrNull(payload.bandHighRate),
                        predLow: numberOrNull(payload.aiRateLow),
                        predHigh: numberOrNull(payload.aiRateHigh),
                        lwlt: numberOrNull(payload.lowerBoundRate),
                        mine: mineRate,
                        ai: numberOrNull(payload.aiRate),
                        labels: labels
                    },
                    tooltip: {
                        callbacks: {
                            label: function (item) {
                                var raw = item.raw || {};
                                if (item.datasetIndex === 1) {
                                    return '내 추천 ' + formatRate(raw.x, 2)
                                        + ' · 약 ' + Math.round(raw.y) + '% 분위';
                                }
                                return 'p' + raw.percentile + ' · ' + formatRate(raw.rate, 2);
                            }
                        }
                    }
                },
                scales: {
                    x: {
                        type: 'linear',
                        min: range.min,
                        max: range.max,
                        grid: { color: theme.grid },
                        border: { display: false },
                        ticks: {
                            color: theme.muted,
                            font: { size: 10 },
                            maxTicksLimit: 6,
                            callback: function (value) {
                                return Number(value).toFixed(1);
                            }
                        }
                    },
                    y: {
                        type: 'linear',
                        min: 5,
                        max: 95,
                        grid: { color: theme.grid },
                        border: { display: false },
                        title: {
                            display: true,
                            text: '누적 분위(%)',
                            color: theme.muted,
                            font: { size: 10, weight: '600' }
                        },
                        afterBuildTicks: function (scale) {
                            scale.ticks = Y_TICKS.map(function (value) {
                                return { value: value };
                            });
                        },
                        ticks: {
                            color: theme.muted,
                            font: { size: 10 },
                            callback: function (value) {
                                return value + '%';
                            }
                        }
                    }
                }
            },
            plugins: [decorations]
        });
    }

    function updateSummary(payload) {
        var scope = SCOPE_LABELS[payload.scope] || null;
        var scopeName = String(payload.scopeName || '').trim();
        var category = String(payload.categoryLabel || '').trim();
        var scopeText = scope || '업종';
        var titleDetail = scopeText + ' 기준';
        if (scopeName) {
            titleDetail += ': ' + scopeName;
        }
        if (category) {
            titleDetail += ' · ' + category;
        }
        setText('bid-quantile-subtitle', '(최근 1년, ' + titleDetail + ')');

        var aiAmount = numberOrNull(payload.aiAmount);
        var aiRate = numberOrNull(payload.aiRate);
        var showAi = aiAmount !== null || aiRate !== null;
        setHidden('bid-quantile-line-ai', !showAi);
        if (showAi) {
            setText('bid-quantile-ai-amount', formatAmount(aiAmount));
            var aiDesc = [];
            if (aiRate !== null) {
                aiDesc.push('예측 낙찰률 ' + formatRate(aiRate, 2));
            }
            var errorRange = formatRateRange(payload.aiRateLow, payload.aiRateHigh, 2);
            if (errorRange) {
                aiDesc.push('오차 범위 ' + errorRange);
            }
            setText('bid-quantile-ai-desc', aiDesc.join(', '));
        }

        var myAmount = numberOrNull(payload.myAmount);
        var myRate = numberOrNull(payload.myRate);
        var showMine = myAmount !== null && myRate !== null;
        setHidden('bid-quantile-line-mine', !showMine);
        if (showMine) {
            setText('bid-quantile-mine-amount', formatAmount(myAmount));
            var myDesc = ['투찰률 ' + formatRate(myRate, 2)];
            var quantile = numberOrNull(payload.myQuantile);
            if (quantile !== null) {
                myDesc.push('과거 분포 약 ' + Math.round(quantile * 100) + '% 분위');
            }
            setText('bid-quantile-mine-desc', myDesc.join(', '));
        }

        var bandLow = numberOrNull(payload.bandLowAmount);
        var bandHigh = numberOrNull(payload.bandHighAmount);
        var showBand = bandLow !== null && bandHigh !== null;
        setHidden('bid-quantile-line-band', !showBand);
        if (showBand) {
            setText('bid-quantile-band-amount', formatAmountRange(bandLow, bandHigh));
            var bandDesc = [];
            var bandRateRange = formatRateRange(payload.bandLowRate, payload.bandHighRate, 2);
            if (bandRateRange) {
                bandDesc.push('투찰률 ' + bandRateRange);
            }
            var sampleCount = numberOrNull(payload.sampleCount);
            if (sampleCount !== null) {
                bandDesc.push('표본 ' + sampleCount + '건');
            }
            setText('bid-quantile-band-desc', bandDesc.join(', '));
        }

        // 표본이 부족하거나 상위 기준으로 넓혔으면 그 사실을 한 문장 덧붙입니다.
        var notice = '분위: 과거 낙찰 실적을 낮은 순으로 줄 세웠을 때의 위치입니다.'
            + ' 표본이 30건 미만이면 시·도 또는 업종 기준으로 넓혀 표시합니다.';
        var sample = numberOrNull(payload.sampleCount);
        if (payload.scope && payload.scope !== 'institution') {
            notice += ' 발주처 낙찰 실적이 부족해 ' + (scope || '업종') + ' 기준으로 표시합니다.';
        } else if (sample !== null && sample < 30) {
            notice += ' 표본이 30건 미만이라 참고용으로 표시합니다.';
        }
        setText('bid-quantile-notice-text', notice);
    }

    function updateLegend(payload) {
        var legend = document.getElementById('bid-quantile-legend');
        if (!legend) {
            return;
        }
        var theme = colors();
        var items = [];
        items.push(
            '<li class="flex items-center gap-1.5 whitespace-nowrap">'
            + '<span class="inline-block h-0.5 w-4 rounded-full" style="background:'
            + theme.curve + '"></span>과거 낙찰 실적 분위</li>'
        );
        if (numberOrNull(payload.bandLowRate) !== null && numberOrNull(payload.bandHighRate) !== null) {
            items.push(
                '<li class="flex items-center gap-1.5 whitespace-nowrap">'
                + '<span class="inline-block h-2.5 w-3 rounded-sm" style="background:'
                + theme.band + ';border:1px solid ' + theme.bandEdge + '"></span>'
                + '낙찰 가능 구간 25~75%</li>'
            );
        }
        if (numberOrNull(payload.aiRateLow) !== null && numberOrNull(payload.aiRateHigh) !== null) {
            items.push(
                '<li class="flex items-center gap-1.5 whitespace-nowrap">'
                + '<span class="inline-block h-2.5 w-3 rounded-sm" style="background:'
                + theme.errorBand + '"></span>AI 예측 오차 범위</li>'
            );
        }
        if (numberOrNull(payload.lowerBoundRate) !== null) {
            items.push(
                '<li class="flex items-center gap-1.5 whitespace-nowrap">'
                + '<span class="inline-block h-0.5 w-4" style="border-top:2px dashed '
                + theme.lwlt + '"></span>낙찰하한율</li>'
            );
        }
        var hasMine = numberOrNull(payload.myRate) !== null;
        var hasAi = numberOrNull(payload.aiRate) !== null;
        if (hasMine || hasAi) {
            var lineName = hasMine && hasAi
                ? '세로선: 내 추천 · AI 예측'
                : (hasMine ? '세로선: 내 추천' : '세로선: AI 예측');
            items.push(
                '<li class="flex items-center gap-1.5 whitespace-nowrap">'
                + '<span class="inline-block h-3 w-0.5" style="background:' + theme.mine
                + '"></span><span class="inline-block h-3 w-0.5" style="background:'
                + theme.ai + '"></span>' + lineName + '</li>'
            );
        }
        legend.innerHTML = items.join('');
    }

    function destroy() {
        if (chart) {
            chart.destroy();
            chart = null;
        }
    }

    function render(payload) {
        var container = document.getElementById(CONTAINER_ID);
        var canvas = document.getElementById(CANVAS_ID);
        if (!container || !canvas || !window.Chart || !payload) {
            destroy();
            return false;
        }
        var points = percentages(payload);
        if (points.length === 0) {
            destroy();
            return false;
        }
        lastPayload = payload;
        destroy();
        updateSummary(payload);
        updateLegend(payload);
        chart = buildChart(canvas, payload);
        if (!chart) {
            return false;
        }
        if (!observer) {
            observer = new MutationObserver(function () {
                if (!lastPayload) {
                    return;
                }
                destroy();
                updateSummary(lastPayload);
                updateLegend(lastPayload);
                chart = buildChart(canvas, lastPayload);
            });
            observer.observe(document.documentElement, {
                attributes: true,
                attributeFilter: ['class', 'data-theme']
            });
        }
        return true;
    }

    window.BidQuantileCurve = {
        render: render,
        destroy: destroy
    };
})();
