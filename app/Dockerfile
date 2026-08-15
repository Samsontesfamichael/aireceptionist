FROM python:3.10-slim AS builder

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    autoconf \
    automake \
    libtool \
    pkg-config \
    libasound2-dev \
    libssl-dev \
    libcurl4-openssl-dev \
    git \
    wget \
    swig \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build

# Build PJSIP and pjsua2 from source
RUN wget -q https://github.com/pjsip/pjproject/archive/refs/tags/2.12.tar.gz -O pjproject.tar.gz \
    && tar xzf pjproject.tar.gz \
    && cd pjproject-2.12 \
    && ./configure --disable-sound --disable-video --enable-shared \
    && make dep \
    && make -j$(nproc) \
    && make install \
    && ldconfig \
    && cd pjsip-apps/src/swig/python \
    && make \
    && mkdir -p /root/.local/lib/python3.10/site-packages \
    && find . -name "_pjsua2*.so" -exec cp {} /root/.local/lib/python3.10/site-packages/_pjsua2.so \; \
    && cp pjsua2.py /root/.local/lib/python3.10/site-packages/

RUN pip install --no-cache-dir --upgrade pip

COPY requirements.txt .
RUN pip install --no-cache-dir --user -r requirements.txt

FROM python:3.10-slim AS runner

RUN apt-get update && apt-get install -y --no-install-recommends \
    libasound2 \
    libssl3 \
    libcurl4 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY --from=builder /root/.local /root/.local
COPY --from=builder /usr/local/lib /usr/local/lib
COPY . /app

ENV PATH=/root/.local/bin:$PATH
ENV PYTHONUNBUFFERED=1
ENV LD_LIBRARY_PATH=/usr/local/lib:$LD_LIBRARY_PATH

CMD ["python", "ai_handler.py"]
