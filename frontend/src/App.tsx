import React, { useState, useEffect } from 'react';
import { processChatStream, buildChatRequestBody } from './chatStreamHandler';
import ScoreFormulaCard, {
  type ScoreTableField,
  type ScoreTableInputs,
} from './components/ScoreFormulaCard';
import {
  BIDS_EMPTY_MESSAGE,
  loadBids,
  loadCompareStats,
  loadStats,
  type BidNotice,
  type CompareStats,
  type DashboardStats,
} from './dashboardData';

interface PredictionResult extends Record<string, unknown> {
  model_version: string;
  predicted_price: number;
  predicted_rate: number;
  features_used?: unknown;
  extreme_prediction_warning?: boolean;
  wide_interval_warning?: boolean;
  lwlt_missing?: boolean;
  uncertainty_warning?: string | null;
  floor_applied?: boolean;
  floor_rate?: number | null;
  floor_notice?: string | null;
  floor_interval_notice?: string | null;
  floor_price_raised?: boolean;
  base_amount?: number | null;
  base_amount_is_public_basis?: boolean;
  base_amount_notice?: string | null;
  is_unit_price_basis?: boolean;
  comparison_amount?: number | null;
  comparison_source?: string | null;
  comparison_label?: string | null;
  unit_price_notice?: string | null;
  raw_prediction_rate?: number | null;
  raw_optimal_price?: number | null;
}

type BidWithBasisFields = BidNotice & {
  base_amount_source?: string | null;
  base_amount_is_public?: boolean;
  base_amount_field_label?: string;
  base_amount_is_unit_price?: boolean;
  base_amount_comparison_amount?: number | null;
  base_amount_comparison_source?: string | null;
  base_amount_unit_price_notice?: string | null;
};

const bidBasis = (bid: BidNotice): BidWithBasisFields => bid as BidWithBasisFields;

const baseAmountFieldLabel = (bid: BidNotice | null): string => {
  if (!bid) return '기준 금액';
  const basis = bidBasis(bid);
  if (basis.base_amount_field_label) return basis.base_amount_field_label;
  if (basis.base_amount_is_public) return '기초금액';
  if (basis.base_amount_source === 'budget') return '예산금액';
  if (basis.base_amount_source === 'estimated_price') return '추정가격';
  return '기준 금액';
};

const predictionBaseLabel = (prediction: PredictionResult): string => {
  if (prediction.base_amount_is_public_basis || prediction.base_amount_source === 'public_basis') {
    return '기초금액';
  }
  if (prediction.base_amount_source === 'budget') return '예산금액';
  if (prediction.base_amount_source === 'estimated_price') return '추정가격';
  return '기준 금액';
};

interface PredictionNotApplicableNotice {
  method_family: string;
  message: string;
}

const EXTREME_PREDICTION_WARNING_MESSAGE =
  '모델 예측이 경계값에 가까워 신뢰도가 낮습니다. 투찰가 결정에는 참고용으로만 사용하십시오.';

// 서버가 준 불확실성 경고를 화면 문구로 옮긴다. 경고가 없으면 빈 배열이다.
const predictionWarningMessages = (prediction: PredictionResult): string[] => {
  const messages: string[] = [];
  if (prediction.extreme_prediction_warning) messages.push(EXTREME_PREDICTION_WARNING_MESSAGE);
  if (prediction.uncertainty_warning) messages.push(prediction.uncertainty_warning);
  return messages;
};

const predictionWarningBadges = (prediction: PredictionResult): string[] => {
  const badges: string[] = [];
  if (prediction.wide_interval_warning) badges.push('예측 구간 넓음');
  if (prediction.lwlt_missing) badges.push('낙찰하한율 근거 부족');
  return badges;
};

const hasVisualizations = (vis: unknown): boolean => {
  if (!vis) return false;
  if (Array.isArray(vis)) return vis.length > 0;
  if (typeof vis === 'object') return Object.keys(vis).length > 0;
  return false;
};


interface HealthStatus {
  status: string;
  service: string;
  environment: string;
  framework: string;
  database: string;
  task_queue: string;
}

