# syntax=docker/dockerfile:1
# Pinned toolchain: the exact Go version the artifact was validated with
# (experiments/canonical.env GO_VERSION). Dependency resolution is never mutated at build time: the
# build consumes the committed go.mod/go.sum and FAILS if they are incomplete.
FROM golang:1.24.13-bookworm AS builder
WORKDIR /src
ARG COMETBFT_VERSION=v1.0.1
LABEL org.entropychain.cometbft_version="${COMETBFT_VERSION}"
ENV GOFLAGS=-mod=readonly GOTOOLCHAIN=local
COPY go.mod go.sum ./
RUN go mod download && go mod verify
COPY main.go ./
COPY app/ ./app/
RUN CGO_ENABLED=0 GOOS=linux go build -trimpath -ldflags="-s -w" -o /out/entropychain-node .

# Runtime: iptables is needed by chaos.sh (P2P packet loss) inside each container's
# network namespace (NET_ADMIN is granted in docker-compose.yml).
FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends iptables ca-certificates iputils-ping \
    && rm -rf /var/lib/apt/lists/*
COPY --from=builder /out/entropychain-node /usr/local/bin/entropychain-node
ENV CMTHOME=/cometbft
VOLUME ["/cometbft"]
EXPOSE 26656 26657
ENTRYPOINT ["entropychain-node"]
CMD ["-cmt-home", "/cometbft"]
