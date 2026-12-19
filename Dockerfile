FROM python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34 AS builder

ENV VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /app

# 컴파일러와 패키지 관리 도구는 의존성 빌드가 끝난 스테이지에만 둡니다.
# venv 는 --without-pip 으로 만듭니다. 설치는 uv 가 수행하므로 대상 venv 에
# pip, setuptools, wheel 이 필요하지 않고, 그 세 패키지가 런타임 이미지까지
# 따라가면 빌드 잔재가 취약점으로 남습니다. 2026-09-04 Trivy 가 검출한
# CVE-2026-23949(setuptools 가 벤더링한 jaraco.context)와 CVE-2026-24049(wheel)
# 가 그 경로였습니다.
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    curl \
    git \
    && python -m venv --without-pip "$VIRTUAL_ENV" \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.12.5@sha256:e85be844203885286c60ffad8a858d48afb6c5a5c237ca0e67f12e74b8f174b1 /uv /bin/uv
COPY pyproject.toml uv.lock ./

# uv.lock 에서 운영 의존성만 설치하여 빌드 시점의 재해석을 막습니다.
RUN uv export --frozen --no-default-groups --no-emit-project --format requirements.txt -o /tmp/requirements.txt \
    && uv pip install --python "$VIRTUAL_ENV/bin/python" -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt

COPY . /app/
# OCR 인식 모델은 실행 중에 내려받지 않습니다. 빌드 시점에 고정 URL 에서 받아
# sha256 을 대조해 이미지에 넣고, 런타임은 이 파일만 읽습니다.
# /app/data/ocr_models 가 아니라 /opt 에 두는 이유는 compose 가 ./data 를
# /app/data 로 덮어써서, 컨테이너 안에 구운 모델이 가려지기 때문입니다.
RUN python3 scripts/fetch_ocr_models.py --dest /opt/ocr_models
RUN uv pip install --python "$VIRTUAL_ENV/bin/python" --no-deps -e .

FROM python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34 AS runtime

# OCR 인식 모델 위치입니다. compose 가 /app/data 를 덮어써도 모델이 남도록
# 빌드 단계에서 구운 경로를 씁니다. 개발 장비 기본값은 data/ocr_models 입니다.
ENV VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    HOME=/tmp \
    DOCUMENT_OCR_MODEL_DIR=/opt/ocr_models

WORKDIR /app

# LightGBM 은 OpenMP 런타임을 동적으로 링크합니다. 빌더 스테이지에만 있고
# 런타임에는 없어서 2026-09-03 에 v25, v13_hybrid, quantum_leap_v25_pro,
# servc_institution_v1 네 모델이 전부 libgomp.so.1 없음으로 로드에 실패했습니다.
# 공고 상세 화면에 SSH 모델 하나만 뜨던 원인입니다.
#
# gzip, libsqlite3-0 은 Debian 보안 수정(CVE-2026-41992, CVE-2026-11822, CVE-2026-11824)이
# 베이스 이미지보다 먼저 나와 공급망 검사가 막혔습니다(2026-09-13). 버전을 박으면 다음 보안
# 갱신 때 이전 버전이 저장소에서 빠져 빌드가 깨지므로 대상 패키지만 지정해 올립니다.
# openssl 계열(CVE-2026-75804, CVE-2026-84782), libpcre2-8-0, perl-base 도 같은 이유로
# 2026-10-02 에 추가했습니다.
# apt·libapt-pkg7.0(CVE-2026-109518, 3.0.3 -> 3.0.4 stable-security)은 2026-11-06 에 추가했습니다.
# zlib1g(CVE-2026-76844, CVE-2026-85091, deb13u1 trixie-security)는 2026-11-09 에 추가했습니다.
# libzstd1(CVE-2026-124851, Zstandard 1.6.0)은 2026-11-26 에 추가했습니다.
# passwd·login.defs(shadow, CVE-2026-150246, 4.17.4-2 -> 4.17.5-0+deb13u1 trixie-security)는
# 2026-12-19 에 추가했습니다. 수정판이 Debian 보안 저장소에 먼저 나와 베이스 이미지에 취약판이 남습니다.
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgomp1 \
    && apt-get install -y --no-install-recommends --only-upgrade \
    gzip \
    libsqlite3-0 \
    libpcre2-8-0 \
    libssl3t64 \
    openssl \
    apt \
    libapt-pkg7.0 \
    openssl-provider-legacy \
    perl-base \
    zlib1g \
    libzstd1 \
    libc6 \
    libc-bin \
    passwd \
    login.defs \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /opt/venv /opt/venv
COPY --from=builder /app /app
COPY --from=builder /opt/ocr_models /opt/ocr_models

# 런타임 진입점은 uvicorn 하나이며 컨테이너 안에서 패키지를 설치하지 않습니다.
# 베이스 이미지의 시스템 python 에 남아 있는 빌드 도구를 제거해 공급망 검사가
# 검출할 표면을 없앱니다. venv 쪽은 --without-pip 으로 이미 비어 있습니다.
RUN rm -rf /usr/local/lib/python3.11/site-packages/pip \
    /usr/local/lib/python3.11/site-packages/pip-*.dist-info \
    /usr/local/lib/python3.11/site-packages/setuptools \
    /usr/local/lib/python3.11/site-packages/setuptools-*.dist-info \
    /usr/local/lib/python3.11/site-packages/pkg_resources \
    /usr/local/lib/python3.11/site-packages/wheel \
    /usr/local/lib/python3.11/site-packages/wheel-*.dist-info \
    /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.11 \
    /usr/local/bin/wheel

# 운영 프로세스는 고정 UID의 비-root 계정으로 실행합니다. Compose의 bind
# mount도 같은 UID를 사용하므로 모델·데이터 읽기 권한이 일관됩니다.
# /opt/ocr_models 는 빌드 단계에서 root 로 구웠으므로 OCR 읽기 권한을 함께 넘깁니다.
RUN groupadd --gid 1000 app \
    && useradd --uid 1000 --gid 1000 --create-home --home-dir /home/app --shell /usr/sbin/nologin app \
    && chown -R 1000:1000 /app /home/app /opt/ocr_models

USER 1000:1000

EXPOSE 8000

CMD ["python3", "-m", "uvicorn", "src.app.main:app", "--host", "0.0.0.0", "--port", "8000"]

# 정기 백업 전용 스테이지. mysqldump/mysql 클라이언트가 필요하며
# 런타임 스테이지는 그대로 두어 앱 이미지를 가볍게 유지합니다.
FROM runtime AS backup

USER root

RUN apt-get update && apt-get install -y --no-install-recommends \
    default-mysql-client \
    && rm -rf /var/lib/apt/lists/*

USER 1000:1000