export default function App() {
  const [activeTab, setActiveTab] = useState<'dashboard' | 'prediction' | 'chatbot'>('dashboard');
  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [healthError, setHealthError] = useState<string>('');

  // 대시보드 실집계 (원본 bids/api/stats, api/compare-stats 대응)
  const [stats, setStats] = useState<DashboardStats | null>(null);
  const [compareStats, setCompareStats] = useState<CompareStats | null>(null);
  const [statsError, setStatsError] = useState<string>('');
  const [compareStatsError, setCompareStatsError] = useState<string>('');

  // 공고 목록 및 필터 상태
  const [bids, setBids] = useState<BidNotice[]>([]);
  const [categoryFilter, setCategoryFilter] = useState<string>('');
  const [searchQuery, setSearchQuery] = useState<string>('');
  const [isLoadingBids, setIsLoadingBids] = useState<boolean>(false);
  const [bidsError, setBidsError] = useState<string>('');

  // AI 예측 상태
  const [selectedBid, setSelectedBid] = useState<BidNotice | null>(null);
  const [presumedPrice, setPresumedPrice] = useState<number>(500000000);
  const [basePrice, setBasePrice] = useState<number>(495000000);
  const [categoryCode, setCategoryCode] = useState<string>('Thng');
  const [predictionResult, setPredictionResult] = useState<PredictionResult | null>(null);
  const [predictionNotApplicable, setPredictionNotApplicable] =
    useState<PredictionNotApplicableNotice | null>(null);
  const [isPredicting, setIsPredicting] = useState<boolean>(false);

  // 적격심사 배점표 값. 공고 데이터에 없어 사용자가 입력하며 기본값을 넣지 않는다.
  const [scoreTable, setScoreTable] = useState<ScoreTableInputs>({
    maxPriceScore: '',
    multiplier: '',
    passThreshold: '',
    nonPriceScore: '',
  });

  const handleScoreTableChange = (field: ScoreTableField, value: string) => {
    setScoreTable((prev) => ({ ...prev, [field]: value }));
  };

  // 챗봇 스트리밍 상태
  const [chatMessages, setChatMessages] = useState<{ role: 'user' | 'assistant'; text: string; docs?: unknown[]; visualizations?: unknown }[]>([]);
  const [chatInput, setChatInput] = useState<string>('');
  const [isStreaming, setIsStreaming] = useState<boolean>(false);
  const [currentStreamText, setCurrentStreamText] = useState<string>('');
  const [currentDocs, setCurrentDocs] = useState<unknown[]>([]);
  const [sessionKey, setSessionKey] = useState<string | null>(null);
  const [abortController, setAbortController] = useState<AbortController | null>(null);
  const [chatError, setChatError] = useState<{ message: string } | null>(null);
  const [lastChatQuestion, setLastChatQuestion] = useState<string>('');

  const refreshStats = async () => {
    const [statsResult, compareResult] = await Promise.all([loadStats(), loadCompareStats()]);
    setStats(statsResult.data);
    setStatsError(statsResult.error);
    setCompareStats(compareResult.data);
    setCompareStatsError(compareResult.error);
  };

  // 헬스체크, 대시보드 통계, 공고 목록 데이터 로드
  useEffect(() => {
    fetch('/api/v1/health')
      .then((res) => {
        if (!res.ok) throw new Error(`HTTP error! status: ${res.status}`);
        return res.json();
      })
      .then((data) => setHealth(data))
      .catch((err) => {
        // 연결 실패를 정상 상태로 위장하지 않는다. 실패는 실패로 표시한다.
        console.error('Health check error:', err);
        setHealth(null);
        setHealthError(String(err));
      });

    refreshStats();
    fetchBids();
  }, []);

  const fetchBids = async (cat: string = categoryFilter, search: string = searchQuery) => {
    setIsLoadingBids(true);
    setBidsError('');
    const result = await loadBids(cat, search);
    setBids(result.bids);
    setBidsError(result.error);
    setIsLoadingBids(false);
  };

  const handleCategoryChange = (cat: string) => {
    setCategoryFilter(cat);
    fetchBids(cat, searchQuery);
  };

  const handleSearchSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    fetchBids(categoryFilter, searchQuery);
  };

  // 공고 선택 후 AI 예측 탭으로 이동 및 자동 입력
  const handleSelectBidForPrediction = (bid: BidNotice) => {
    setSelectedBid(bid);
    // 기초금액이 미수집이면 원본과 동일하게 예측 기준 금액(prediction_reference_amount)으로 대체한다.
    const reference = bid.prediction_reference_amount ?? bid.base_amount ?? bid.presmpt_prce ?? 0;
    setPresumedPrice(bid.presmpt_prce || reference);
    setBasePrice(reference);
    setCategoryCode(bid.category);
    setActiveTab('prediction');
  };

  // AI 사투가 예측 실행
  const handlePredict = async () => {
    setIsPredicting(true);
    setPredictionNotApplicable(null);
    try {
      // 공고가 선택된 경우 원본 predict_price_api 경로를 쓴다.
      // 공고명/기관명이 전달돼야 quantum_leap 모델의 업종 판별과 지역 승수가 적용된다.
      if (selectedBid) {
        // 배점표 입력은 전부 선택값이다. 비어 있으면 요청에 넣지 않아 추측값이 서버로 가지 않게 한다.
        const scorePayload: Record<string, number> = {};
        const pushScore = (key: string, raw: string) => {
          const trimmed = raw.trim();
          if (trimmed === '') return;
          const value = Number(trimmed);
          if (Number.isFinite(value) && value > 0) scorePayload[key] = value;
        };
        pushScore('max_price_score', scoreTable.maxPriceScore);
        pushScore('multiplier', scoreTable.multiplier);
        pushScore('pass_threshold', scoreTable.passThreshold);
        pushScore('non_price_score', scoreTable.nonPriceScore);

        const res = await fetch('/api/v1/predictions/predict-price', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            bid_id: selectedBid.id,
            user_price: String(basePrice),
            ...scorePayload,
          }),
        });
        if (res.status === 422) {
          const errorBody = await res.json().catch(() => null);
          const detail = errorBody?.detail;
          if (
            detail &&
            typeof detail === 'object' &&
            detail.code === 'PREDICTION_NOT_APPLICABLE' &&
            typeof detail.method_family === 'string' &&
            typeof detail.message === 'string'
          ) {
            setPredictionNotApplicable({
              method_family: detail.method_family,
              message: detail.message,
            });
            setPredictionResult(null);
            return;
          }
        }
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        // 기존 표시 별칭을 유지하면서 score_verdict 등 전체 응답을 보관한다.
        setPredictionResult({
          ...data,
          model_version: data.model_name,
          predicted_price: data.optimal_price,
          predicted_rate: data.prediction_rate,
          confidence: data.confidence,
          message: data.message,
        });
        return;
      }

      const res = await fetch('/api/v1/predictions/predict', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          presumed_price: presumedPrice,
          base_price: basePrice,
          category_code: categoryCode,
        }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      setPredictionResult(await res.json());
    } catch (err) {
      console.error('Prediction error:', err);
      setPredictionResult(null);
    } finally {
      setIsPredicting(false);
    }
  };

  // 챗봇 SSE 스트리밍. 실패 문구는 원인(HTTP 상태/네트워크)을 구분해 적고,
  // 같은 질문을 다시 보내는 재시도 버튼을 붙인다.
  const sendChatQuestion = async (question: string) => {
    const userQ = question.trim();
    if (!userQ || isStreaming) return;
    setChatError(null);
    setLastChatQuestion(userQ);
    setChatMessages((prev) => [...prev, { role: 'user', text: userQ }]);
    setCurrentStreamText('');
    setCurrentDocs([]);
    setIsStreaming(true);

    const controller = new AbortController();
    setAbortController(controller);

    try {
      const res = await fetch('/api/v1/chatbot/chat/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(buildChatRequestBody(userQ, sessionKey)),
        signal: controller.signal,
      });

      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      if (!res.body) throw new Error('응답 본문 없음');

      const reader = res.body.getReader();

      await processChatStream(reader, {
        onStage: (stage, message) => {
          setCurrentStreamText(`[${stage}] ${message}...`);
        },
        onDocs: (docs) => {
          setCurrentDocs(docs);
        },
        onToken: (accumulated) => {
          setCurrentStreamText(accumulated);
        },
        onFinal: (answer, docs, visualizations, key) => {
          if (key) setSessionKey(key);
          setChatMessages((prev) => [
            ...prev,
            { role: 'assistant', text: answer, docs, visualizations }
          ]);
        },
        onError: (message, traceId) => {
          const safeMsg = message || '응답 생성에 실패했습니다.';
          setChatError({
            message: `${safeMsg}${traceId ? ` (추적 ID: ${traceId})` : ''} 잠시 후 다시 시도해 주세요.`,
          });
        },
        onAbort: () => {
          setChatMessages((prev) => [
            ...prev,
            { role: 'assistant', text: '사용자에 의해 중지되었습니다.' }
          ]);
        },
        onNetworkError: () => {
          setChatError({ message: '서버에 연결하지 못했습니다. 네트워크 상태를 확인한 뒤 다시 시도해 주세요.' });
        },
        onUnexpectedEnd: (accumulated) => {
          setChatError({
            message: accumulated
              ? `${accumulated} (응답이 완료되기 전에 연결이 끊겼습니다.)`
              : '응답이 예기치 않게 종료되었습니다. 잠시 후 다시 시도해 주세요.',
          });
        },
        onComplete: () => {
          setIsStreaming(false);
          setAbortController(null);
          setCurrentStreamText('');
          setCurrentDocs([]);
        }
      });
    } catch (err) {
      console.error('Chat request error:', err);
      if (!(err instanceof Error && err.name === 'AbortError')) {
        const detail = err instanceof Error ? err.message : '';
        if (detail.startsWith('HTTP ')) {
          setChatError({ message: `서버가 요청을 처리하지 못했습니다 (${detail}). 잠시 후 다시 시도해 주세요.` });
        } else if (detail === '응답 본문 없음') {
          setChatError({ message: '서버가 응답 본문을 보내지 않았습니다. 잠시 후 다시 시도해 주세요.' });
        } else {
          setChatError({ message: '서버에 연결하지 못했습니다. 네트워크 상태를 확인한 뒤 다시 시도해 주세요.' });
        }
      }
      setIsStreaming(false);
      setAbortController(null);
      setCurrentStreamText('');
      setCurrentDocs([]);
    }
  };

  const handleSendChat = async () => {
    const question = chatInput.trim();
    if (!question || isStreaming) return;
    setChatInput('');
    await sendChatQuestion(question);
  };

  const retryChat = () => {
    if (!lastChatQuestion || isStreaming) return;
    setChatError(null);
    void sendChatQuestion(lastChatQuestion);
  };

  const formatNumber = (value: number) => new Intl.NumberFormat('ko-KR').format(value ?? 0);

  // 값이 없는 것(NULL)과 0원을 구분한다. 미수집 컬럼을 0으로 보여주면 오해를 부른다.
  const formatAmountCell = (value: number | null | undefined) =>
    value === null || value === undefined ? '미수집' : `${formatNumber(Math.round(value))} 원`;

  const formatEok = (value: number) => {
    const amount = Number(value ?? 0);
    if (amount >= 1e12) return `${(amount / 1e12).toFixed(1)}조원`;
    if (amount >= 1e8) return `${(amount / 1e8).toFixed(0)}억원`;
    return `${formatNumber(amount)}원`;
  };

  const categoryNameMap: Record<string, string> = {
    Thng: '물품',
    Servc: '용역',
    Cnstwk: '공사',
    Frgcpt: '외자',
  };

  const predictionWarnings = predictionResult ? predictionWarningMessages(predictionResult) : [];
  const predictionWarningBadgeList = predictionResult
    ? predictionWarningBadges(predictionResult)
    : [];

  return (
    <div style={{ padding: '24px', maxWidth: '1280px', margin: '0 auto', fontFamily: 'system-ui, -apple-system, sans-serif' }}>
      {/* 상단 헤더 */}
      <header style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '24px', borderBottom: '1px solid #334155', paddingBottom: '16px' }}>
        <div>
          <h1 style={{ margin: 0, fontSize: '26px', color: '#0073E6' }}>
            refac_bid_box
          </h1>
          <p style={{ margin: '4px 0 0', color: '#94a3b8', fontSize: '14px' }}>
            조달청 입찰가 예측 &amp; 하이브리드 RAG 챗봇 MLOps 플랫폼 (원본 bid_box 1:1 매핑)
          </p>
        </div>

        {health ? (
          <div style={{ backgroundColor: '#1e293b', border: '1px solid #334155', borderRadius: '8px', padding: '8px 16px', fontSize: '12px', display: 'flex', gap: '16px' }}>
            <div><span style={{ color: '#4ade80' }}>●</span> {health.framework}</div>
            <div><span style={{ color: '#38bdf8' }}>DB:</span> {health.database}</div>
            <div><span style={{ color: '#a78bfa' }}>Queue:</span> {health.task_queue}</div>
          </div>
        ) : (
          <div style={{ backgroundColor: '#3f1d1d', border: '1px solid #7f1d1d', borderRadius: '8px', padding: '8px 16px', fontSize: '12px', color: '#fca5a5' }}>
            <span style={{ color: '#f87171' }}>●</span> 백엔드 연결 실패 {healthError && `(${healthError})`}
          </div>
        )}
      </header>

      {(statsError || compareStatsError) && (
        <div
          role="alert"
          style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '12px', backgroundColor: '#3f1d1d', border: '1px solid #7f1d1d', borderRadius: '8px', padding: '10px 16px', marginBottom: '24px', color: '#fca5a5', fontSize: '14px' }}
        >
          <span>{[statsError, compareStatsError].filter(Boolean).join(' ')}</span>
          <button
            type="button"
            onClick={refreshStats}
            style={{ backgroundColor: '#7f1d1d', color: '#fff', border: 'none', padding: '6px 12px', borderRadius: '8px', cursor: 'pointer', fontSize: '12px', fontWeight: 600 }}
          >
            다시 시도
          </button>
        </div>
      )}

      {/* 대시보드 통계 메트릭 카드 4종 (전부 실집계 API 값) */}
      <section style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: '16px', marginBottom: '24px' }}>
        <div style={{ backgroundColor: '#1e293b', border: '1px solid #334155', borderRadius: '12px', padding: '16px' }}>
          <div style={{ color: '#94a3b8', fontSize: '12px', fontWeight: 600 }}>수집된 입찰 공고</div>
          <div style={{ fontSize: '24px', fontWeight: 'bold', color: '#38bdf8', marginTop: '4px' }}>
            {compareStats ? `${formatNumber(compareStats.announce_count)} 건` : compareStatsError ? '집계 실패' : '집계 중...'}
          </div>
          <div style={{ fontSize: '12px', color: '#4ade80', marginTop: '4px' }}>bid_announcements 실집계</div>
        </div>

        <div style={{ backgroundColor: '#1e293b', border: '1px solid #334155', borderRadius: '12px', padding: '16px' }}>
          <div style={{ color: '#94a3b8', fontSize: '12px', fontWeight: 600 }}>낙찰 결과</div>
          <div style={{ fontSize: '24px', fontWeight: 'bold', color: '#4ade80', marginTop: '4px' }}>
            {stats ? `${formatNumber(stats.total_count)} 건` : statsError ? '집계 실패' : '집계 중...'}
          </div>
          <div style={{ fontSize: '12px', color: '#94a3b8', marginTop: '4px' }}>
            {stats ? stats.scope_label : 'bid_results'}
          </div>
        </div>

        <div style={{ backgroundColor: '#1e293b', border: '1px solid #334155', borderRadius: '12px', padding: '16px' }}>
          <div style={{ color: '#94a3b8', fontSize: '12px', fontWeight: 600 }}>평균 낙찰률</div>
          <div style={{ fontSize: '24px', fontWeight: 'bold', color: '#f59e0b', marginTop: '4px' }}>
            {stats ? `${stats.avg_rate} %` : statsError ? '집계 실패' : '집계 중...'}
          </div>
          <div style={{ fontSize: '12px', color: '#94a3b8', marginTop: '4px' }}>
            {stats ? `누적 낙찰액 ${formatEok(stats.total_amount)}` : 'sucsf_bid_rate 평균'}
          </div>
        </div>

        <div style={{ backgroundColor: '#1e293b', border: '1px solid #334155', borderRadius: '12px', padding: '16px' }}>
          <div style={{ color: '#94a3b8', fontSize: '12px', fontWeight: 600 }}>공고 대비 낙찰 매칭</div>
          <div style={{ fontSize: '24px', fontWeight: 'bold', color: '#a78bfa', marginTop: '4px' }}>
            {compareStats ? `${formatNumber(compareStats.matched_count)} 건` : compareStatsError ? '집계 실패' : '집계 중...'}
          </div>
          <div style={{ fontSize: '12px', color: '#94a3b8', marginTop: '4px' }}>최근 1년 공고번호 조인</div>
        </div>
      </section>

      {stats && (
        <section style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '16px', marginBottom: '24px' }}>
          <div style={{ backgroundColor: '#1e293b', border: '1px solid #334155', borderRadius: '12px', padding: '16px' }}>
            <div style={{ color: '#94a3b8', fontSize: '12px', fontWeight: 600, marginBottom: '10px' }}>
              수요기관 TOP 5 (최근 1년 낙찰액)
            </div>
            {stats.by_agency.slice(0, 5).map((row) => (
              <div key={row.name} style={{ display: 'flex', justifyContent: 'space-between', fontSize: '12px', padding: '4px 0', borderBottom: '1px solid #263449' }}>
                <span style={{ color: '#e2e8f0' }}>{row.name}</span>
                <span style={{ color: '#38bdf8' }}>{formatEok(row.total_amt)} / {formatNumber(row.count)}건</span>
              </div>
            ))}
          </div>

          <div style={{ backgroundColor: '#1e293b', border: '1px solid #334155', borderRadius: '12px', padding: '16px' }}>
            <div style={{ color: '#94a3b8', fontSize: '12px', fontWeight: 600, marginBottom: '10px' }}>
              월별 낙찰 건수 (최근 1년)
            </div>
            <div style={{ display: 'flex', alignItems: 'flex-end', gap: '6px', height: '120px' }}>
              {stats.by_month.map((row) => {
                const max = Math.max(...stats.by_month.map((m) => m.count), 1);
                return (
                  <div key={row.month} style={{ flex: 1, display: 'flex', flexDirection: 'column', alignItems: 'center', gap: '4px' }}>
                    <div style={{ fontSize: '12px', color: '#64748b' }}>{formatNumber(row.count)}</div>
                    <div style={{ width: '100%', height: `${(row.count / max) * 90}px`, backgroundColor: '#38bdf8', borderRadius: '4px 4px 0 0' }} />
                    <div style={{ fontSize: '12px', color: '#64748b' }}>{row.month.slice(2)}</div>
                  </div>
                );
              })}
            </div>
          </div>
        </section>
      )}

      {/* 네비게이션 탭 */}
      <nav style={{ display: 'flex', gap: '8px', marginBottom: '20px', borderBottom: '1px solid #334155', paddingBottom: '12px' }}>
        <button
          onClick={() => setActiveTab('dashboard')}
          style={{
            backgroundColor: activeTab === 'dashboard' ? '#2563eb' : 'transparent',
            color: activeTab === 'dashboard' ? '#fff' : '#94a3b8',
            border: 'none',
            padding: '10px 20px',
            borderRadius: '8px',
            cursor: 'pointer',
            fontWeight: 600,
            fontSize: '14px',
          }}
        >
          입찰 공고 대시보드
        </button>

        <button
          onClick={() => setActiveTab('prediction')}
          style={{
            backgroundColor: activeTab === 'prediction' ? '#2563eb' : 'transparent',
            color: activeTab === 'prediction' ? '#fff' : '#94a3b8',
            border: 'none',
            padding: '10px 20px',
            borderRadius: '8px',
            cursor: 'pointer',
            fontWeight: 600,
            fontSize: '14px',
          }}
        >
          AI 낙찰가 예측 시뮬레이터
        </button>

        <button
          onClick={() => setActiveTab('chatbot')}
          style={{
            backgroundColor: activeTab === 'chatbot' ? '#2563eb' : 'transparent',
            color: activeTab === 'chatbot' ? '#fff' : '#94a3b8',
            border: 'none',
            padding: '10px 20px',
            borderRadius: '8px',
            cursor: 'pointer',
            fontWeight: 600,
            fontSize: '14px',
          }}
        >
          하이브리드 RAG 챗봇 (SSE 실시간)
        </button>
      </nav>

      {/* 탭 1: 입찰 공고 대시보드 */}
      {activeTab === 'dashboard' && (
        <section style={{ backgroundColor: '#1e293b', borderRadius: '12px', border: '1px solid #334155', padding: '24px' }}>
          {/* 필터 및 검색 컨트롤 */}
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '20px', flexWrap: 'wrap', gap: '12px' }}>
            <div style={{ display: 'flex', gap: '8px' }}>
              <button
                onClick={() => handleCategoryChange('')}
                style={{
                  backgroundColor: categoryFilter === '' ? '#38bdf8' : '#0f172a',
                  color: categoryFilter === '' ? '#0f172a' : '#94a3b8',
                  border: '1px solid #334155',
                  padding: '6px 14px',
                  borderRadius: '8px',
                  cursor: 'pointer',
                  fontWeight: 600,
                  fontSize: '14px',
                }}
              >
                전체
              </button>
              <button
                onClick={() => handleCategoryChange('Thng')}
                style={{
                  backgroundColor: categoryFilter === 'Thng' ? '#38bdf8' : '#0f172a',
                  color: categoryFilter === 'Thng' ? '#0f172a' : '#94a3b8',
                  border: '1px solid #334155',
                  padding: '6px 14px',
                  borderRadius: '8px',
                  cursor: 'pointer',
                  fontWeight: 600,
                  fontSize: '14px',
                }}
              >
                물품 (Thng)
              </button>
              <button
                onClick={() => handleCategoryChange('Servc')}
                style={{
                  backgroundColor: categoryFilter === 'Servc' ? '#38bdf8' : '#0f172a',
                  color: categoryFilter === 'Servc' ? '#0f172a' : '#94a3b8',
                  border: '1px solid #334155',
                  padding: '6px 14px',
                  borderRadius: '8px',
                  cursor: 'pointer',
                  fontWeight: 600,
                  fontSize: '14px',
                }}
              >
                용역 (Servc)
              </button>
              <button
                onClick={() => handleCategoryChange('Cnstwk')}
                style={{
                  backgroundColor: categoryFilter === 'Cnstwk' ? '#38bdf8' : '#0f172a',
                  color: categoryFilter === 'Cnstwk' ? '#0f172a' : '#94a3b8',
                  border: '1px solid #334155',
                  padding: '6px 14px',
                  borderRadius: '8px',
                  cursor: 'pointer',
                  fontWeight: 600,
                  fontSize: '14px',
                }}
              >
                공사 (Cnstwk)
              </button>
            </div>

            <form onSubmit={handleSearchSubmit} style={{ display: 'flex', gap: '8px' }}>
              <input
                type="text"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="공고명 또는 수요기관명 검색..."
                style={{ padding: '8px 12px', backgroundColor: '#0f172a', border: '1px solid #334155', color: '#fff', borderRadius: '8px', fontSize: '14px', width: '240px' }}
              />
              <button type="submit" style={{ backgroundColor: '#2563eb', color: '#fff', border: 'none', padding: '8px 16px', borderRadius: '8px', cursor: 'pointer', fontSize: '14px', fontWeight: 600 }}>
                검색
              </button>
            </form>
          </div>

          {/* 공고 데이터 테이블 */}
          <div style={{ overflowX: 'auto' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '14px', textAlign: 'left' }}>
              <thead>
                <tr style={{ backgroundColor: '#0f172a', borderBottom: '1px solid #334155', color: '#94a3b8' }}>
                  <th style={{ padding: '12px' }}>입찰공고번호</th>
                  <th style={{ padding: '12px' }}>업무구분</th>
                  <th style={{ padding: '12px' }}>입찰공고명</th>
                  <th style={{ padding: '12px' }}>수요기관명</th>
                  <th style={{ padding: '12px', textAlign: 'right' }}>추정가격 (presmpt_prce)</th>
                  <th style={{ padding: '12px', textAlign: 'right' }}>기준 금액</th>
                  <th style={{ padding: '12px', textAlign: 'center' }}>AI 사투가 예측</th>
                </tr>
              </thead>
              <tbody>
                {isLoadingBids ? (
                  <tr>
                    <td colSpan={7} style={{ padding: '32px', textAlign: 'center', color: '#94a3b8' }}>
                      bid_announcements 데이터를 로딩 중입니다...
                    </td>
                  </tr>
                ) : bidsError ? (
                  <tr>
                    <td colSpan={7} style={{ padding: '32px', textAlign: 'center', color: '#fca5a5' }}>
                      <span>{bidsError}</span>
                      <button
                        type="button"
                        onClick={() => fetchBids()}
                        style={{ marginLeft: '12px', backgroundColor: '#7f1d1d', color: '#fff', border: 'none', padding: '6px 12px', borderRadius: '8px', cursor: 'pointer', fontSize: '12px', fontWeight: 600 }}
                      >
                        다시 시도
                      </button>
                    </td>
                  </tr>
                ) : bids.length === 0 ? (
                  <tr>
                    <td colSpan={7} style={{ padding: '32px', textAlign: 'center', color: '#94a3b8' }}>
                      {BIDS_EMPTY_MESSAGE}
                    </td>
                  </tr>
                ) : (
                  bids.map((bid) => (
                    <tr key={bid.id} style={{ borderBottom: '1px solid #334155' }}>
                      <td style={{ padding: '12px', color: '#38bdf8', fontFamily: 'monospace' }}>{bid.bid_ntce_no}</td>
                      <td style={{ padding: '12px' }}>
                        <span
                          style={{
                            padding: '2px 8px',
                            borderRadius: '4px',
                            fontSize: '12px',
                            fontWeight: 600,
                            backgroundColor: bid.category === 'Thng' ? '#1e1b4b' : bid.category === 'Servc' ? '#064e3b' : '#451a03',
                            color: bid.category === 'Thng' ? '#818cf8' : bid.category === 'Servc' ? '#34d399' : '#fb923c',
                            border: `1px solid ${bid.category === 'Thng' ? '#4338ca' : bid.category === 'Servc' ? '#059669' : '#b45309'}`,
                          }}
                        >
                          {categoryNameMap[bid.category] || bid.category}
                        </span>
                      </td>
                      <td style={{ padding: '12px', color: '#f8fafc', fontWeight: 500 }}>{bid.bid_ntce_nm}</td>
                      <td style={{ padding: '12px', color: '#cbd5e1' }}>{bid.dminstt_nm}</td>
                      <td style={{ padding: '12px', textAlign: 'right', color: '#cbd5e1' }}>{formatAmountCell(bid.presmpt_prce)}</td>
                      <td style={{ padding: '12px', textAlign: 'right', color: '#38bdf8', fontWeight: 600 }}>
                        <div>{formatAmountCell(bid.prediction_reference_amount ?? bid.base_amount)}</div>
                        <div style={{ color: '#94a3b8', fontSize: '11px', fontWeight: 400 }}>{baseAmountFieldLabel(bid)}</div>
                        {bidBasis(bid).base_amount_is_unit_price && bidBasis(bid).base_amount_unit_price_notice && (
                          <div style={{ color: '#fbbf24', fontSize: '11px', fontWeight: 400, maxWidth: '220px', marginLeft: 'auto' }}>
                            {bidBasis(bid).base_amount_unit_price_notice}
                            {bidBasis(bid).base_amount_comparison_amount != null && (
                              <> {bidBasis(bid).base_amount_comparison_source === 'estimated_price' ? '추정가격' : '예산금액'} {formatNumber(bidBasis(bid).base_amount_comparison_amount as number)} 원</>
                            )}
                          </div>
                        )}
                      </td>
                      <td style={{ padding: '12px', textAlign: 'center' }}>
                        <button
                          onClick={() => handleSelectBidForPrediction(bid)}
                          style={{ backgroundColor: '#10b981', color: '#fff', border: 'none', padding: '6px 12px', borderRadius: '4px', cursor: 'pointer', fontSize: '12px', fontWeight: 600 }}
                        >
                          예측하기
                        </button>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {/* 탭 2: AI 낙찰가 예측 시뮬레이터 */}
      {activeTab === 'prediction' && (
        <section style={{ backgroundColor: '#1e293b', borderRadius: '12px', border: '1px solid #334155', padding: '24px' }}>
          <h2 style={{ marginTop: 0, fontSize: '20px' }}>AI 최적 사투가 예측 시뮬레이터</h2>
          <p style={{ color: '#94a3b8', fontSize: '14px' }}>
            Single Source of Truth (<code style={{ color: '#38bdf8' }}>src/ml/features.py</code>) 52차원 단일 특징 산출 연동
          </p>

          {selectedBid && (
            <div style={{ backgroundColor: '#0f172a', padding: '12px 16px', borderRadius: '8px', border: '1px solid #38bdf8', marginBottom: '20px', fontSize: '14px' }}>
              <span style={{ color: '#38bdf8', fontWeight: 600 }}>선택된 공고:</span> {selectedBid.bid_ntce_nm} ({selectedBid.bid_ntce_no}) — <strong style={{ color: '#4ade80' }}>{selectedBid.dminstt_nm}</strong>
            </div>
          )}

          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '24px' }}>
            <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
              <div>
                <label style={{ display: 'block', marginBottom: '6px', color: '#cbd5e1', fontSize: '14px' }}>추정가격 presmpt_prce (원)</label>
                <input
                  type="number"
                  value={presumedPrice}
                  onChange={(e) => setPresumedPrice(Number(e.target.value))}
                  style={{ width: '100%', padding: '10px', backgroundColor: '#0f172a', border: '1px solid #334155', color: '#fff', borderRadius: '8px' }}
                />
              </div>

              <div>
                <label style={{ display: 'block', marginBottom: '6px', color: '#cbd5e1', fontSize: '14px' }}>{baseAmountFieldLabel(selectedBid)} (원)</label>
                <input
                  type="number"
                  value={basePrice}
                  onChange={(e) => setBasePrice(Number(e.target.value))}
                  style={{ width: '100%', padding: '10px', backgroundColor: '#0f172a', border: '1px solid #334155', color: '#fff', borderRadius: '8px' }}
                />
              </div>

              <div>
                <label style={{ display: 'block', marginBottom: '6px', color: '#cbd5e1', fontSize: '14px' }}>업무구분 category</label>
                <select
                  value={categoryCode}
                  onChange={(e) => setCategoryCode(e.target.value)}
                  style={{ width: '100%', padding: '10px', backgroundColor: '#0f172a', border: '1px solid #334155', color: '#fff', borderRadius: '8px' }}
                >
                  <option value="Thng">물품 (Thng)</option>
                  <option value="Servc">용역 (Servc)</option>
                  <option value="Cnstwk">공사 (Cnstwk)</option>
                  <option value="Frgcpt">외자 (Frgcpt)</option>
                </select>
              </div>

              <button
                onClick={handlePredict}
                disabled={isPredicting}
                style={{ backgroundColor: '#10b981', color: '#fff', border: 'none', padding: '12px', borderRadius: '8px', cursor: 'pointer', fontWeight: 600, fontSize: '14px', marginTop: '8px' }}
              >
                {isPredicting ? 'AI 최적 사투가 계산 중...' : 'AI 최적 사투가 예측 실행'}
              </button>
            </div>

            {/* 예측 결과 표시 창 */}
            <div>
              {predictionNotApplicable ? (
                <div id="prediction-not-applicable" style={{ backgroundColor: '#0f172a', padding: '20px', borderRadius: '12px', border: '1px solid #38bdf8' }}>
                  <div style={{ color: '#94a3b8', fontSize: '12px' }}>낙찰방법 유형</div>
                  <div style={{ fontSize: '22px', fontWeight: 'bold', color: '#38bdf8', marginTop: '4px' }}>
                    {predictionNotApplicable.method_family}
                  </div>
                  <p style={{ margin: '12px 0 0', fontSize: '14px', lineHeight: 1.6, color: '#e2e8f0' }}>
                    {predictionNotApplicable.message}
                  </p>
                  <p style={{ margin: '8px 0 0', fontSize: '12px', lineHeight: 1.6, color: '#94a3b8' }}>
                    이 유형은 AI 예측가와 낙찰률을 산출하지 않습니다.
                  </p>
                </div>
              ) : predictionResult ? (
                <div style={{ backgroundColor: '#0f172a', padding: '20px', borderRadius: '12px', border: '1px solid #10b981' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px' }}>
                    <h3 style={{ margin: 0, color: '#10b981', fontSize: '16px' }}>AI 최적 사투가 산출 결과</h3>
                    <span style={{ fontSize: '12px', backgroundColor: '#064e3b', color: '#34d399', padding: '2px 8px', borderRadius: '4px' }}>
                      {predictionResult.model_version}
                    </span>
                  </div>

                  <div style={{ marginBottom: '16px', paddingBottom: '16px', borderBottom: '1px solid #334155' }}>
                    <div style={{ color: '#94a3b8', fontSize: '12px' }}>AI 추천 최적 사투가</div>
                    <div style={{ fontSize: '28px', fontWeight: 'bold', color: '#38bdf8', marginTop: '4px' }}>
                      {Math.round(predictionResult.predicted_price).toLocaleString()} 원
                      <span style={{ fontSize: '12px', fontWeight: 500, color: '#94a3b8', marginLeft: '8px' }}>
                        ({predictionBaseLabel(predictionResult)} 기준)
                      </span>
                    </div>
                    {predictionResult.unit_price_notice && (
                      <p style={{ margin: '8px 0 0', fontSize: '12px', lineHeight: 1.6, color: '#fbbf24' }}>
                        {predictionResult.unit_price_notice}
                        {predictionResult.comparison_amount != null && (
                          <> {predictionResult.comparison_source === 'estimated_price' ? '추정가격' : '예산금액'} {formatNumber(predictionResult.comparison_amount)} 원</>
                        )}
                      </p>
                    )}
                    {predictionResult.base_amount_notice && (
                      <p style={{ margin: '6px 0 0', fontSize: '12px', lineHeight: 1.6, color: '#94a3b8' }}>
                        {predictionResult.base_amount_notice}
                      </p>
                    )}
                  </div>

                  <div style={{ marginBottom: '16px', paddingBottom: '16px', borderBottom: '1px solid #334155' }}>
                    <div style={{ color: '#94a3b8', fontSize: '12px' }}>AI 예측 투찰률</div>
                    <div style={{ fontSize: '22px', fontWeight: 'bold', color: '#4ade80', marginTop: '4px' }}>
                      {(predictionResult.floor_applied ? predictionResult.predicted_rate.toFixed(3) : predictionResult.predicted_rate.toFixed(4))} %
                    </div>
                    {predictionResult.floor_interval_notice && (
                      <p style={{ margin: '6px 0 0', fontSize: '12px', fontWeight: 400, lineHeight: 1.6, color: '#94a3b8' }}>
                        {predictionResult.floor_interval_notice}
                      </p>
                    )}
                  </div>

                  {predictionResult.floor_notice && (
                    <div style={{ marginBottom: '16px', padding: '12px', borderRadius: '8px', border: '1px solid #b45309', backgroundColor: '#451a03' }}>
                      <div style={{ color: '#fbbf24', fontSize: '12px', fontWeight: 700, marginBottom: '6px' }}>
                        낙찰하한율 하한 적용
                      </div>
                      <p style={{ margin: 0, fontSize: '12px', lineHeight: 1.6, color: '#fde68a' }}>
                        {predictionResult.floor_notice}
                      </p>
                      {predictionResult.floor_applied
                        && predictionResult.raw_prediction_rate != null
                        && predictionResult.raw_optimal_price != null && (
                        <p style={{ margin: '4px 0 0', fontSize: '12px', lineHeight: 1.6, color: '#fcd34d' }}>
                          모델 원래 계산값: {predictionResult.raw_prediction_rate}% / {Math.round(predictionResult.raw_optimal_price).toLocaleString()} 원
                        </p>
                      )}
                    </div>
                  )}

                  {(predictionWarnings.length > 0 || predictionWarningBadgeList.length > 0) && (
                    <div style={{ marginBottom: '16px', padding: '12px', borderRadius: '8px', border: '1px solid #b45309', backgroundColor: '#451a03' }}>
                      <div style={{ color: '#fbbf24', fontSize: '12px', fontWeight: 700, marginBottom: '6px' }}>
                        예측 신뢰도 주의
                      </div>
                      {predictionWarningBadgeList.length > 0 && (
                        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px', marginBottom: '6px' }}>
                          {predictionWarningBadgeList.map((badge) => (
                            <span key={badge} style={{ border: '1px solid #b45309', borderRadius: '4px', padding: '1px 6px', fontSize: '12px', color: '#fbbf24', backgroundColor: '#78350f' }}>
                              {badge}
                            </span>
                          ))}
                        </div>
                      )}
                      {predictionWarnings.map((warning) => (
                        <p key={warning} style={{ margin: '2px 0', fontSize: '12px', lineHeight: 1.6, color: '#fde68a' }}>
                          {warning}
                        </p>
                      ))}
                    </div>
                  )}
                </div>
              ) : (
                <div style={{ backgroundColor: '#0f172a', padding: '32px', borderRadius: '12px', border: '1px dashed #334155', textAlign: 'center', color: '#64748b', height: '100%', display: 'flex', flexDirection: 'column', justifyContent: 'center' }}>
                  좌측 공고 정보 입력 후 'AI 최적 사투가 예측 실행'을 누르시면 LightGBM/CatBoost Champion 모델 기반 추론 결과가 시각화됩니다.
                </div>
              )}
            </div>
          </div>

          {/* 정량평가 산식 및 점수 판정 카드 */}
          {!predictionNotApplicable && (
            <ScoreFormulaCard
              prediction={predictionResult}
              scoreTable={scoreTable}
              onChange={handleScoreTableChange}
              onRecalculate={handlePredict}
              isRecalculating={isPredicting}
              bidId={selectedBid?.id ?? null}
            />
          )}
        </section>
      )}

      {/* 탭 3: 하이브리드 RAG 챗봇 */}
      {activeTab === 'chatbot' && (
        <section style={{ backgroundColor: '#1e293b', borderRadius: '12px', border: '1px solid #334155', padding: '24px' }}>
          <h2 style={{ marginTop: 0, fontSize: '20px' }}>하이브리드 RAG 챗봇 (Ollama gemma4:e4b + ChromaDB)</h2>
          <p style={{ color: '#94a3b8', fontSize: '14px', marginBottom: '20px' }}>
            ChromaDB 공공조달 지식베이스 비동기 검색 및 실시간 SSE 토큰 스트리밍
          </p>

          {/* 대화 내역 창 */}
          <div style={{ backgroundColor: '#0f172a', border: '1px solid #334155', borderRadius: '8px', padding: '16px', height: '360px', overflowY: 'auto', marginBottom: '16px', display: 'flex', flexDirection: 'column', gap: '12px' }}>
            {chatMessages.length === 0 && !currentStreamText && (
              <div style={{ textAlign: 'center', color: '#64748b', margin: 'auto' }}>
                공공조달 적격심사 세부기준, 낙찰 확률, 법률 조항 등을 질문해 보세요.
              </div>
            )}

            {chatMessages.map((msg, idx) => (
              <div key={idx} style={{ alignSelf: msg.role === 'user' ? 'flex-end' : 'flex-start', maxWidth: '80%' }}>
                <div
                  style={{
                    backgroundColor: msg.role === 'user' ? '#2563eb' : '#1e293b',
                    color: '#fff',
                    padding: '10px 14px',
                    borderRadius: '12px',
                    border: msg.role === 'assistant' ? '1px solid #334155' : 'none',
                    fontSize: '14px',
                    lineHeight: 1.5,
                  }}
                >
                  {msg.text}
                  {hasVisualizations(msg.visualizations) && (
                    <div style={{ marginTop: '8px', padding: '8px', backgroundColor: '#0f172a', borderRadius: '4px', fontSize: '12px', overflowX: 'auto', border: '1px dashed #4ade80' }}>
                      <div style={{ color: '#4ade80', marginBottom: '4px', fontWeight: 600 }}>차트 데이터</div>
                      <pre style={{ margin: 0, whiteSpace: 'pre-wrap' }}>{JSON.stringify(msg.visualizations, null, 2)}</pre>
                    </div>
                  )}
                </div>
              </div>
            ))}

            {/* 실패 안내와 재시도. 원인과 다음 행동을 함께 보여 준다. */}
            {chatError && (
              <div
                role="alert"
                style={{ alignSelf: 'flex-start', maxWidth: '80%', backgroundColor: '#450a0a', border: '1px solid #7f1d1d', borderRadius: '12px', padding: '10px 14px', color: '#fecaca', fontSize: '14px', lineHeight: 1.5 }}
              >
                <div style={{ fontWeight: 600 }}>답변을 받지 못했습니다</div>
                <div style={{ marginTop: '4px' }}>{chatError.message}</div>
                <button
                  type="button"
                  onClick={retryChat}
                  style={{ marginTop: '8px', backgroundColor: '#991b1b', color: '#fff', border: '1px solid #b91c1c', padding: '6px 12px', borderRadius: '8px', cursor: 'pointer', fontSize: '13px', fontWeight: 600 }}
                >
                  다시 시도
                </button>
              </div>
            )}

            {/* 스트리밍 중인 답변 */}
            {isStreaming && (
              <div style={{ alignSelf: 'flex-start', maxWidth: '80%' }}>
                {currentDocs.length > 0 && (
                  <div style={{ marginBottom: '6px', fontSize: '12px', color: '#a78bfa' }}>
                    참조 문서 {currentDocs.length}건 검색 완료
                  </div>
                )}
                <div style={{ backgroundColor: '#1e293b', border: '1px solid #38bdf8', color: '#fff', padding: '10px 14px', borderRadius: '12px', fontSize: '14px', lineHeight: 1.5 }}>
                  {currentStreamText || '지식베이스 검색 및 스트리밍 답변 생성 중...'}
                  <span style={{ color: '#38bdf8', animation: 'blink 1s infinite' }}> |</span>
                </div>
              </div>
            )}
          </div>

          <div style={{ display: 'flex', gap: '8px' }}>
            <input
              type="text"
              value={chatInput}
              onChange={(e) => setChatInput(e.target.value)}
              onKeyDown={(e) => e.key === 'Enter' && handleSendChat()}
              placeholder="예: 정량점수가 1점 모자라면 투찰률을 얼마나 올려야 하나요?"
              style={{ flex: 1, padding: '12px', backgroundColor: '#0f172a', border: '1px solid #334155', color: '#fff', borderRadius: '8px', fontSize: '14px' }}
            />
            {isStreaming ? (
              <button
                onClick={() => abortController?.abort()}
                style={{ backgroundColor: '#ef4444', color: '#fff', border: 'none', padding: '0 24px', borderRadius: '8px', cursor: 'pointer', fontWeight: 600, fontSize: '14px' }}
              >
                중지
              </button>
            ) : (
              <button
                onClick={handleSendChat}
                style={{ backgroundColor: '#6366f1', color: '#fff', border: 'none', padding: '0 24px', borderRadius: '8px', cursor: 'pointer', fontWeight: 600, fontSize: '14px' }}
              >
                전송
              </button>
            )}
          </div>
        </section>
      )}
    </div>
  );
}
