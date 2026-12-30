FROM alpine:3.20

RUN apk add --no-cache \
    bash \
    curl \
    iproute2 \
    iputils \
    python3 \
    wireguard-tools \
    bind-tools \
    procps

WORKDIR /app

COPY scripts/ /app/scripts/
COPY dashboard/ /app/dashboard/
RUN sed -i 's/\r$//' /app/scripts/*.sh /app/scripts/*.py \
    && chmod +x /app/scripts/*.sh /app/scripts/*.py

ENTRYPOINT ["/app/scripts/entrypoint.sh"]
