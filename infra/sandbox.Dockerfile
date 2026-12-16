# the Go runner (runner-go/): one static binary, no runtime needed in the image
FROM golang:1.24 AS gorunner
WORKDIR /src
COPY runner-go/go.mod runner-go/go.sum ./
RUN go mod download && go mod verify
COPY runner-go/ ./
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /otto-runner ./cmd/otto-runner

FROM python:3.12-slim AS base
RUN apt-get update && apt-get install -y --no-install-recommends \
    git ripgrep ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /workspace

FROM base AS full
RUN apt-get update && apt-get install -y --no-install-recommends \
    nodejs npm \
    && rm -rf /var/lib/apt/lists/*

FROM full AS runner
RUN pip install --no-cache-dir aio-pika pytest python-dotenv
RUN useradd -m -u 1000 otto

# runner code lives in /app as packages; /workspace is the cloned repo
COPY shared/ /app/shared/
COPY runner/ /app/runner/
COPY infra/entrypoint.sh /app/entrypoint.sh
COPY --from=gorunner /otto-runner /app/otto-runner
ENV PYTHONPATH=/app

# root owns /app; otto can read+execute but NOT write
RUN chown -R root:root /app && chmod -R 555 /app
RUN mkdir -p /workspace && chown otto:otto /workspace

USER otto
WORKDIR /app
ENTRYPOINT ["/app/entrypoint.sh"]